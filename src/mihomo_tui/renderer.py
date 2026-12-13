"""Draw the picker and its dialogs into a terminal-sized frame."""

from __future__ import annotations

import re
import textwrap
import time

from . import display, gemini, routing, settings, telegram
from .keys import CATEGORIES, COMMANDS
from .panel import PoolPanel
from .terminal import Span, cells, clean, fit, fixed, metadata_rows, slice_line, text_rows, wrap_text
from .widgets import RULE, CardModal, Confirm, FormModal, Item, ListModal, OrderModal, SpeedModal


def compact_name(node):
    label = node.label
    if settings.TELEGRAM_NODE.search(node.name):
        label = re.sub(r"\s*[-|·]?\s*@[a-zA-Z0-9_]+(?= · [a-f0-9]{4}$)", "", label)
    return label


class Renderer:
    def __init__(self, menu, cols, rows):
        self.menu = menu
        self.cols, self.rows = cols, rows
        self.left_w = 30 if cols >= 96 else 24 if cols >= 76 else 19
        self.right_w = cols - self.left_w - 1
        self.middle_h = rows - 4
        self.history_w = 0 if cols < 80 or (menu.searching and cols < 104) else 7 if cols < 96 else 10
        self.show_gemini = menu.has_gemini_column() and cols >= 68
        self.cursor = None
        self.now = time.monotonic()

    def spinner(self):
        glyphs = settings.SPINNER
        return glyphs[int(self.now / 0.12) % len(glyphs)]

    def status(self):
        menu = self.menu
        if menu.probing:
            what = fit(clean(menu.probing), 14)
            word = " testing "
            status = Span(self.spinner() + word + what, "accent")
        elif menu.gemini_pending:
            done_n, total_n = menu.gemini_progress
            status = Span(f"{self.spinner()} gemini {done_n}/{total_n}", "accent")
        elif not menu.online:
            status = Span(
                "connecting…" if menu.connecting else "mihomo offline", "muted" if menu.connecting else "bad"
            )
        elif menu.tested:
            status = Span(f"tested {menu.tested}", "muted")
        else:
            status = Span("ready", "muted")
        right = [status]
        if (
            menu.quota
            and self.cols >= 86
            and (menu.scope == "AUTO" or menu.quota[0] in menu.pool_subscriptions())
        ):
            name, suffix, role = menu.quota
            right[:0] = [Span(f"󰀪 {fit(name, 13)} {suffix}", role), Span("   ")]
        available = self.cols - cells(right)
        if menu.state is None:
            vpn = [Span(" 󰖂 VPN", "accent", True)]
            return [*fixed(vpn, available), *right]

        chain = menu.state.chain()
        _, node, _, delay, *_via = display.in_use(menu.state)
        role = (delay.role or "bad") if menu.online else "muted"
        prefix = [Span("  Active" if menu.online else "  Last route", "muted", True)]
        if menu.tun is False:
            prefix.append(
                Span(f"  PROXY :{menu.proxy_port}" if menu.proxy_port else "  TUN off", "warn", True)
            )
        prefix.append(Span("  ● ", role))
        latency = Span("  " + delay.text, role)
        budget = available - cells(prefix) - display.width(latency.text) - 3
        name = (
            "No reachable node"
            if menu.active in {"COMPATIBLE", "REJECT", "REJECT-DROP"}
            else clean(node.text)
        )
        pool = display.pool_label(menu.active_pool) if menu.active_pool else ""
        if menu.route == "MAIN":
            pool = "Failover · " + pool if pool else "Failover"
        route = clean(pool) + " / " if pool else ""
        if display.width(route) + 10 > budget:
            route = ""
        label = fit(name, budget - display.width(route))
        left = [*prefix, Span(route, "accent"), Span(label, "fg", True), latency]
        if len(chain) == 1:
            left = [*prefix, Span("No active route", "muted")]
        return [*fixed(left, available), *right]

    def pane_rule(self, title, width, focused, *, stats=(), lead="─── "):
        rule, label = ("accent", "accent") if focused else ("line", "muted")
        body = [
            Span(lead, rule),
            Span(fit(title, width - cells(stats) - 8), label, focused),
            Span(" ", rule),
        ]
        tail = [*stats, Span("──", rule)] if stats else []
        return [*fixed(body, width - cells(tail), fill="─", role=rule), *tail]

    def header(self):
        menu = self.menu
        stats = [Span(f" {menu.alive}/{menu.total} alive", "muted")]
        if menu.sort_mode != "ping":
            stats.append(Span(" · " + menu.sort_mode, "loc"))
        if menu.star_filter:
            stats.append(Span(" · Starred only", "warn"))
        elif menu.starred_in_scope:
            stats.append(Span(f" · ★ {menu.starred_in_scope}", "warn"))
        if menu.gemini_only:
            stats.append(Span(" · Gemini only", "ok"))
        if menu.marked:
            stats.append(Span(f" · {len(menu.marked)} marked", "accent"))
        stats.append(Span(" "))
        scope = clean(menu.left.item.label) or "Connecting"
        while len(stats) > 1 and cells(stats) + display.width(scope) + 18 > self.right_w:
            stats.pop(0)
        title = f"Configs · {scope}"
        panel = isinstance(menu.modal, PoolPanel)
        if panel:
            title = clean(menu.modal.title)
            stats = [Span(f" {menu.alive}/{menu.total} alive ", "muted")] if self.right_w >= 48 else []
        elif menu.searching:
            title = "Search · all pools"
            stats = []
        return [
            *self.pane_rule(
                "Pools",
                self.left_w,
                menu.focus == "left" and not panel,
                stats=[Span(f" {len(menu.left.items)} ", "muted")],
            ),
            Span("┬", "line"),
            *self.pane_rule(title, self.right_w, panel or menu.focus == "right", stats=stats, lead="─ "),
        ]

    def pool_row(self, item, selected):
        menu = self.menu
        focused = selected and menu.focus == "left" and not isinstance(menu.modal, PoolPanel)
        active = item.id == menu.active_pool
        disabled = item.kind == "disabled"
        cursor = "▌" if focused else "▸" if selected and not active else " "
        mark = "●" if active else "○" if disabled else " "
        lead = [Span(cursor, "accent"), Span(f"{mark} ", "muted" if disabled else "ok")]
        alive, total, best = menu.pool_stats[item.id]
        count = f"{alive}/{total}"
        if len(count) > 6:
            count = f"{alive * 100 // total}%"
        if item.id in menu.refreshing:
            status = [Span(self.spinner() + " " + count, "accent")]
        elif any(not ok for ok, _ in menu.reports.get(item.id, {}).values()):
            status = [Span("! " + count, "bad")]
        elif disabled:
            status = [Span("disabled", "muted")]
        elif not total:
            status = [Span("empty", "muted")]
        else:
            health = "ok" if alive == total else "warn" if alive else "muted"
            status = [Span(count, health)]
            if self.left_w >= 30:
                ping = f"{best}ms" if best else "—"
                status.append(Span(ping.rjust(7), display.dcol(best) if best else "muted"))
        budget = self.left_w - cells(status) - 1
        role = "muted" if disabled else "accent" if selected else "fg"
        name = Span(fit(clean(item.label), budget - 4), role, active or selected)
        line = [*fixed([*lead, name], budget), *status, Span(" ")]
        return fixed(line, self.left_w, background="panel" if focused else "panel_alt" if selected else "")

    def inspector(self):
        menu = self.menu
        item = menu.left.item if isinstance(menu.modal, PoolPanel) else menu.highlighted
        node = menu.nodes.get(item.id) if item.kind == "node" else None
        ipv6 = "on" if menu.ipv6 else "off" if menu.ipv6 is not None else "—"
        if isinstance(menu.modal, PoolPanel) and menu.modal.selected_source:
            values = [(label, value, "fg") for label, value in menu.modal.summary()]
            values.extend([("", "", "fg")] * (5 - len(values)))
        elif node:
            rec = menu.state.rec(node.name)
            protocol = display.short_type(rec) + (" · UDP" if rec.get("udp") else "")
            source = rec.get("provider-name")
            if not source or source == settings.NODES_PROVIDER or routing.is_link_provider(source):
                source = menu.section_label(node.section)
            if marker := settings.TELEGRAM_NODE.search(node.name):
                source = next(
                    (v.channel for k, v in menu.sources.items() if telegram.source_marker(k) == marker[1]),
                    source,
                )
            if node.name in menu.stars:
                source = f"★ {source}"
            history = node.history
            health = f"{sum(delay > 0 for delay in history)}/{len(history)} ok" if node.delay else "dead"
            checks = " ".join(str(delay) if delay > 0 else "×" for delay in history[-4:])
            if menu.ipv6 is not None:
                ipv6 += " (TUN)" if menu.ipv6 else " (direct)"
            if node.name in menu.gemini_pending:
                last_row = ("Gemini", "checking…", "accent")
            elif gem := menu.gemini.get(node.name):
                gem_role = {
                    "ok": "ok",
                    "sorry": "warn",
                    "poison": "bad",
                    "geo": "bad",
                    "blocked": "bad",
                }.get(gem.status, "muted")
                last_row = ("Gemini", gemini.gemini_summary(gem), gem_role)
            else:
                last_row = ("IPv6", ipv6, "fg")
            values = (
                ("Proto", protocol, "fg"),
                ("Source", source, "fg"),
                ("Health", health, "ok" if node.delay else "bad"),
                ("Checks", checks or "—", "fg"),
                last_row,
            )
        elif menu.state is not None:
            scope = menu.scope
            disabled = menu.left.item.kind == "disabled"
            source = menu.source
            kind = (
                "Disabled"
                if disabled
                else "Telegram"
                if source
                else "Links"
                if scope == "HAND"
                else "HTTP"
                if scope == "AUTO"
                else "Mixed"
                if menu.pool_subscriptions()
                else "Links"
            )
            alive, total, best = menu.pool_stats.get(scope, (0, 0, 0))
            end = menu.state.chain(scope)[-1]
            route = display.label(end) if end in menu.nodes and item.kind != "auto" else "fastest alive"
            if disabled:
                route = "—"
            values = (
                ("Source", kind, "muted" if disabled else "fg"),
                ("Channel", source.channel, "accent") if source else ("Route", route if total else "—", "fg"),
                ("Alive", f"{alive}/{total}", "ok" if alive else "muted"),
                ("Best", f"{best} ms" if best else "down", display.dcol(best) or "bad"),
                ("Refresh", source.schedule, "fg") if source else ("IPv6", ipv6, "fg"),
            )
        else:
            values = [(label, "—", "muted") for label in ("Type", "Route", "Alive", "Best", "IPv6")]
        if menu.tun is False and not (menu.source and not node) and not isinstance(menu.modal, PoolPanel):
            values = (
                *values[:-1],
                ("Traffic", f"Proxy :{menu.proxy_port}" if menu.proxy_port else "TUN off", "warn"),
            )
        label_w = max(8, max(len(label) for label, _, _ in values) + 1)
        return [
            self.pane_rule(
                "Source details"
                if isinstance(menu.modal, PoolPanel) and menu.modal.selected_source
                else "Config details"
                if node
                else "Pool details",
                self.left_w,
                False,
            ),
            *(
                fixed(
                    [
                        Span("  " + label.ljust(label_w), "muted"),
                        Span(fit(clean(value), max(1, self.left_w - label_w - 3)), role),
                        Span(" "),
                    ],
                    self.left_w,
                )
                for label, value, role in values
            ),
        ]

    def left_pane(self):
        layout = []
        height = self.middle_h - (6 if self.middle_h >= 14 else 0)
        for index, item in self.menu.left.visible(height):
            line = self.pool_row(item, index == self.menu.left.index)
            border = (
                self.menu.left.scrollbar(index - self.menu.left.offset)
                if len(self.menu.left.items) > height
                else Span("│", "line")
            )
            layout.append([*fixed(line, self.left_w), border])
        blank = [Span(" " * self.left_w), Span("│", "line")]
        layout.extend([blank] * (height - len(layout)))
        if self.middle_h >= 14:
            layout.extend(
                [*line, Span("┤" if i == 0 else "│", "line")] for i, line in enumerate(self.inspector())
            )
        return layout

    def input_line(self, query, label, end, width, *, at, active, placeholder=""):
        end_width = display.width(end)
        query_w = max(0, width - display.width(label) - end_width - 2)
        tail = query
        while display.width(tail) > query_w:
            tail = tail[1:]
        if tail != query and query_w:
            tail = "…" + (tail[1:] if tail else "")
        if active:
            self.cursor = at[0], at[1] + display.width(label + tail)
        value = Span(tail) if query else Span(placeholder, "muted")
        left = fixed([Span(label, "accent"), value], width - end_width)
        return [*left, Span(end, "muted")]

    def grid(self, gutter, ping, history, country, name, *, gemini=None):
        tail = [Span("  "), country, Span("  "), ping]
        if self.history_w:
            tail += [Span("  "), *fixed(history, self.history_w)]
        if self.show_gemini:
            tail += [Span("  "), gemini or Span("     ")]
        tail.append(Span("  "))
        if self.menu.searching and self.cols >= 80:
            tail = [*fixed([Span(clean(self.row_pool), "muted")], 15), *tail]
        return [*gutter, *fixed(name, self.right_w - cells(gutter) - cells(tail)), *tail]

    def column_headers(self):
        self.row_pool = "POOL"
        return self.grid(
            [Span("   ")],
            Span("   PING", "muted", True),
            [Span("HISTORY".ljust(self.history_w), "muted", True)],
            Span("CC", "muted", True),
            [Span("CONFIG", "muted", True)],
            gemini=Span("GEM  ", "muted", True) if self.show_gemini else None,
        )

    def config_row(self, item, selected):
        menu = self.menu
        focused = selected and menu.focus == "right"
        cursor = Span("▌" if focused else " ", "accent")
        background = "panel" if focused else ""
        self.row_pool = item.label if item.kind == "node" else ""
        if item.kind == "section":
            line = [Span("   " + clean(item.label), "warn" if item.label.startswith("★") else "muted", True)]
        elif item.kind == "fold":
            opened = (menu.scope, item.label) in menu.opened
            line = [
                cursor,
                Span("  "),
                Span("▾" if opened else "▸", "accent"),
                Span(f" {item.count} dead nodes  (⏎ {'hide' if opened else 'expand'})", "muted"),
            ]
        elif item.kind == "auto":
            active = menu.route == menu.scope and menu.using_auto()
            line = [
                cursor,
                Span("● " if active else "  ", "ok"),
                Span("Auto", "accent", True),
                Span(" · fastest in this pool", "muted"),
            ]
        elif item.kind == "node":
            node = menu.nodes[item.id]
            dead = node.delay <= 0
            starred = item.id in menu.stars
            mark = "󰄬" if item.id in menu.marked else "●" if item.id == menu.active else " "
            delay = display.live_delay(node.delay)
            history = node.history[-self.history_w :] if self.history_w else []
            spark = [Span(" " * (self.history_w - len(history)))]
            spark.extend(Span(cell.text, cell.role or "muted") for cell in display.spark(history, dead)[1:])
            star = [Span("★ ", "warn")] if starred else []
            price = [Span(f" {node.price}", "muted")] if node.price else []
            label = compact_name(node)
            if menu.searching and self.cols < 80:
                label = item.label + " / " + label
            gem_span = None
            if self.show_gemini:
                badge_text, badge_role = gemini.gemini_badge(
                    menu.gemini.get(node.name), pending=node.name in menu.gemini_pending
                )
                badge_pad = " " * max(0, 5 - display.width(badge_text))
                role = "bar" if dead and badge_role == "ok" else badge_role
                gem_span = Span(fit(badge_text, 5) + badge_pad, role)
            line = self.grid(
                [cursor, Span(mark + " ", "ok" if mark == "●" else "accent")],
                Span(fit(delay.text.strip(), 7).rjust(7), delay.role or "fg"),
                spark,
                Span(node.country.ljust(2), "bar" if dead else "loc"),
                [*star, Span(label, "bar" if dead else "fg", focused), *price],
                gemini=gem_span,
            )
        else:
            line = []
        return fixed(line, self.right_w, background=background)

    def right_pane(self):
        menu = self.menu
        rows = []
        if menu.searching or menu.query:
            rows.append(
                self.input_line(
                    menu.query,
                    "  󰍉 ",
                    f"{menu.matches} found  ",
                    self.right_w,
                    at=(2, self.left_w + 1),
                    active=menu.searching,
                )
            )
            rows.append([Span("─" * self.right_w, "line")])
        rows.append(fixed(self.column_headers(), self.right_w))
        height = self.middle_h - len(rows)
        listing = []
        if (menu.query or menu.searching) and not menu.matches:
            message = "No matching configs · try a pool, country or source"
        elif menu.star_filter and not menu.matches:
            message = "No starred configs here · * show all"
        elif menu.left.item.kind == "disabled" and not menu.search_routes:
            pool = clean(menu.left.item.label)
            message = f"{pool} is disabled. Press Enter to enable it."
        elif not menu.online:
            message = "Waiting for Mihomo…"
        elif menu.gemini_only and not menu.matches:
            message = (
                "Checking Gemini support…"
                if menu.gemini_pending
                else "No Gemini-working configs in this pool (press c to check or C to show all)"
            )
        elif not menu.total:
            message = "No configs in this pool · p actions  A import" if menu.scope else "No pools · n create"
            if menu.source:
                message = "No configs in this pool · u refresh Telegram"
        else:
            message = ""
        for index, item in menu.right.visible(height):
            line = self.config_row(item, index == menu.right.index)
            if len(menu.right.items) > height:
                bar = menu.right.scrollbar(index - menu.right.offset)
                line = [
                    *slice_line(line, 0, self.right_w - 1),
                    bar._replace(background=line[-1].background),
                ]
            listing.append(line)
        blank = [Span(" " * self.right_w)]
        listing.extend([blank] * (height - len(listing)))
        auto_only = len(menu.right.items) == 1 and menu.right.item.kind == "auto"
        if message and (not menu.right.items or auto_only):
            lines = textwrap.wrap(message, width=self.right_w - 4, break_long_words=True)
            first = max(len(menu.right.items), (height - len(lines)) // 2)
            for row, line in enumerate(lines[: height - first], first):
                text = fit(line, self.right_w - 4)
                left = (self.right_w - display.width(text)) // 2
                listing[row] = fixed([Span(" " * left), Span(text, "muted")], self.right_w)
        return rows + listing

    def pool_panel(self, panel):
        """Use the full config column. Keep the pool rail and route visible."""
        width = self.right_w
        rows = []
        rows.append(
            [
                Span("   Sources", "muted" if panel.actions else "accent", not panel.actions),
                Span("   /   ", "line"),
                Span("Actions", "accent" if panel.actions else "muted", panel.actions),
            ]
        )
        for index, item in panel.view.visible(
            self.middle_h - 1 if panel.actions else max(2, self.middle_h // 3)
        ):
            if item.kind == "rule":
                rows.append([Span("  " + "─" * (width - 4), "line")])
                continue
            row = panel.entries[item.id]
            chosen = index == panel.view.index
            mark = Span("▌ " if chosen else "  ", "accent")
            short = Span(f"{row.badge:>5}  ", "key", True) if panel.actions else Span(" ")
            title = Span(clean(row.title), row.role, chosen)
            status = Span(clean(row.detail), row.detail_role)
            label_width = min(31, max(27, width // 2)) if width >= 52 else width - 1
            if not panel.actions:
                label_width = width - min(width // 2, display.width(status.text) + 2) - 1
            line = fixed([mark, short, title], label_width)
            if not panel.actions or width >= 52:
                if panel.actions:
                    line += [Span("  ")]
                if chosen and status.role == "muted":
                    status = status._replace(role="fg")
                line += fixed([status], width - cells(line) - 1)
            line.append(panel.view.scrollbar(index - panel.view.offset))
            rows.append(fixed(line, width, background="panel" if chosen else ""))
        if not panel.actions and (src := panel.selected_source):
            report = self.menu.reports.get(self.menu.scope, {}).get(src)
            rows.extend([[], [Span("  " + "─" * (width - 4), "line")]])
            if report:
                ok, text = report
                rows.extend(text_rows(text, width, "ok" if ok else "bad")[:2])
            members = panel.members()
            rows.append(
                [
                    Span(
                        f"   {len(members)} " + ("config" if len(members) == 1 else "configs"), "accent", True
                    ),
                    Span("    e edit channel   + add channel" if src.kind == "telegram" else "", "muted"),
                ]
            )
            if members:
                rows.append(self.column_headers())
                for name in members[: max(0, self.middle_h - len(rows))]:
                    rows.append(self.config_row(Item("node", name), False))
        rows.extend([[]] * (self.middle_h - len(rows)))
        return [fixed(row, width) for row in rows[: self.middle_h]]

    def context(self):
        menu = self.menu
        panel = isinstance(menu.modal, PoolPanel)
        if menu.toast and self.now < menu.toast[2]:
            message, role, _ = menu.toast
            return message, role
        if menu.searching:
            return "Tab jump to pool · Esc cancel", "accent"
        if menu.refreshing:
            route = menu.scope if menu.scope in menu.refreshing else next(iter(menu.refreshing))
            source, n, count = menu.refreshing[route]
            message = f"{self.spinner()} {display.pool_label(route)}"
            if source:
                message += f" · {n}/{count}  {source.label}"
            else:
                message += " · refresh queued"
            return message, "accent"
        if menu.failed_sources():
            src = menu.failed_sources()[0]
            return f"{src.label} failed · u retry", "warn"
        if panel:
            selected = menu.modal.selection
            if menu.modal.actions and selected:
                return selected.detail, "muted"
            if not menu.modal.selected_source:
                return "No sources · s add subscription", "muted"
            return "Enter refreshes one source · u refreshes the pool", "muted"
        if menu.left.item.kind == "disabled":
            return "Disabled · Enter to enable", "muted"
        if menu.marked:
            return f"{len(menu.marked)} marked · Esc clear", "accent"
        if menu.right.item.kind == "fold" and menu.focus == "right":
            return "Enter toggles unreachable configs", "muted"
        if menu.total and menu.online:
            item = menu.highlighted
            target = compact_name(menu.nodes[item.id]) if item.kind == "node" else "Auto"
            if (
                item.kind == "node"
                and item.id == menu.active
                and (menu.route == menu.active or (menu.route == menu.scope and not menu.using_auto()))
            ):
                return "Current config · i details  o sort  * starred", "muted"
            if item.kind == "empty":
                return "Esc clears filters", "muted"
            return f"Enter selects {target} in {menu.left.item.label}", "muted"
        return "", "muted"

    def footer(self):
        menu = self.menu
        if isinstance(menu.modal, PoolPanel) and menu.left.item.kind == "disabled":
            hints = [("⏎", "run"), ("Space", "enable"), ("[]", "pool"), ("Esc", "back")]
        elif isinstance(menu.modal, PoolPanel):
            hints = [
                ("⏎", "run" if menu.modal.actions or not menu.modal.selected_source else "refresh one"),
                ("Tab", "sources" if menu.modal.actions else "actions"),
                ("u", "retry" if menu.failed_sources() else "refresh"),
                ("[]", "pool"),
                ("Esc", "back"),
            ]
        elif menu.searching:
            hints = [("", "Type to filter"), ("↑/↓", "move"), ("⏎", "select"), ("Esc", "cancel")]
        elif menu.left.item.kind == "disabled":
            hints = [("⏎", "enable"), ("p", "manage"), ("n", "new"), ("?", "help"), ("q", "quit")]
        elif menu.focus == "left":
            hints = [
                ("⏎", "activate" if menu.total else "actions"),
                ("l", "configs"),
                (
                    "u",
                    "retry"
                    if menu.failed_sources()
                    else "refresh TG"
                    if menu.source and not menu.pool_subscriptions()
                    else "refresh",
                ),
                ("p", "manage"),
                ("n", "new"),
            ]
            if menu.import_target():
                hints.extend([("e", "channel"), ("Space", "disable")])
            hints.extend([("f", "order"), ("?", "help"), ("q", "quit")])
        elif menu.marked:
            hints = [
                ("", f"{len(menu.marked)} marked"),
                ("v", "toggle"),
                ("V", "range"),
                ("b", "star"),
                ("y", "copy"),
                ("d", "delete"),
                ("D", "keep"),
                ("Esc", "clear"),
            ]
        else:
            hints = [
                ("⏎", "use" if menu.total else "actions"),
                ("[]", "switch"),
                ("/", "search"),
                (
                    "u",
                    "retry"
                    if menu.failed_sources()
                    else "refresh TG"
                    if menu.source and not menu.pool_subscriptions()
                    else "refresh",
                ),
                ("p", "manage"),
                ("b", "star"),
                ("v", "mark"),
                (":", "commands"),
                ("?", "help"),
                ("q", "quit"),
            ]
        optional_hints = (":", "f", "Space", "v", "b", "q", "e", "?", "l", "/", "[]")
        for optional in optional_hints:
            hint_width = sum(display.width(key + label) + bool(key) for key, label in hints)
            if hint_width + 3 * len(hints) - 2 <= self.cols:
                break
            hints = [(key, label) for key, label in hints if key != optional]
        line = [Span(" ")]
        for index, (key, label) in enumerate(hints):
            if index:
                line.append(Span("   "))
            if key:
                line.extend([Span(key, "key", True), Span(" " + label, "muted")])
            else:
                line.append(
                    Span(
                        label, "accent" if menu.marked and not menu.searching else "muted", bool(menu.marked)
                    )
                )
        return fixed(line, self.cols)

    @staticmethod
    def modal_footer(hints):
        row = [Span("  ")]
        for index, (key, label) in enumerate(hints):
            if index:
                row.append(Span("   "))
            row.extend((Span(key, "key", True), Span(f" {label}", "muted")))
        return [RULE, row]

    def help_modal(self, width, height, right_border):
        menu = self.menu
        tabs = [Span("  ")]
        for i, category in enumerate(CATEGORIES):
            active = i == menu.category
            tabs.append(
                Span(
                    f" {category} ",
                    "accent" if active else "muted",
                    active,
                    "panel" if active else "panel_alt",
                )
            )
            tabs.append(Span(" "))
        body = [
            tabs,
            self.input_line(
                menu.help_query,
                "  󰍉 ",
                "",
                width,
                at=(1, 0),
                active=menu.help_filter,
                placeholder="filter commands…",
            ),
            RULE,
        ]
        for i, item in menu.help_list.visible(height - 5):
            selected = i == menu.help_list.index
            command = COMMANDS[item.id]
            if len(menu.help_list.items) > menu.help_list.height:
                scrollbar = menu.help_list.scrollbar(i - menu.help_list.offset)
                right_border[len(body)] = scrollbar._replace(role="accent")
            row = [
                Span("▌ " if selected else "  ", "accent"),
                Span(command.hint.ljust(11), "key", True),
                Span(command.title.ljust(23)),
                Span(command.description, "muted"),
            ]
            background = "panel" if selected else "panel_alt"
            body.append([*fixed(row, width - 1, background=background), Span(" ", background=background)])
        if not menu.help_list.items:
            body.append([Span("  No matching commands", "muted")])
        body.extend(self.modal_footer((("Tab", "category"), ("/", "filter"), ("⏎", "run"), ("Esc", "close"))))
        return body

    def list_modal(self, modal, width, height, right_border):
        body = []
        if modal.filterable:
            body.extend(
                [
                    self.input_line(
                        modal.query,
                        "  󰍉 ",
                        "",
                        width,
                        at=(0, 0),
                        active=True,
                        placeholder="filter actions…",
                    ),
                    RULE,
                ]
            )
        else:
            body.append([])
        warning = modal.warning if isinstance(modal, OrderModal) else ""
        listing_height = height - len(body) - 2 - bool(warning)
        show_keys = any(row.badge for row in modal.entries.values())
        for index, item in modal.view.visible(listing_height):
            if item.kind == "rule":
                body.append(RULE)
                continue
            entry = modal.entries[item.id]
            selected = index == modal.view.index
            bg = "panel" if selected else "panel_alt"
            gutter = Span("▌ " if selected else "  ", "accent")
            icon = Span(
                f"{entry.icon} " if entry.icon else "", entry.role if entry.role != "fg" else "accent"
            )
            label_role = entry.role if entry.role in {"muted", "bad"} else "fg"
            title = Span(clean(entry.title), label_role, selected)
            detail = Span(clean(entry.detail), entry.detail_role)
            if len(modal.view.items) > modal.view.height:
                scrollbar = modal.view.scrollbar(index - modal.view.offset)
                right_border[len(body)] = scrollbar._replace(role="accent")
            lead = [gutter, icon]
            if show_keys:
                lead[1] = icon._replace(text=icon.text or "  ")
                trail = Span(f"  {entry.badge:>6} ", "key", True)
                opening_width = min(30, (width - display.width(trail.text)) // 2)
                opening = fixed([*lead, title], opening_width, background=bg)
                middle_width = width - opening_width - display.width(trail.text)
                spans = [*opening, *fixed([detail], middle_width, background=bg), trail]
            else:
                detail_width = min(display.width(detail.text), width // 2)
                tail = (
                    [detail._replace(text=fit(detail.text, detail_width)), Span(" ")] if detail_width else []
                )
                spans = [*fixed([*lead, title], width - cells(tail) - 2), Span("  "), *tail]
            body.append(fixed(spans, width, background=bg))
        if not modal.entries:
            message = "No matching actions" if modal.query else "No items available"
            body.append([Span(f"  {message}", "muted")])
        if warning:
            body.append([Span("  " + warning, "warn")])
        return [*body, *self.modal_footer(modal.hints)]

    def card_modal(self, modal, width, height, right_border):
        rows = modal.content(width, self)
        modal.total = len(rows)
        modal.height = height - 3
        modal.offset = min(modal.offset, max(0, modal.total - modal.height))
        visible = rows[modal.offset : modal.offset + modal.height]
        if modal.total > modal.height:
            thumb = round((modal.height - 1) * modal.offset / (modal.total - modal.height))
            content_rows = [i for i, row in enumerate(visible) if row is not RULE]
            if content_rows:
                thumb = min(content_rows, key=lambda i: abs(i - thumb))
                right_border.update((i + 1, Span("┃" if i == thumb else "│", "accent")) for i in content_rows)
        return [[], *visible, *self.modal_footer(modal.hints)]

    def form_modal(self, modal, width, height):
        labels = max(display.width(label) for label in modal.labels)
        field_start = 2 + labels + 2
        field_width = width - field_start - 2
        usable = field_width - 1
        body = [[]]
        if modal.note:
            body.extend(text_rows(modal.note, width, "muted")[: height - 6 - bool(modal.error)])
            body.append([])
        room = height - len(body) - 3 - bool(modal.error)
        for _, item in modal.view.visible(room):
            index = int(item.id)
            active = index == modal.index
            pad = " " * (labels - display.width(modal.labels[index]))
            prefix = [
                Span("▌ " if active else "  ", "accent"),
                Span(modal.labels[index] + pad, "accent" if active else "muted", active),
                Span("  "),
            ]
            value = modal.values[index]
            cursor = modal.cursors[index]
            before, after = clean(value[:cursor]), clean(value[cursor:])
            before_width = display.width(before)
            if active and before_width >= usable:
                offset = before_width - usable + 2
                start = [Span("…", "muted"), *slice_line([Span(before)], offset, before_width)]
            else:
                start = [Span(before)]
            if active:
                position = cells(start)
                start.append(Span(fit(after, usable - position)))
                self.cursor = len(body), field_start + position
            else:
                start = [Span(fit(before + after, usable))]
            if not before and not after:
                start = [Span(modal.placeholders[index] or "—", "muted")]
            field = fixed(start, field_width, background="panel" if active else "panel_alt")
            body.append([*prefix, *field])
        if modal.error:
            body.append([Span("  " + clean(modal.error), "bad")])
        return [*body, [], *self.modal_footer((("Tab", "next field"), ("⏎", "continue"), ("Esc", "cancel")))]

    def speed_modal(self, modal, width):
        elapsed = self.now - modal.started if modal.running and modal.started is not None else modal.elapsed
        speed = modal.transferred * 8 / max(elapsed, 0.001) / 1e6
        role = modal.role
        if modal.running and modal.transferred:
            role = "ok" if speed >= 5 else "warn" if speed >= 1 else "bad"
        fraction = min(1.0, modal.transferred / settings.SPEED_BYTES)
        meter_width = width - 10
        filled = round(meter_width * fraction)
        meter = [
            Span("  "),
            Span("━" * filled, "accent" if modal.running else role),
            Span("━" * (meter_width - filled), "line"),
            Span(f" {fraction:>4.0%}", "muted"),
        ]
        verdict = (
            [[Span(f"  {self.spinner()} downloading…", "accent")]]
            if modal.running
            else [[Span("  " + line, role, True)] for line in wrap_text(modal.verdict, width - 4)][:2]
        )
        return [
            [],
            *metadata_rows([("Node", modal.node)], width)[:2],
            meter,
            [
                Span(f"  {modal.transferred / 1e6:.1f} / {settings.SPEED_BYTES / 1e6:.1f} MB", "muted"),
                Span(f"   {elapsed:.1f} s", "muted"),
                Span(f"   {speed:.1f} Mbit/s", role, True),
            ],
            *verdict,
            *self.modal_footer((("r", "re-run"), ("Esc", "cancel" if modal.running else "close"))),
        ]

    def confirm_modal(self, modal, width, height):
        focused = self.menu.confirm_yes

        def button(label, active, role):
            if active:
                return Span(f"[ {label} ]", role, True, "panel")
            return Span(f"  {label}  ", "muted", background="panel_alt")

        buttons = [
            Span("  "),
            button("Cancel", not focused, "fg"),
            Span("  "),
            button(modal.yes, focused, "bad" if modal.danger else "accent"),
        ]
        return [
            [],
            *text_rows(modal.detail, width)[: height - 5],
            [],
            buttons,
            *self.modal_footer((("y", "confirm"), ("Esc", "cancel"))),
        ]

    def overlay(self, frame):
        modal = self.menu.modal
        self.cursor = None
        max_height = self.rows - 4
        max_width = 76
        if modal == "help":
            max_width = 108
        elif isinstance(modal, ListModal):
            max_width = 98 if modal.filterable else 84 if modal.stats else 76
        width = min(max_width, self.cols - 8)
        stats = []
        right_border = {}
        if modal == "help":
            title = "Help · Keybindings"
            body = self.help_modal(width, max_height, right_border)
            count = len(self.menu.help_list.items)
            stats = [Span(f" {count} {'command' if count == 1 else 'commands'} ", "muted")]
        else:
            title = clean(modal.title)
            if isinstance(modal, ListModal):
                body = self.list_modal(modal, width, max_height, right_border)
                stats = modal.stats
            elif isinstance(modal, CardModal):
                body = self.card_modal(modal, width, max_height, right_border)
            elif isinstance(modal, FormModal):
                body = self.form_modal(modal, width, max_height)
            elif isinstance(modal, SpeedModal):
                body = self.speed_modal(modal, width)
            elif isinstance(modal, Confirm):
                body = self.confirm_modal(modal, width, max_height)
            else:
                body = [[], [Span(f"  {self.spinner()} ", "accent"), Span(f"{title}…")], []]
                title = "Working"
        x, y = (self.cols - width - 2) // 2, (self.rows - len(body) - 2) // 2
        if self.cursor is not None:
            row, col = self.cursor
            self.cursor = y + 1 + row, x + 1 + col
        border = self.pane_rule(title, width, True, stats=stats, lead="─ ")
        top = [Span("┌", "accent"), *border, Span("┐", "accent")]
        bottom = [Span("└" + "─" * width + "┘", "accent")]
        rule = [Span("├", "accent"), Span("─" * width, "line"), Span("┤", "accent")]
        body = [
            rule
            if row is RULE
            else [Span("│", "accent"), *fixed(row, width), right_border.get(i, Span("│", "accent"))]
            for i, row in enumerate(body)
        ]
        # Keep the dashboard visible but let the active dialog own the contrast.
        for i in range(len(frame) - 1):
            frame[i] = [span._replace(role="line", bold=False, background="") for span in frame[i]]
        if not (self.menu.toast and self.now < self.menu.toast[2]):
            frame[-1] = fixed([], self.cols)
        for index, row in enumerate([top, *body, bottom], y):
            frame[index] = [
                *slice_line(frame[index], 0, x - 1),
                Span(" "),
                *(span if span.background else span._replace(background="panel_alt") for span in row),
                Span(" "),
                *slice_line(frame[index], x + width + 3, self.cols),
            ]

    def render(self):
        if self.cols < 56 or self.rows < 12:
            line = fixed([Span(" Resize the terminal or press q to quit", "warn")], self.cols)
            return [line, *([fixed([], self.cols)] * (self.rows - 1))], None
        left = self.left_pane()
        panel = self.menu.modal if isinstance(self.menu.modal, PoolPanel) else None
        if not panel and (self.menu.searching or self.menu.query):
            divider = left[1][-1]
            left[1] = [*left[1][:-1], divider._replace(text="┼" if divider.text == "┤" else "├")]
        right = self.pool_panel(panel) if panel else self.right_pane()
        body = [a + b for a, b in zip(left, right, strict=True)]
        text, role = self.context()
        prefix = [Span("─" * self.left_w + "┴─", "line")] if role == "muted" else [Span("──", "line")]
        if text:
            prefix.append(Span(" " + fit(clean(text), self.cols - cells(prefix) - 4) + " ", role))
        bottom = fixed(prefix, self.cols, fill="─", role="line")
        frame = [self.status(), self.header(), *body, bottom, self.footer()]
        if self.menu.modal and not panel:
            self.overlay(frame)
            if self.menu.toast and self.now < self.menu.toast[2]:
                frame[-1] = fixed([Span(" " + clean(text), role)], self.cols)
        return frame, self.cursor
