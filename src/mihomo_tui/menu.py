"""Manage picker state, navigation, dialogs and actions."""

from __future__ import annotations

import queue
import threading
import time

from . import (
    client,
    clipboard,
    common,
    configs,
    display,
    gemini,
    history,
    links,
    network,
    pools,
    routing,
    settings,
    storage,
    subscriptions,
    telegram,
)
from .keys import CATEGORIES, COMMAND_REGISTRY, KEY_ACTIONS, STARRED_SECTION
from .panel import PoolPanel
from .refresh import Refresh, attached
from .terminal import Span, clean, friendly_provider, metadata_rows, text_rows
from .widgets import (
    ACTION_ICONS,
    RULE,
    BusyModal,
    CardModal,
    Confirm,
    FormModal,
    Item,
    ListModal,
    ListView,
    ModalItem,
    Node,
    OrderModal,
    SpeedModal,
)
from .worker import Worker


class Menu:
    def __init__(self, keep, window, wake_fd=None):
        self.keep, self.window = keep, window
        self.worker = Worker(wake_fd)
        self.state = None
        self.config = {}
        self.version = "?"
        self.ipv6 = None
        self.tun, self.proxy_port = None, 0
        self.online = False
        self.connecting = True
        self.active = self.route = self.active_pool = ""
        self.nodes = {}
        self.order = {}
        self.pool_stats = {}
        self.quota = None
        self.left, self.right = ListView(), ListView()
        self.focus = "right"
        self.opened = set()
        self.marked = set()
        self.anchor = None
        self.baseline = set()
        self.query = ""
        self.searching = False
        self.modals = []
        self.confirm_yes = False
        self.help_list = ListView()
        self.category = 0
        self.help_query = ""
        self.help_filter = False
        self.probing = ""
        self.tested = ""
        self.gemini = gemini.load_gemini_cache()
        self.sources = telegram.telegram_sources(strict=False)
        self.refreshing = {}
        self.reports = {}
        self.positions = {}
        self.sort_mode = "ping"
        self.star_filter = False
        self.search_routes = {}
        self.before_search = None
        self.stars = storage.load_stars(strict=False)
        self.star_rev = 0
        self.starred_in_scope = 0
        self.gemini_only = False
        self.gemini_pending = set()
        self.gemini_progress = (0, 0)
        self.gemini_cancel = None
        self.toast = None
        self.finished = False
        self.final_output = ""
        self.initialized = False
        self.alive = self.total = self.matches = 0
        self.rebuild()

    @property
    def scope(self):
        return self.left.item.id

    @property
    def highlighted(self):
        return (self.left if self.focus == "left" else self.right).item

    @property
    def modal(self):
        return self.modals[-1] if self.modals else None

    def push(self, modal):
        self.modals.append(modal)

    def pop(self):
        modal = self.modals.pop()
        if isinstance(modal, SpeedModal) and modal.cancel is not None:
            modal.cancel.set()

    def node_ids(self, route):
        return [name for name in self.state.rec(route).get("all") or [] if name in self.nodes]

    def pool_for(self, chain):
        """Resolve a direct pin, automatic selector or fallback chain to its owning pool."""
        for entry in chain:
            group = (
                routing.pool_route(display.pool_label(entry)) if entry.startswith("Pool Auto · ") else entry
            )
            if group in self.pool_stats:
                return group
        return next((route for route in self.pool_stats if chain[-1] in self.node_ids(route)), "")

    def remember_position(self):
        if self.scope and not self.query and not self.gemini_only and self.right.item.selectable:
            self.positions[self.scope] = self.right.item.id

    def focus_pool(self, route):
        self.remember_position()
        self.left.replace(self.left.items, route)
        self.focus = "left"
        self.reset_scope()

    def reset_scope(self):
        self.right.offset = 0
        self.right.replace([])
        self.marked.clear()
        self.baseline.clear()
        self.anchor = None
        self.query = ""
        self.toast = None
        self.gemini_only = False
        self.star_filter = False
        self.rebuild(self.positions.get(self.scope), prefer_auto=False)

    def update(self, snapshot, resort):
        self.online = snapshot is not None
        self.connecting = False
        if snapshot is None:
            return

        self.state, self.ipv6 = snapshot.state, snapshot.ipv6
        subscriptions_now = set(self.state.subscriptions())
        for route, reports in self.reports.items():
            if route not in self.refreshing:
                self.reports[route] = {
                    src: result
                    for src, result in reports.items()
                    if src.kind != "subscription" or src.key in subscriptions_now
                }
        if snapshot.stars is not None and (snapshot.star_rev is None or snapshot.star_rev == self.star_rev):
            self.stars = set(snapshot.stars)
        self.config, self.version = snapshot.config or {}, snapshot.version
        self.tun, self.proxy_port = network.traffic_mode(self.config) if self.config else (None, 0)
        chain = self.state.chain()
        self.active, self.route = chain[-1], chain[1] if len(chain) > 1 else ""
        enabled = routing.pool_names(self.state)
        disabled = routing.archived_pool_names(self.state)
        pool_items = [
            *(
                Item("pool", route, display.pool_label(route))
                for route in settings.BUILTIN_POOLS
                if route in self.state.proxies
            ),
            *(Item("pool", routing.pool_route(pool), pool) for pool in enabled),
            *(Item("disabled", routing.pool_route(pool), pool) for pool in disabled),
        ]
        ids = dict.fromkeys(
            n for pool in pool_items if pool.id for n in (self.state.rec(pool.id).get("all") or [])
        )
        nodes = {}
        archived = {routing.pool_key(name): routing.pool_route(name) for name in disabled}
        for name in ids:
            if self.state.is_group(name) or name in {"COMPATIBLE", "DIRECT", "REJECT", "REJECT-DROP"}:
                continue
            record = self.state.rec(name)
            if not record:
                continue
            country, label = display.split_name(name)
            label, price = display.cost(label)
            section = archived.get(record.get("provider-name")) or display.section(self.state, name)
            history = display.hist(record)
            nodes[name] = Node(
                name, section, country, clean(label), price, history, history[-1] if history else 0
            )
        self.nodes = nodes
        if resort:
            self.order.clear()
            self.anchor = None
        self.marked.intersection_update(nodes)
        self.baseline.intersection_update(nodes)
        if self.anchor not in nodes:
            self.anchor = None
        self.pool_stats = {}
        for pool in pool_items:
            if not pool.id:
                continue
            members = self.node_ids(pool.id)
            delays = [nodes[name].delay for name in members if nodes[name].delay > 0]
            self.pool_stats[pool.id] = (len(delays), len(members), min(delays, default=0))
        self.quota = self.quota_alert()
        self.active_pool = self.pool_for(chain[1:] or chain)
        preferred = self.scope
        if not self.initialized:
            preferred = (self.pool_for([self.keep]) if self.keep else "") or self.active_pool
            if not preferred or (self.route == "MAIN" and not self.pool_stats[preferred][1]):
                preferred = next(
                    (item.id for item in pool_items if item.kind == "pool" and self.pool_stats[item.id][1]),
                    preferred,
                )
        self.left.replace(pool_items, preferred)
        if isinstance(self.modal, PoolPanel) and self.modal.route != self.scope:
            self.pop()
        if self.initialized and preferred != self.scope:
            self.reset_scope()
        else:
            self.marked.intersection_update(self.node_ids(self.scope))
            self.rebuild((self.keep or self.active) if not self.initialized else None, retain_node=True)
        for modal in self.modals:
            if isinstance(modal, ListModal):
                modal.refresh()
        self.initialized = True

    def quota_alert(self):
        alerts = []

        for name in self.state.subscriptions():
            provider = self.state.providers[name]
            records = provider.get("proxies") or []
            usage = provider.get("subscriptionInfo") or {}
            left = (
                (usage["Total"] - usage.get("Upload", 0) - usage.get("Download", 0)) / 2**30
                if usage.get("Total")
                else None
            )
            days = (usage["Expire"] - time.time()) / 86400 if usage.get("Expire") else None
            exhausted = (left is not None and left <= 0) or (days is not None and days <= 0)
            down = records and not any((display.hist(record) or [0])[-1] > 0 for record in records)
            low = (left is not None and left < 5) or (days is not None and days < 3)
            if exhausted or down or low:
                amounts = f"{max(0, left):.1f}G" if left is not None else ""
                if days is not None:
                    duration = f"{max(0, days):.0f}d"
                    amounts = f"{amounts} · {duration}" if amounts else duration
                suffix = "used up" if exhausted else "all dead" if down else amounts
                alerts.append((0 if exhausted else 1 if down else 2, clean(name), suffix))
        if not alerts:
            return None
        rank, name, suffix = min(alerts)
        return name, suffix, "warn" if rank == 2 else "bad"

    def section_label(self, section):
        if section == STARRED_SECTION:
            return "★ Starred"
        return "Local" if section == settings.HAND else display.pool_label(section)

    def has_gemini_column(self):
        if self.state is None:
            return False
        if self.gemini_only or self.gemini_pending or (self.searching and self.gemini):
            return True
        return any(name in self.gemini for name in self.node_ids(self.scope))

    def gemini_ok(self, name):
        res = self.gemini.get(name)
        return res is not None and res.status == "ok"

    def gemini_matches(self, node):
        res = self.gemini.get(node.name)
        if res is None:
            return ()
        extra = ("gemini",) if res.status == "ok" else ()
        return (res.status, res.country, res.detail, *extra)

    def rank(self, node):
        if self.sort_mode == "name":
            return node.label.casefold()
        if self.sort_mode == "country":
            return (node.country or "ZZZ", node.delay)
        if self.sort_mode == "reliability":
            hits = sum(delay > 0 for delay in node.history)
            return (-hits / max(1, len(node.history)), -hits, node.delay)
        return node.delay

    def rebuild(self, preferred=None, *, retain_node=False, prefer_auto=True):
        scope = self.scope
        if self.state is None:
            self.right.replace([])
            return
        names = self.node_ids(scope)
        position = self.order.get(scope, {})
        if preferred is None and not self.right.items and self.active in names:
            preferred = self.active
        sections = {}
        query = self.query.casefold()
        self.alive, self.total, _ = self.pool_stats.get(scope, (0, 0, 0))
        self.starred_in_scope = sum(1 for n in names if n in self.stars)
        self.matches = 0
        items = []
        if self.searching:
            self.global_results(query)
            return
        if self.left.item.kind == "disabled":
            self.right.replace([])
            return
        if scope and names and not query and not self.gemini_only and not self.star_filter:
            items.append(Item("auto", settings.AUTO_ROW))
        for name in sorted(
            names,
            key=lambda n: (
                n not in self.stars,
                False if n in self.stars else self.nodes[n].section != settings.HAND,
                position.get(n, len(position)),
                self.nodes[n].delay <= 0,
                self.rank(self.nodes[n]),
            ),
        ):
            node = self.nodes[name]
            bucket = STARRED_SECTION if name in self.stars else node.section
            sections.setdefault(bucket, []).append(node)
        self.order[scope] = {
            node.name: i for i, node in enumerate(node for group in sections.values() for node in group)
        }

        for section, nodes in sections.items():
            label = self.section_label(section)
            shown = [
                node
                for node in nodes
                if (not self.star_filter or node.name in self.stars)
                and (not self.gemini_only or self.gemini_ok(node.name))
                and (
                    not query
                    or any(
                        query in value.casefold()
                        for value in (
                            node.name,
                            node.label,
                            node.country,
                            label,
                            self.section_label(node.section),
                            *(("star", "starred", "★") if node.name in self.stars else ()),
                            *self.gemini_matches(node),
                        )
                    )
                )
            ]
            if not shown:
                continue
            self.matches += len(shown)
            if section == STARRED_SECTION or len(sections) > 1:
                alive = sum(node.delay > 0 for node in nodes)
                items.append(Item("section", label=f"{label} · {alive}/{len(nodes)} alive"))
            dead = [
                node
                for node in shown
                if node.delay <= 0 and node.name != self.active and node.name not in self.stars
            ]
            fold = not query and not self.gemini_only and len(dead) >= settings.FOLD_AT
            hidden = {node.name for node in dead} if fold else set()
            items.extend(Item("node", node.name) for node in shown if node.name not in hidden)
            if fold:
                items.append(Item("fold", "+" + section, section, len(dead)))
                fold_key = (scope, section)
                if retain_node and self.right.item.kind == "node" and self.right.item.id in hidden:
                    self.opened.add(fold_key)
                if fold_key in self.opened:
                    items.extend(Item("node", node.name) for node in dead)
        if (
            not self.initialized
            and preferred not in names
            and self.focus == "right"
            and not self.using_auto()
        ):
            preferred = next((item.id for item in items if item.kind == "node"), None)
        self.right.replace(items, preferred)
        # With a pinned Auto row, a pool opened while using Auto should
        # start there. A manually pinned node keeps the highlight.
        if (
            prefer_auto
            and not self.keep
            and preferred == self.active
            and self.route == scope
            and not self.gemini_only
            and self.using_auto()
        ):
            self.right.replace(items, settings.AUTO_ROW)

    def using_auto(self):
        if self.route != self.scope:
            return False
        if self.scope in settings.BUILTIN_POOLS:
            return not self.state.rec(self.scope).get("fixed")
        automatic = routing.pool_auto_route(display.pool_label(self.scope))
        return self.state.rec(self.scope).get("now") == automatic

    def toast_message(self, message, role="ok"):
        self.toast = (clean(message), role, time.monotonic() + 3.5)

    def launch(self, title, action, *, feedback="", close=False, done=None, refresh=True):
        modal = BusyModal(title, done, feedback, close)
        self.push(modal)
        self.worker.jobs.put(("job", (modal, action, refresh)))

    def asking(self, title, detail, yes, reply, *, danger=False):
        self.push(Confirm(title, detail, yes, reply, danger))
        self.confirm_yes = False

    def offer_start(self):
        """Opened with mihomo stopped: start it, or quit."""

        def reply(accepted):
            if accepted:
                self.launch("Starting VPN", lambda: client.power(True))
            else:
                self.finished = True

        self.asking(
            "VPN is off",
            "Mihomo isn't running: apps connect directly, without the VPN.",
            "Start the VPN",
            reply,
        )
        self.confirm_yes = True

    def confirm_action(self, title, detail, yes, working, action, *, danger=False, **options):
        def reply(accepted):
            if accepted:
                self.launch(working, action, **options)

        self.asking(title, detail, yes, reply, danger=danger)

    def set_visibility(self, route=None):
        route = route or self.scope
        pool = next((item for item in self.left.items if item.id == route), None)
        if pool is None or not pool.id.startswith(settings.POOL_PREFIX):
            self.toast_message("Use f to include or exclude this source pool from failover", "warn")
            return
        enable = pool.kind == "disabled"
        verb = "Enable" if enable else "Disable"
        note = "Mihomo will restart. "
        note += "The pool becomes available for selection." if enable else "The pool’s configs are retained."

        self.confirm_action(
            f"{verb} pool?",
            f"{pool.label}\n{note}",
            verb,
            f"{verb[:-1]}ing {pool.label}",
            lambda: pools.set_pool_visibility(pool.label, restore=enable),
            danger=not enable,
            feedback=f"{'Enabled' if enable else 'Disabled'} {pool.label}",
        )

    def shift(self, action):
        pane = self.left if self.focus == "left" else self.right
        previous = self.scope
        if self.focus == "left":
            self.remember_position()
        pane.move(action)
        if self.focus == "left" and previous != self.scope:
            self.reset_scope()
        elif self.focus == "right" and self.anchor is not None:
            ids = [item.id for item in self.right.items]
            if self.anchor in ids:
                first, last = sorted((ids.index(self.anchor), self.right.index))
                self.marked = self.baseline | {
                    item.id for item in self.right.items[first : last + 1] if item.kind == "node"
                }

    def mark(self, visual):
        item = self.right.item
        if self.focus != "right" or item.kind != "node":
            self.toast_message("Highlight a config to mark it", "warn")
            return
        if visual and self.anchor is None:
            self.anchor = item.id
            self.baseline = self.marked.copy()
            self.marked.add(item.id)
        elif visual:
            self.anchor = None
        else:
            self.anchor = None
            self.marked.symmetric_difference_update({item.id})

    def toggle_star(self, targets=None):
        if self.state is None:
            self.toast_message("Mihomo is offline", "bad")
            return
        if targets is None:
            if self.focus != "right":
                self.toast_message("Switch to Configs to star a config", "warn")
                return
            names = [name for name in self.order.get(self.scope, ()) if name in self.marked]
            if not names:
                item = self.right.item
                if item.kind == "fold":
                    self.toast_message("Expand the folded group first", "warn")
                    return
                if item.kind != "node":
                    self.toast_message("Highlight a config to star it", "warn")
                    return
                names = [item.id]
        else:
            names = [name for name in targets if not self.state.is_group(name)]
            if not names:
                self.toast_message("Groups cannot be starred", "warn")
                return
        self.anchor = None

        self.star_rev = self.worker.bump_stars()
        result, _, error = self.worker.operation(lambda: storage.toggle_stars(names))
        if error:
            self.toast_message(error, "bad")
            return
        self.star_rev = self.worker.bump_stars()
        starred, updated = result
        self.stars = set(updated)
        if starred:
            for positions in self.order.values():
                for name in names:
                    positions.pop(name, None)
        else:
            self.order.clear()
        preferred = names[0] if len(names) == 1 else self.right.item.id
        self.rebuild(preferred, retain_node=len(names) == 1, prefer_auto=False)
        verb = "Starred" if starred else "Unstarred"
        if len(names) == 1:
            self.toast_message(f"{verb} {display.label(names[0])}")
        else:
            self.toast_message(f"{verb} {len(names)} configs")

    def use(self):
        item = self.highlighted
        if self.left.item.kind == "disabled":
            self.set_visibility()
            return
        if not self.scope and self.state:
            self.new_pool()
            return
        if not self.total and self.state:
            self.open_pools()
            return
        if item.kind == "fold":
            self.opened.symmetric_difference_update({(self.scope, item.label)})
            self.rebuild()
        elif item.kind in {"node", "auto", "pool"}:
            scope = self.scope
            target = item.id if item.kind == "node" else scope

            pool = display.pool_label(scope) if scope.startswith(settings.POOL_PREFIX) else None
            self.activate(target, pool=pool, automatic=item.kind != "node")

    def change_route(self, action):
        previous = common._notify_in_terminal
        common._notify_in_terminal = self.window
        try:
            action()
        finally:
            common._notify_in_terminal = previous

    def activate(self, target, *, pool=None, automatic=False):
        def select_route():
            self.change_route(lambda: history.switch(None if pool and automatic else target, pool))

        title = display.pool_label(target) if self.state.is_group(target) else display.label(target)
        self.launch(f"Selecting {clean(title)}", select_route, close=True, refresh=False)

    def edit(self, action):
        if self.focus != "right":
            message = (
                "Switch to Configs to delete a config, or press p to manage pools"
                if action == "delete"
                else "Switch to Configs to edit marked items"
            )
            self.toast_message(message, "warn")
            return
        names = [name for name in self.order.get(self.scope, ()) if name in self.marked]
        state, scope = self.state, self.scope
        if action == "delete":
            if not self.marked:
                self.delete_highlighted()
                return
            providers = [(name, state.rec(name).get("provider-name")) for name in names]
            names = [
                name
                for name, provider in providers
                if provider == settings.NODES_PROVIDER or routing.is_link_provider(provider)
            ]
            if not names:
                self.toast_message("Mark local configs to delete them", "warn")
                return
        if action == "keep-local":
            if not names:
                self.toast_message("Mark the configs you want to keep with v", "warn")
                return
            names = [
                name
                for name in names
                if (provider := state.rec(name).get("provider-name")) == settings.NODES_PROVIDER
                or routing.is_link_provider(provider)
            ]
            if not names:
                self.toast_message("Mark local configs to keep with D", "warn")
                return
        if not names and self.right.item.kind == "node":
            names = [self.right.item.id]
        if not names:
            self.toast_message("Highlight a config or mark configs with v", "warn")
            return
        self.anchor = None
        if action == "copy":
            noun = "config" if len(names) == 1 else "configs"
            self.launch(
                "Copying configs",
                lambda: configs.copy_configs(state, names),
                feedback=f"Copied {len(names)} {noun}",
                refresh=False,
            )
        else:
            self.launch(
                "Updating configs",
                lambda: configs.delete_configs(
                    names, scope, keep=action == "keep-local", confirm_delete=self.worker.confirm
                ),
            )

    def open_help(self):
        self.push("help")
        self.category, self.help_query, self.help_filter = 0, "", False
        self.help_list.replace([])
        self.refresh_help()

    def refresh_help(self):
        category = CATEGORIES[self.category]
        query = self.help_query.casefold()
        self.help_list.replace(
            [
                Item("node", cmd.action)
                for cmd in COMMAND_REGISTRY
                if category in {"All", cmd.category}
                and query in " ".join((cmd.hint, cmd.title, cmd.description, *cmd.keys)).casefold()
            ]
        )

    def help_key(self, key):
        if key == "esc" and self.help_filter:
            self.help_filter = False
        elif key in {"esc", "ctrl+c"} or (key == "?" and not self.help_filter):
            self.pop()
        elif key in {"tab", "backtab"}:
            self.category = (self.category + (1 if key == "tab" else -1)) % len(CATEGORIES)
            self.refresh_help()
        elif key in {"up", "down", "pageup", "pagedown"} or (
            not self.help_filter and key in {"j", "k", "g", "G"}
        ):
            self.help_list.move(KEY_ACTIONS[key])
        elif key == "enter" and self.help_list.item.selectable:
            self.pop()
            self.dispatch(self.help_list.item.id)
        elif key == "/" and not self.help_filter:
            self.help_filter = True
        elif key == "backspace":
            self.help_query = self.help_query[:-1]
            self.help_filter = bool(self.help_query)
            self.refresh_help()
        elif key == "ctrl+u":
            self.help_query = ""
            self.refresh_help()
        elif key == "space" or len(key) == 1:
            self.help_filter = True
            self.help_query += " " if key == "space" else key
            self.refresh_help()

    def global_results(self, query):
        """Show each config once, preferring its current pool when shared."""
        candidates = {}
        channels = {telegram.source_marker(k): v.channel for k, v in self.sources.items()}
        routes = sorted((i for i in self.left.items if i.kind == "pool"), key=lambda i: i.id != self.scope)
        for pool in routes:
            for name in self.node_ids(pool.id):
                if (
                    name in candidates
                    or (self.star_filter and name not in self.stars)
                    or (self.gemini_only and not self.gemini_ok(name))
                ):
                    continue
                node = self.nodes[name]
                terms = [
                    pool.label,
                    node.country,
                    node.label,
                    name,
                    self.section_label(node.section),
                    *self.gemini_matches(node),
                ]
                if name in self.stars:
                    terms.append("star starred ★")
                if marker := settings.TELEGRAM_NODE.search(name):
                    terms.append(channels.get(marker[1], ""))
                if any(query in term.casefold() for term in terms):
                    candidates[name] = pool.id
        self.search_routes = candidates
        self.matches = len(candidates)
        names = sorted(
            candidates, key=lambda n: (n not in self.stars, self.nodes[n].delay <= 0, self.nodes[n].delay)
        )
        self.right.replace([Item("node", name, display.pool_label(candidates[name])) for name in names])

    def accept_search(self, activate):
        item = self.right.item
        if item.kind != "node":
            return
        route = self.search_routes.get(item.id, self.scope)
        self.searching = False
        self.query = ""
        self.search_routes = {}
        self.before_search = None
        if route != self.scope:
            self.left.replace(self.left.items, route)
            self.reset_scope()
        self.focus = "right"
        self.opened.add((route, self.nodes[item.id].section))
        self.rebuild(item.id, prefer_auto=False)
        if activate and self.right.item.id == item.id:
            self.use()

    def search_key(self, key):
        if key in {"esc", "ctrl+c"}:
            self.clear_search()
        elif key in {"up", "down", "pageup", "pagedown"}:
            self.shift(KEY_ACTIONS[key])
        elif key == "enter":
            self.accept_search(True)
        elif key in {"tab", "backtab"}:
            self.accept_search(False)
        elif key == "backspace":
            self.query = self.query[:-1]
            self.rebuild()
        elif key == "ctrl+u":
            self.query = ""
            self.rebuild()
        elif key == "space" or len(key) == 1:
            self.query += " " if key == "space" else key
            self.rebuild()

    def clear_search(self):
        self.query, self.searching = "", False
        self.search_routes = {}
        self.focus, preferred = self.before_search or (self.focus, self.right.item.id)
        self.before_search = None
        self.rebuild(preferred, prefer_auto=False)

    def action_palette(self):
        def run(action):
            self.pop()
            self.dispatch(action)

        rows = [
            ModalItem(
                command.action,
                command.title,
                command.description,
                command.hint,
                ACTION_ICONS.get(command.action, ""),
                action=lambda cmd=command: run(cmd.action),
            )
            for command in COMMAND_REGISTRY
        ]
        palette = ListModal(
            "Action palette",
            rows,
            filterable=True,
            hints=(("j/k", "move"), ("/", "filter"), ("⏎", "run"), ("Esc", "close")),
        )
        self.push(palette)

    def text_card(self, title, text, role="fg"):
        self.push(CardModal(title, lambda width, _: text_rows(text, width, role)))

    def show_details(self, target):
        recent = None

        def content(width, renderer):
            st = self.state
            record = st.rec(target)
            if st.is_group(target):
                fields = [
                    ("Group", f"{display.pool_label(target)} · {display.short_type(record)}"),
                    (
                        "Uses now",
                        " → ".join(display.label(n) for n in st.chain(target)[1:]) or "nothing alive",
                    ),
                    ("Members", ", ".join(display.label(n) for n in record.get("all") or []) or "none"),
                ]
            else:
                provider = record.get("provider-name") or "config"
                fields = [
                    ("Name", display.label(target)),
                    ("Country", display.split_name(target)[0] or "—"),
                    (
                        "Protocol",
                        f"{display.short_type(record)} · UDP {'yes' if record.get('udp') else 'no'}",
                    ),
                    ("Source", friendly_provider(st, provider)),
                ]
                if gem := self.gemini.get(target):
                    fields.append(("Gemini", gemini.gemini_summary(gem)))
                if target in self.stars:
                    fields.append(("Starred", "★ yes · kept on refresh & on top"))
            rows = metadata_rows(fields, width)
            checks = (record.get("history") or [])[-10:]
            samples = [(display.when(check), check.get("delay") or 0) for check in reversed(checks)]
            if recent and checks == recent[0]:
                samples = [recent[1:], *samples][:10]
            heading = [Span("  Last checks", "muted", True)]
            if card.pending and renderer is not None:
                heading.append(Span(f"   {renderer.spinner()} re-testing…", "accent"))
            rows.extend([RULE, heading])
            for timestamp, delay in samples:
                stamp = time.strftime("%H:%M", time.localtime(timestamp)) if timestamp else "    —"
                ping = display.ms(delay)
                role = display.dcol(delay) or "bad"
                bar = display.spark([delay], False)[-1].text
                rows.append([Span(f"  {stamp}", "muted"), Span(f"  {ping:>8}", role), Span(f"  {bar}", role)])
            if not samples:
                rows.extend(text_rows("No checks yet", width, "muted"))
            return rows

        def retest():
            if card.pending:
                return
            st = self.state
            before = (st.rec(target).get("history") or [])[-10:]

            def test():
                delay = client.test_one(st, target, settings.LIVE_TIMEOUT)
                return delay, self.worker.snapshot()

            def done(result, error):
                nonlocal recent
                card.pending = False
                if error:
                    self.toast_message(error, "bad")
                    return
                delay, snapshot = result
                if snapshot:
                    self.update(snapshot, False)
                recent = (before, time.time(), delay)
                card.offset = 0
                self.toast_message(
                    f"{display.label(target)} · {display.ms(delay)}", display.dcol(delay) or "bad"
                )

            card.pending = True
            self.worker.background(card, test, done)

        def copy():
            st = self.state
            provider = st.rec(target).get("provider-name")
            if provider == settings.NODES_PROVIDER or routing.is_link_provider(provider):
                self.launch("Copying config", lambda: configs.copy_configs(st, [target]), refresh=False)
            else:
                rows = content(100, None)
                text = "\n".join(
                    "".join(span.text for span in row).strip() for row in rows if row is not RULE
                )

                def copy_text():
                    clipboard.copy(text, timeout=5)

                self.launch("Copying details", copy_text, refresh=False, feedback="Copied details")

        actions = {"t": retest, "y": copy}
        hints = [("t", "re-test"), ("y", "copy"), ("Esc", "close")]
        if not self.state.is_group(target):
            actions["b"] = lambda: self.toggle_star([target])
            hints.insert(1, ("b", "star"))
        card = CardModal(
            "Details · " + display.label(target),
            content,
            actions=actions,
            hints=tuple(hints),
        )
        self.push(card)

    def vpn_info(self):
        exit_ip = None
        request = None

        def content(width, renderer):
            st, config = self.state, self.config
            chain = st.chain()
            node = chain[-1]
            record = st.rec(node)
            history = display.hist(record)
            alive = sum((display.hist(entry) or [0])[-1] > 0 for entry in st.nodes.values())
            traffic = "unknown"
            if self.tun is True:
                traffic = network.traffic_mode_label(True, self.proxy_port)
            elif self.tun is False:
                traffic = f"Proxy · 127.0.0.1:{self.proxy_port} (HTTP/SOCKS5 · TUN off)"
            ipv6 = "through the VPN" if self.ipv6 else "direct" if self.ipv6 is False else "unknown"
            if self.tun is False:
                ipv6 = "system traffic is direct (TUN off)"
            fields = [
                (
                    "Route",
                    " → ".join(
                        display.pool_label(name) if self.state.is_group(name) else display.label(name)
                        for name in chain[1:]
                    ),
                ),
                (
                    "Node",
                    f"{display.label(node)} · {display.short_type(record)} "
                    f"· {display.ms(history[-1] if history else 0)}",
                ),
                ("Mode", config.get("mode", "?")),
                ("Traffic", traffic),
                ("IPv6", ipv6),
                ("Exit IP", exit_ip or Span(f"{renderer.spinner()} checking exit IP…", "accent")),
                ("Nodes", f"{alive}/{len(st.nodes)} alive"),
                ("Mihomo", self.version),
            ]
            rows = metadata_rows(fields, width)
            if st.providers:
                rows.extend([RULE, [Span("  Providers", "muted", True)]])
                for name, provider in st.providers.items():
                    label = friendly_provider(st, name)
                    rows += text_rows(f"{label} · {self.provider_summary(provider)}", width)
            return rows

        def fetch_exit():
            nonlocal exit_ip, request
            exit_ip = None
            ticket = request = object()
            card.pending = True

            def done(result, error):
                nonlocal exit_ip
                if request is not ticket:
                    return
                card.pending = False
                exit_ip = Span(error, "bad") if error else result

            self.worker.background(card, network.exit_ip, done)

        def refresh():
            def loaded(snapshot, error):
                if snapshot:
                    self.update(snapshot, False)
                else:
                    self.toast_message(error or "Mihomo is offline", "bad")

            self.worker.background(card, self.worker.snapshot, loaded)
            fetch_exit()

        card = CardModal(
            "VPN info",
            content,
            actions={"r": refresh, "T": self.speed_test, "m": self.open_traffic_mode},
            hints=(("r", "refresh"), ("T", "speed test"), ("m", "mode"), ("Esc", "close")),
        )
        self.push(card)
        fetch_exit()

    def speed_test(self):
        modal = SpeedModal()
        self.push(modal)
        self.measure_speed(modal)

    def measure_speed(self, modal):
        end = self.state.chain()[-1]
        modal.node = f"{display.label(end)} · {display.short_type(self.state.rec(end))}"
        if modal.cancel is not None:
            modal.cancel.set()
        cancel = modal.cancel = threading.Event()
        modal.transferred, modal.elapsed = 0, 0.0
        modal.started = None
        modal.running, modal.verdict, modal.role = True, "", "accent"

        def download():
            if cancel.is_set():
                return None
            start = time.monotonic()
            self.worker.emit(("speed-started", modal, cancel, start))
            limit = threading.Timer(20, deadline)
            limit.start()
            got, error = 0, ""
            try:
                with network.web(settings.SPEED_URL) as response:
                    read = getattr(response, "read1", response.read)
                    while (
                        got < settings.SPEED_BYTES and not cancel.is_set() and time.monotonic() - start < 20
                    ):
                        chunk = read(min(65536, settings.SPEED_BYTES - got))
                        elapsed = time.monotonic() - start
                        if not chunk or cancel.is_set() or elapsed >= 20:
                            break
                        got += len(chunk)
                        self.worker.emit(("speed", modal, cancel, got, elapsed))
            except (OSError, ValueError) as exc:
                error = str(getattr(exc, "reason", exc))
            finally:
                limit.cancel()
            return got, min(time.monotonic() - start, 20), error

        def done(result, error):
            if cancel.is_set():
                return
            if result:
                modal.transferred, modal.elapsed, problem = result
                error = error or problem
            modal.running = False
            speed = modal.transferred * 8 / max(modal.elapsed, 0.001) / 1e6
            if error or not modal.transferred:
                modal.role, modal.verdict = "bad", error or "No data received"
            elif speed >= 5:
                modal.role, modal.verdict = "ok", "fine"
            elif speed >= 1:
                modal.role, modal.verdict = "warn", "slow"
            else:
                modal.role = "bad"
                modal.verdict = "very slow; fast delay + no throughput is what DPI throttling looks like"

        def deadline():
            def timed_out(*_):
                if modal.running and not cancel.is_set():
                    done((modal.transferred, 20, "" if modal.transferred else "No data received in 20 s"), "")
                    cancel.set()

            self.worker.emit(("background", modal, timed_out, None, ""))

        self.worker.background(modal, download, done)

    def open_order(self):
        modal = OrderModal(self)
        if modal.options:
            self.push(modal)
        else:
            self.toast_message("No active pools for failover", "warn")

    def save_order(self, modal, order):
        self.confirm_action(
            "Save fallback order?",
            " → ".join(modal.options[route] for route in order) + "\nMihomo will restart once.",
            "Save",
            "Saving fallback order",
            lambda: pools.set_default_order(order),
            feedback="Saved fallback order",
            done=lambda *_: self.pop(),
        )

    def clipboard(self, pattern=None):
        try:
            raw = clipboard.paste(timeout=2)
        except common.Fail:
            return ""
        value = clean(raw.split("\n", 1)[0])
        return value if pattern is None or pattern.match(value) else ""

    def paste_form(self, form, index, cursor):
        def paste(value, _):
            if not value:
                self.toast_message("No clipboard text to paste", "warn")
                return
            current = form.values[index]
            form.values[index] = current[:cursor] + value + current[cursor:]
            form.cursors[index] = cursor + len(value)
            form.error = ""

        self.launch("Reading clipboard", self.clipboard, refresh=False, done=paste)

    def add_form(self, *, subscription=False):
        if self.left.item.kind == "disabled":
            self.toast_message("Enable this pool before adding configs", "warn")
            return
        pool = self.import_target()
        destination = pool or ("Subscriptions" if subscription else "Local")
        form_type, fields, pattern = (
            "Share link",
            [("Share link", "", "vless:// / ss:// …")],
            settings.LINK_RE,
        )
        if subscription:
            form_type, fields, pattern = (
                "Subscription",
                [("Subscription URL", "", "https://…"), ("Name (optional)", "", "optional")],
                settings.SUB_RE,
            )

        def submit(value, name=""):
            if not value:
                form.error = f"Enter a {form_type.lower()}" + (" URL" if subscription else "")
                form.index = form.view.index = 0
                return

            def action():
                if subscription:
                    return subscriptions.add_sub(value, name or None, pool=pool)
                if pool:
                    return links.import_links(value, None, pool=pool)
                return links.add_link(value)

            def added(result, _):
                self.pop()
                if not pool:
                    self.focus_pool("AUTO" if subscription else "HAND")
                label = display.label(result) if isinstance(result, str) else "config"
                self.toast_message(f"Added {label} to {destination}")

            self.launch(f"Adding {form_type.lower()}", action, done=added)

        form = FormModal("Add " + form_type.lower() + " · " + destination, fields, submit)
        self.push(form)

        def prefill(value, error):
            if value and not error and 0 not in form.edited:
                form.values[0], form.cursors[0] = value, len(value)

        self.worker.background(form, lambda: self.clipboard(pattern), prefill)

    def import_target(self):
        if self.scope.startswith(settings.POOL_PREFIX) and self.left.item.kind == "pool":
            return self.left.item.label
        return None

    def batch_menu(self):
        if self.left.item.kind == "disabled":
            self.toast_message("Enable this pool before importing", "warn")
            return
        pool = self.import_target()

        def read():
            raw = links.clipboard_text()
            counts = []
            for subs in (False, True):
                entries, _ = links.import_candidates(raw, pool, subs)
                unique = {url if subs else links.link_identity(url) for _, url, _ in entries}
                counts.append((len(unique), len(entries) - len(unique)))
            if not any(n for n, _ in counts):
                raise common.Fail("Clipboard has no share links or HTTP subscription URLs")
            return raw, counts

        def review(result, _):
            raw, counts = result
            options = []
            for subs, (count, repeats) in enumerate(counts):
                if not count:
                    continue
                kind = "subscription URL" if subs else "share link"
                if count != 1:
                    kind += "s"
                destination = pool or ("Subscriptions" if subs else "Local")
                label = f"{count} {kind} → {destination}"
                note = f"{label} · {repeats} repeated in clipboard"
                if subs:
                    note += " · Check URLs before importing. Mihomo may restart."

                def pick(subs=subs, note=note):
                    if len(options) > 1:
                        self.pop()
                    self.review_import(raw, pool, bool(subs), note)

                options.append(ModalItem(kind, label, f"{repeats} repeated", action=pick))
            if len(options) == 1:
                options[0].action()
            else:
                self.push(ListModal("Import · choose one type", options))

        self.launch("Reading clipboard", read, refresh=False, done=review)

    def review_import(self, raw, pool, is_sub, note):
        kind = "subscriptions" if is_sub else "links"
        importer = subscriptions.import_subscriptions if is_sub else links.import_links

        def submit(group=""):
            def importing():
                if group:
                    routing.check_group_name(group)
                return importer(raw, group or None, pool=pool)

            def report(_, output):
                if not pool:
                    self.pop()
                self.text_card("Import summary", output.strip())

            self.launch(f"Importing {kind}", importing, done=report)

        if pool:
            self.asking(f"Import {kind}?", note, "Import", lambda accepted: submit() if accepted else None)
        else:
            self.push(
                FormModal(
                    f"Import {kind}",
                    [("Batch name (optional)", "", "group name (optional)")],
                    submit,
                    note=note,
                )
            )

    def provider_summary(self, provider, *, alive=True):
        nodes = provider.get("proxies") or []
        detail = (
            f"{sum(bool(node.get('alive')) for node in nodes)}/{len(nodes)} alive"
            if alive
            else f"{len(nodes)} nodes"
        )
        quota = display.quota(provider)
        return detail + (f" · {quota[0]}" if quota else "")

    def remove_subscription(self, name):
        provider = self.state.providers.get(name)
        if provider is None or provider.get("vehicleType") != "HTTP":
            self.toast_message(f"Subscription '{name}' is no longer available", "warn")
            return
        nodes = provider.get("proxies") or []
        count = len(nodes)
        starred_n = sum(1 for node in nodes if node.get("name") in self.stars)
        detail = "This removes the provider from every pool. Mihomo will restart. Its cache is retained."
        if starred_n:
            noun = "config" if starred_n == 1 else "configs"
            detail = f"Includes {starred_n} starred {noun} (will be unstarred). " + detail
        self.confirm_action(
            f"Remove subscription '{name}' and its {count} {'node' if count == 1 else 'nodes'}?",
            detail,
            "Remove",
            f"Removing {name}",
            lambda: subscriptions.remove_sub(name),
            danger=True,
            feedback=f"Removed subscription '{name}'",
        )

    def subscription_menu(self):
        def rows():
            return [
                ModalItem(
                    name,
                    name,
                    self.provider_summary(self.state.providers[name], alive=False),
                    icon="󰇮",
                    action=lambda name=name: self.remove_subscription(name),
                )
                for name in self.state.subscriptions()
            ]

        if self.state.subscriptions():
            self.push(ListModal("Remove subscription", load=rows))
        else:
            self.toast_message("No subscriptions to remove", "warn")

    def delete_highlighted(self):
        item = self.right.item
        if item.kind == "fold":
            self.toast_message("Expand the folded group first", "warn")
            return
        if item.kind in {"auto", "pool"}:
            self.toast_message("Groups cannot be deleted", "warn")
            return
        if item.kind != "node":
            self.toast_message("Highlight a config to delete it", "warn")
            return
        st = self.state
        target = item.id
        provider = st.rec(target).get("provider-name")
        if provider in st.subscriptions():
            self.remove_subscription(provider)
        elif provider == settings.NODES_PROVIDER or routing.is_link_provider(provider):
            detail = (
                f"★ Starred config — will be unstarred and deleted.\n{display.label(target)}"
                if target in self.stars
                else display.label(target)
            )
            self.confirm_action(
                "Delete config?",
                detail,
                "Delete",
                "Deleting config",
                lambda: configs.delete_node(st, target),
                danger=True,
                feedback=f"Deleted '{display.label(target)}'",
            )
        else:
            self.toast_message("This node has no editable local config", "warn")

    def update_subscriptions(self, providers=None):
        targets = tuple(attached("AUTO", {}, self.state.subscriptions() if providers is None else providers))
        if not targets:
            self.toast_message("No subscriptions yet · s to add one", "warn")
            return
        self.queue_refresh(Refresh("AUTO", None, display.pool_label("AUTO"), targets))

    def open_traffic_mode(self):
        port = self.proxy_port or settings.DEFAULT_PROXY_PORT
        address = f"127.0.0.1:{port}"
        url = f"http://{address}"
        custom = "Proxy on custom port…" if self.tun else "Change proxy port…"

        def apply(tun, port=None, form=None):
            def changed(result, _):
                if form is not None:
                    self.pop()
                self.pop()
                tun, port = result
                self.toast_message("Traffic mode: TUN" if tun else f"Traffic mode: Proxy on 127.0.0.1:{port}")

            self.launch("Changing traffic mode", lambda: network.set_traffic_mode(tun, port), done=changed)

        def custom_port():
            def submit(value):
                try:
                    selected = network.parse_proxy_port(value)
                except ValueError as error:
                    form.error = str(error)
                    return
                apply(False, selected, form)

            form = FormModal(custom.rstrip("…"), [("Proxy port", str(port), "1024–65535")], submit)
            self.push(form)

        def copy(text, label):
            self.launch(
                "Copying to clipboard",
                lambda: clipboard.copy(text, timeout=5),
                refresh=False,
                feedback=f"Copied {label}",
            )

        switch = (
            ModalItem("switch", "Switch to Proxy port", f"{address} · HTTP / SOCKS5 · TUN off",
                      action=lambda: apply(False))
            if self.tun else
            ModalItem("switch", "Switch to TUN", "System-wide VPN tunnel", action=lambda: apply(True))
        )  # fmt: skip
        state = "TUN" if self.tun else f"Proxy :{self.proxy_port}" if self.tun is False else "unknown"
        export = f"export http_proxy={url} https_proxy={url} all_proxy=socks5h://{address}"
        self.push(
            ListModal(
                "Traffic mode",
                [
                    switch,
                    ModalItem("port", custom, action=custom_port),
                    ModalItem("url", "Copy proxy URL", action=lambda: copy(url, "proxy URL")),
                    ModalItem("export", "Copy shell export", action=lambda: copy(export, "shell export")),
                ],
                stats=(Span(f" Current · {state} ", "warn" if self.tun is False else "muted"),),
            )
        )

    def toggle_ipv6(self):
        def loaded(current, _):
            if self.tun is False:
                detail = (
                    "TUN is currently off. Disabling IPv6 affects proxy-port and future TUN sessions. "
                    "Mihomo will restart."
                    if current
                    else "TUN is currently off. Enabling IPv6 affects proxy-port and future TUN sessions. "
                    "Mihomo will restart."
                )
            else:
                detail = (
                    "IPv6 traffic will connect directly on networks that support it. Mihomo will restart."
                    if current
                    else "IPv6 traffic will go through the VPN's TUN. Mihomo will restart."
                )
            verb = "off" if current else "on"
            self.confirm_action(
                f"Turn IPv6 {verb}?",
                detail,
                f"Turn {verb}",
                "Updating IPv6",
                lambda: network.set_ipv6(not current),
                feedback=f"IPv6 is {verb}",
            )

        self.launch("Checking IPv6", network.ipv6_now, refresh=False, done=loaded)

    def stop_vpn(self):
        self.confirm_action(
            "Stop the VPN?",
            "Mihomo stops. Apps connect directly until you start it again with SUPER+X.",
            "Stop",
            "Stopping VPN",
            lambda: client.power(False),
            danger=True,
            close=True,
            refresh=False,
        )

    def open_pools(self, *, actions=None):
        if not self.scope:
            self.new_pool()
            return
        if actions is None:
            actions = not self.total and not self.source and not self.pool_subscriptions()
        self.push(PoolPanel(self, actions=actions))

    def new_pool(self):
        def submit(name):
            name = name.strip()
            if not name or name.casefold() in {"all", "failover"}:
                form.error = "Choose a pool name other than All or Failover"
                return
            if any(name.casefold() == item.label.casefold() for item in self.left.items):
                form.error = "A pool with this name already exists"
                return

            def created(*_):
                self.pop()
                self.focus_pool(routing.pool_route(name))
                self.toast_message(f"Created {name} · a add link   A import   e link Telegram")

            self.launch("Creating pool", lambda: pools.create_pool(name), done=created)

        form = FormModal("New pool", [("Pool name", "", "pool name")], submit)
        self.push(form)

    @property
    def channels(self):
        return telegram.channels(self.sources, self.import_target())

    @property
    def source(self):
        return next(iter(self.channels.values()), None)

    def pool_subscriptions(self):
        if self.scope == "AUTO":
            return set(self.state.subscriptions())
        return {self.state.rec(n).get("provider-name") for n in self.node_ids(self.scope)}.intersection(
            self.state.subscriptions()
        )

    def attached_sources(self):
        providers = self.pool_subscriptions()
        providers.update(
            src.key
            for src in self.reports.get(self.scope, {})
            if src.kind == "subscription" and src.key in self.state.subscriptions()
        )
        return attached(self.scope, self.channels, providers, local=self.has_manual_links())

    def has_manual_links(self):
        if not self.import_target():
            return self.scope == "HAND"
        markers = {telegram.source_marker(k) for k in self.channels}
        return any(
            routing.is_link_provider(self.state.rec(n).get("provider-name"))
            and not ((m := settings.TELEGRAM_NODE.search(n)) and m[1] in markers)
            for n in self.node_ids(self.scope)
        )

    def source_status(self, src):
        running = self.refreshing.get(self.scope)
        if running and running[0] == src:
            return "Updating…", "accent"
        result = self.reports.get(self.scope, {}).get(src)
        if result:
            return ("Updated", "ok") if result[0] else ("Failed · retry", "bad")
        if src.kind == "telegram":
            ch = self.sources[src.key]
            return (display.ago(ch.refreshed) if ch.refreshed else "Never updated", "muted")
        if src.kind == "subscription":
            return self.provider_summary(self.state.providers[src.key]), "muted"
        return "Health check", "muted"

    def failed_sources(self):
        return tuple(src for src, (ok, _) in self.reports.get(self.scope, {}).items() if not ok)

    def refresh_pool(self, source=None):
        route = self.scope
        if self.left.item.kind != "pool":
            self.toast_message("Enable this pool first", "warn")
            return
        targets = (source,) if source else self.failed_sources()
        task = Refresh(
            route, self.import_target(), self.left.item.label, targets, local=self.has_manual_links()
        )
        self.queue_refresh(task)

    def queue_refresh(self, task):
        route = task.route
        if route in self.refreshing:
            self.toast_message("Already refreshing this pool", "warn")
            return
        if not task.targets:
            self.reports[route] = {}
        self.refreshing[route] = (None, 0, 0)
        self.toast = None
        self.worker.jobs.put(("job", (task, lambda: task.run(self.worker), True)))

    def refresh_panel(self):
        if isinstance(self.modal, PoolPanel):
            self.modal.refresh()

    def finish_refresh(self, task, error):
        route = task.route
        self.refreshing.pop(route, None)
        self.sources = telegram.telegram_sources(strict=False)
        self.refresh_panel()
        results = self.reports.get(route, {})
        failed = [src for src, (ok, _) in results.items() if not ok]
        if error:
            self.toast_message(f"{task.label} · {error}", "bad")
        elif failed:
            hint = "u retry" if route == self.scope else "open pool to retry"
            self.toast_message(f"{task.label} · {len(failed)} failed · {hint}", "warn")
        else:
            self.toast_message(f"{task.label} · refresh complete")

    def choose_channel(self, action):
        def choose(key):
            self.pop()
            action(key)

        self.push(
            ListModal(
                "Choose channel",
                [
                    ModalItem(key, source.channel, source.schedule, action=lambda key=key: choose(key))
                    for key, source in self.channels.items()
                ],
            )
        )

    def edit_source(self, key=None, *, extra=False):
        name = self.import_target()
        if not name:
            self.toast_message("Select an enabled custom pool or press n to create one", "warn")
            return
        if not extra and key is None:
            if len(self.channels) > 1:
                self.choose_channel(self.edit_source)
                return
            key = next(iter(self.channels), None)

        def linked(*_):
            self.sources = telegram.telegram_sources(strict=False)
            self.reports.pop(self.scope, None)
            self.pop()
            self.toast_message(f"Linked {name} · u refresh now")

        self.telegram_form(name, self.sources.get(key), linked, key=key, extra=extra)

    def unlink_source(self, key=None):
        name = self.import_target()
        if not key:
            if len(self.channels) > 1:
                self.choose_channel(self.unlink_source)
                return
            key = next(iter(self.channels))

        def unlinked(*_):
            self.sources.pop(key, None)
            self.reports.pop(self.scope, None)
            self.toast_message(f"Unlinked {self.left.item.label} channel")

        self.confirm_action(
            f"Unlink {self.sources[key].channel} from {name}?",
            "Scheduled refresh stops. The pool keeps its configs.",
            "Unlink",
            "Unlinking Telegram",
            lambda: telegram.save_telegram_source(name, None, key=key),
            danger=True,
            done=unlinked,
            refresh=False,
        )

    def clear_pool(self, name):
        provider = routing.pool_key(name)
        starred_count = sum(
            1
            for n in self.node_ids(routing.pool_route(name))
            if n in self.stars and self.state.rec(n).get("provider-name") == provider
        )
        if starred_count:
            noun = "config" if starred_count == 1 else "configs"
            lead = f"This empties the pool except for {starred_count} starred local {noun}. "
        else:
            lead = "This empties the pool. "
        self.confirm_action(
            f"Clear pool '{name}'?",
            lead + "Attached providers stay in Subscriptions. Mihomo will restart once.",
            "Clear pool",
            f"Clearing {name}",
            lambda: pools.clear_pool(name),
            danger=True,
        )

    def telegram_form(self, name, source, done, *, key=None, extra=False):
        channel, schedule, posts, keep = source[:4] if source else ("", "6h", 30, 10)

        def submit(channel, schedule, posts, keep):
            try:
                counts = int(posts), int(keep)
            except ValueError:
                form.error = "Posts and Keep must be whole numbers"
                return

            def save():
                settings = telegram.telegram_settings(channel, schedule, *counts)
                telegram.save_telegram_source(name, settings, key=key, extra=extra)
                return settings

            self.launch("Saving Telegram source", save, done=done, refresh=False)

        form = FormModal(
            f"Telegram · {name}",
            [
                ("Channel", channel, "@username, channel URL, or ID"),
                ("Schedule", schedule, "6h, 08:00,20:00 or off"),
                ("Posts", str(posts), "30"),
                ("Keep", str(keep), "10"),
            ],
            submit,
            note="Schedule examples 6h, 08:00,20:00, off.",
        )
        self.push(form)

    def saved_groups(self):
        def loaded(library, _):
            def rows():
                st = self.state
                saved = {}
                for kind, allowed in (
                    ("links", st.rec(settings.GROUP).get("all") or []),
                    ("subscriptions", st.subscriptions()),
                ):
                    for name, group in library[kind].items():
                        if name in allowed:
                            nodes, providers = saved.setdefault(group, (set(), set()))
                            (nodes if kind == "links" else providers).add(name)
                entries = [
                    ModalItem(
                        f"group:{name}",
                        name,
                        "saved group",
                        icon="󰓹",
                        action=lambda name=name, nodes=nodes, providers=providers: self.saved_members(
                            name, nodes, providers
                        ),
                    )
                    for name, (nodes, providers) in sorted(saved.items(), key=lambda pair: pair[0].casefold())
                ]
                if saved and st.providers:
                    entries.append(RULE)
                for name, provider in st.providers.items():
                    entries.append(
                        ModalItem(
                            f"provider:{name}",
                            name,
                            self.provider_summary(provider),
                            icon="󰇮",
                            action=lambda name=name: self.saved_members(name, set(), {name}),
                        )
                    )
                return entries

            self.push(ListModal("Saved groups & providers", load=rows))

        self.launch("Loading saved groups", storage.library, refresh=False, done=loaded)

    def saved_members(self, title, manual, providers):
        def rows():
            st = self.state
            subs = providers.intersection(st.subscriptions())
            entries = []
            if subs:
                entries.append(
                    ModalItem(
                        "refresh",
                        "Refresh subscriptions",
                        f"{len(subs)} in this group",
                        icon="󰑓",
                        action=lambda: self.update_subscriptions(subs),
                    )
                )
            matching = [
                name
                for name in st.rec(settings.GROUP).get("all") or []
                if not st.is_group(name)
                and (
                    st.rec(name).get("provider-name") in providers
                    or (name in manual and st.rec(name).get("provider-name") == settings.LINKS_PROVIDER)
                )
            ]
            matching.sort(key=lambda name: name not in self.stars)
            for name in matching:
                record = st.rec(name)
                history = display.hist(record)
                delay = history[-1] if history else 0
                starred = name in self.stars
                entries.append(
                    ModalItem(
                        f"node:{name}",
                        display.label(name),
                        display.ms(delay) if history else "pending",
                        icon="★" if starred else "",
                        role="warn" if starred else "fg",
                        detail_role=(display.dcol(delay) or "bad") if history else "muted",
                        action=lambda name=name: self.activate(name),
                    )
                )
            return entries

        self.push(ListModal(title, load=rows))

    def dispatch(self, action):
        match action:
            case "up" | "down" | "first" | "last" | "page-up" | "page-down":
                self.shift(action)
            case "prev-pool" | "next-pool":
                previous = self.scope
                self.remember_position()
                self.left.move("up" if action == "prev-pool" else "down")
                if self.scope != previous:
                    self.reset_scope()
            case "left" | "right" | "pane":
                self.focus = action if action != "pane" else ("left" if self.focus == "right" else "right")
            case "search":
                self.before_search = (self.focus, self.right.item.id)
                self.focus, self.searching = "right", True
                self.toast = None
                self.anchor = None
                self.rebuild()
            case "escape":
                if self.query or self.searching:
                    self.clear_search()
                elif self.star_filter:
                    self.star_filter = False
                    self.rebuild()
                elif self.gemini_only:
                    self.gemini_only = False
                    self.rebuild()
                elif self.marked:
                    self.marked.clear()
                    self.anchor = None
                else:
                    self.finished = True
            case "quit":
                self.finished = True
            case "help":
                self.open_help()
            case "mark" | "visual":
                self.mark(action == "visual")
            case "star":
                self.toggle_star()
            case "use":
                self.use()
            case "sort":
                modes = ("ping", "reliability", "country", "name")
                self.sort_mode = modes[(modes.index(self.sort_mode) + 1) % len(modes)]
                self.order.clear()
                self.anchor = None
                self.rebuild()
                self.toast_message(f"Sort by {self.sort_mode} · o change")
            case "star-filter":
                self.star_filter = not self.star_filter
                self.focus = "right"
                self.anchor = None
                self.rebuild()
            case "undo":
                self.launch(
                    "Restoring previous route",
                    lambda: self.change_route(history.undo),
                    close=True,
                    refresh=False,
                )
            case "visibility":
                if self.focus == "left" or self.left.item.kind == "disabled":
                    self.set_visibility()
                else:
                    self.toast_message("Switch to Pools to enable or disable a pool", "warn")
            case "copy" | "delete" | "keep-local":
                self.edit(action)
            case "all":
                self.worker.jobs.put(("sort", None))
            case "one":
                item = self.highlighted
                if item.kind in {"pool", "auto", "node"}:
                    self.worker.jobs.put(("one", self.scope if item.kind == "auto" else item.id))
                else:
                    self.toast_message("Highlight a config or enabled pool to test", "warn")
            case "actions":
                self.action_palette()
            case "stop":
                self.stop_vpn()
            case _:
                self.tools(action)

    def tools(self, action):
        if self.state is None:
            self.toast_message("Mihomo is offline", "bad")
            return
        item = self.highlighted
        match action:
            case "details":
                if item.kind in {"fold", "blank", "empty"}:
                    self.toast_message("Highlight a config or route to use this action", "warn")
                else:
                    self.show_details(self.scope if item.kind == "auto" else item.id)
            case "info":
                self.vpn_info()
            case "speed":
                self.speed_test()
            case "check-gemini":
                self.check_gemini()
            case "gemini-filter":
                self.toggle_gemini_filter()
            case "mark-gemini":
                self.mark_gemini_ok()
            case "default-order":
                self.open_order()
            case "manage-pool":
                self.open_pools()
            case "new-pool":
                self.new_pool()
            case "refresh-pool":
                self.refresh_pool()
            case "edit-source":
                self.edit_source()
            case "failover":
                self.activate("MAIN")
            case "add-link" | "add-sub":
                self.add_form(subscription=action == "add-sub")
            case "import":
                self.batch_menu()
            case "remove-sub":
                self.subscription_menu()
            case "update":
                self.update_subscriptions()
            case "ipv6":
                self.toggle_ipv6()
            case "traffic-mode":
                self.open_traffic_mode()

    def key(self, key):
        modal = self.modal
        if isinstance(modal, Confirm):
            if key in {"left", "right", "tab", "backtab", "h", "l"}:
                self.confirm_yes = not self.confirm_yes
            elif key in {"enter", "esc", "ctrl+c", "n", "N", "y", "Y"}:
                self.pop()
                modal.reply(key.lower() == "y" or (key == "enter" and self.confirm_yes))
        elif isinstance(modal, BusyModal):
            if key in {"q", "ctrl+c"}:
                self.finished = True
        elif modal == "help":
            self.help_key(key)
        elif modal is not None:
            modal.key(self, key)
        elif self.searching:
            self.search_key(key)
        elif action := KEY_ACTIONS.get(key):
            self.dispatch(action)

    def check_gemini(self):
        if self.state is None:
            self.toast_message("Mihomo is offline", "bad")
            return
        names = self.node_ids(self.scope)
        targets = (
            [n for n in names if n in self.marked]
            if self.marked
            else [n for n in names if self.nodes[n].delay > 0]
        )
        if not targets:
            self.toast_message("No alive configs in this pool to check (press r to ping)", "warn")
            return
        if self.gemini_cancel is not None:
            self.gemini_cancel.set()
        cancel = self.gemini_cancel = threading.Event()
        self.gemini_pending = set(targets)
        self.gemini_progress = (0, len(targets))
        st = self.state

        def run():
            def on_one(name, res):
                self.worker.emit(("gemini-one", cancel, name, res))

            results, _, error = self.worker.operation(
                lambda: gemini.check_gemini_nodes(st, targets, on_result=on_one, cancel=cancel)
            )
            self.worker.emit(("gemini-done", cancel, results if isinstance(results, dict) else {}, error))

        threading.Thread(target=run, daemon=True).start()

    def toggle_gemini_filter(self):
        self.gemini_only = not self.gemini_only
        if self.gemini_only and not self.gemini_pending:
            names = self.node_ids(self.scope)
            if not any(n in self.gemini for n in names):
                self.check_gemini()
        self.rebuild()

    def mark_gemini_ok(self):
        ok_nodes = {
            n for n in self.node_ids(self.scope) if (g := self.gemini.get(n)) is not None and g.status == "ok"
        }
        if not ok_nodes:
            self.toast_message("No Gemini-working configs in this pool yet (press c to check)", "warn")
            return
        local_ok = {
            n
            for n in ok_nodes
            if (p := self.state.rec(n).get("provider-name")) == settings.NODES_PROVIDER
            or routing.is_link_provider(p)
        }
        self.marked = ok_nodes
        self.focus = "right"
        self.anchor = None
        hint = " (press D to keep only marked)" if local_ok else ""
        self.toast_message(f"Marked {len(ok_nodes)} Gemini-working configs{hint}")

    def events(self):
        changed = False
        while True:
            try:
                event, *args = self.worker.events.get_nowait()
            except queue.Empty:
                return changed
            changed = True
            match event:
                case "snapshot":
                    self.update(*args)
                case "error":
                    self.toast_message(args[0], "bad")
                case "probe":
                    self.probing = args[0]
                case "tested":
                    self.probing = ""
                    self.tested = args[0]
                    self.update(*args[1:])
                case "confirm":
                    question, detail, yes, reply = args
                    self.asking(question, detail, yes, reply.put, danger=True)
                case "speed":
                    modal, run, got, elapsed = args
                    if not run.is_set():
                        modal.transferred, modal.elapsed = got, elapsed
                case "speed-started":
                    modal, run, started = args
                    if not run.is_set():
                        modal.started = started
                case "background":
                    owner, done, result, error = args
                    if owner in self.modals:
                        done(result, error)
                case "gemini-one":
                    cancel, name, res = args
                    if cancel is self.gemini_cancel:
                        self.gemini[name] = res
                        self.gemini_pending.discard(name)
                        done_n, total_n = self.gemini_progress
                        self.gemini_progress = (min(total_n, done_n + 1), total_n)
                        if self.gemini_only:
                            self.rebuild()
                case "gemini-done":
                    cancel, results, error = args
                    if cancel is self.gemini_cancel:
                        self.gemini_pending.clear()
                        self.gemini_progress = (0, 0)
                        if results:
                            self.gemini.update(results)
                        self.rebuild()
                        if error:
                            self.toast_message(error, "bad")
                        elif results:
                            ok_n = sum(1 for r in results.values() if r.status == "ok")
                            role = "ok" if ok_n else "warn"
                            hint = " (press C to filter)" if ok_n and not self.gemini_only else ""
                            self.toast_message(f"Gemini: {ok_n}/{len(results)} working{hint}", role)
                case "refresh-start":
                    route, src, index, total = args
                    self.refreshing[route] = (src, index, total)
                    self.refresh_panel()
                case "refresh-result":
                    route, src, ok, report = args
                    self.reports.setdefault(route, {})[src] = (ok, report)
                    self.refresh_panel()
                case "done":
                    modal, (result, output, error) = args
                    if isinstance(modal, Refresh):
                        self.finish_refresh(modal, error)
                        continue
                    self.pop()
                    if error:
                        if "\n" in error:
                            self.text_card("Operation failed", error, "bad")
                        else:
                            self.toast_message(error, "bad")
                    elif modal.close:
                        self.finished = True
                        self.final_output = output
                    elif modal.done:
                        modal.done(result, output)
                    elif result is not False:
                        message = modal.feedback or (output.strip().splitlines() or ["Done"])[-1]
                        self.toast_message(message.replace("config(s)", "configs"))
