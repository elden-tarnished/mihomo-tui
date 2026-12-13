"""Pool management occupies the config pane. Navigation never changes the route."""

from __future__ import annotations

from . import display, settings, telegram
from .widgets import RULE, ListModal, ModalItem


class PoolPanel(ListModal):
    def __init__(self, menu, *, actions=False):
        self.menu = menu
        self.route = menu.scope
        self.actions = actions or menu.left.item.kind == "disabled"
        self.sources = {}
        super().__init__(f"Pool · {menu.left.item.label}", load=self.build)

    def invoke(self, action):
        self.menu.pop()
        if self.route == self.menu.scope:
            action()
        else:
            self.menu.toast_message("Pool changed · reopen its actions", "warn")

    def build(self):
        menu = self.menu
        route = self.route
        self.shortcuts.clear()
        if menu.scope != route:
            return []
        name = menu.left.item.label
        enabled = menu.left.item.kind == "pool"
        named = route.startswith(settings.POOL_PREFIX)
        rows = []

        def add(key, title, detail, action, *, role="fg"):
            def run():
                self.invoke(action)

            badge = "Space" if key == "space" else key
            rows.append(ModalItem(key or title, title, detail, badge=badge, role=role, action=run))
            if key:
                self.shortcuts[key] = run

        if enabled:
            self.shortcuts["u"] = menu.refresh_pool
            add("A", "Import clipboard", "Review before adding", menu.batch_menu)
            if route != "AUTO":
                add("a", "Add link", "One config", menu.add_form)
            if route != "HAND":
                add("s", "Add subscription", "Provider URL", lambda: menu.add_form(subscription=True))
            if named:
                add(
                    "e",
                    "Edit Telegram" if menu.source else "Link Telegram",
                    "Channel and schedule",
                    menu.edit_source,
                )
                if menu.source:
                    add("+", "Add channel", "Keep existing channels", lambda: menu.edit_source(extra=True))
            rows.append(RULE)
        add("n", "New pool", "Create and focus", menu.new_pool)
        add("f", "Fallback order", "Set pool priorities", menu.open_order)
        add("", "Saved groups", "Providers and batches", menu.saved_groups)
        if named:
            rows.append(RULE)
            add("space", "Disable pool" if enabled else "Enable pool", "Keep configs", menu.set_visibility)
            if enabled:
                if menu.source:
                    add("", "Unlink Telegram", "Keep configs", menu.unlink_source)
                add("", "Clear pool", "Keep starred links", lambda: menu.clear_pool(name), role="bad")
        elif route == "AUTO":
            rows.append(RULE)
            add("S", "Remove subscription", "From every pool", menu.subscription_menu, role="bad")
        self.sources = {}
        if self.actions or not enabled:
            return rows

        entries = []
        for src in menu.attached_sources():
            token = src.kind + ":" + src.key
            self.sources[token] = src
            detail, role = menu.source_status(src)
            entries.append(
                ModalItem(
                    token, src.label, detail, detail_role=role, action=lambda src=src: menu.refresh_pool(src)
                )
            )
        if not entries:
            entries.append(
                ModalItem(
                    "empty", "Add subscription", "No sources yet", badge="s", action=self.shortcuts["s"]
                )
            )
        return entries

    @property
    def selected_source(self):
        return self.sources.get(self.view.item.id)

    def members(self):
        menu = self.menu
        src = self.selected_source
        if not src:
            return []
        names = menu.node_ids(self.route)
        if src.kind == "telegram":
            marker = telegram.source_marker(src.key)
            names = [n for n in names if (m := settings.TELEGRAM_NODE.search(n)) and m[1] == marker]
        elif src.kind == "subscription":
            names = [n for n in names if menu.state.rec(n).get("provider-name") == src.key]
        elif src.kind == "local":
            providers = set(menu.state.subscriptions())
            markers = {telegram.source_marker(k) for k in menu.channels}
            names = [
                n
                for n in names
                if menu.state.rec(n).get("provider-name") not in providers
                and not ((m := settings.TELEGRAM_NODE.search(n)) and m[1] in markers)
            ]
        return sorted(
            names, key=lambda n: (n not in menu.stars, menu.nodes[n].delay <= 0, menu.nodes[n].delay)
        )

    def summary(self):
        menu = self.menu
        src = self.selected_source
        if not src:
            return []
        if src.kind == "telegram":
            ch = menu.sources[src.key]
            age = display.ago(ch.refreshed) if ch.refreshed else "never"
            return [
                ("Source", "Telegram"),
                ("Schedule", ch.schedule),
                ("Updated", age),
                ("Posts", str(ch.posts)),
                ("Keep", str(ch.keep)),
            ]
        if src.kind == "subscription":
            provider = menu.state.providers.get(src.key, {})
            return [
                ("Provider", src.label),
                ("Health", menu.provider_summary(provider)),
                ("Updated", (provider.get("updatedAt") or "—")[:16].replace("T", " ")),
            ]
        names = self.members()
        return [
            ("Source", "Manual"),
            ("Configs", str(len(names))),
            ("Alive", str(sum(menu.nodes[n].delay > 0 for n in names))),
            ("Starred", str(sum(n in menu.stars for n in names))),
        ]

    def key(self, menu, key):
        if key in {"q", "ctrl+c"}:
            menu.finished = True
        elif key in {"p", "h", "left"}:
            menu.pop()
        elif key in {"[", "]", "tab", "backtab", "right", "l"}:
            menu.pop()
            if key in {"[", "]"}:
                menu.dispatch("prev-pool" if key == "[" else "next-pool")
                menu.open_pools(actions=self.actions if menu.total else None)
            else:
                menu.open_pools(actions=not self.actions)
        elif key == "e" and (src := self.selected_source) and src.kind == "telegram":
            self.invoke(lambda: menu.edit_source(src.key))
        else:
            super().key(menu, key)
