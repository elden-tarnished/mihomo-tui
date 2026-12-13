"""Tests for mihomo-tui.

    python3 -m unittest discover -s tests -v

Unit tests need nothing. The integration tests start a throwaway mihomo (its
own port and secret, no TUN, no DNS, nodes pointing at closed ports, a local
HTTP server as the subscription panel) and drive the script against it in
test-instance mode with fake desktop commands. They never touch the system mihomo.
"""

# ruff: noqa: E402
import base64
import contextlib
import http.server
import io
import json
import os
import queue
import re
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "src"
CLI = [sys.executable, "-m", "mihomo_tui"]


sys.path.insert(0, str(SCRIPTS))
from mihomo_tui import (
    admin,
    app,
    client,
    clipboard,
    common,
    configs,
    display,
    gemini,
    helper,
    locking,
    network,
    pools,
    routing,
    settings,
    storage,
    subscriptions,
    telegram,
)
from mihomo_tui import links as link_ops
from mihomo_tui.keys import (
    CATEGORIES,
    COMMAND_REGISTRY,
    COMMANDS,
    KEY_ACTIONS,
    Keys,
)
from mihomo_tui.menu import Menu
from mihomo_tui.renderer import Renderer
from mihomo_tui.terminal import (
    Span,
    cells,
    friendly_provider,
    slice_line,
)
from mihomo_tui.widgets import (
    RULE,
    Confirm,
    FormModal,
    Item,
    SpeedModal,
)
from mihomo_tui.worker import (
    Snapshot,
    Worker,
)


def setUpModule():
    patch = mock.patch.object(common, "notify")
    patch.start()
    unittest.addModuleCleanup(patch.stop)


def entry(delay, t="2026-10-07T00:55:27.829495318+03:30"):
    return {"time": t, "delay": delay}


def state(nodes, now="MAIN"):
    """A State with groups MAIN/HAND/AUTO + PROXY and the given provider nodes."""
    proxies = {
        "PROXY": {"type": "Selector", "now": now, "all": ["MAIN", "HAND", "AUTO", *nodes]},
        "MAIN": {"type": "Fallback", "now": "HAND", "history": [entry(200)]},
        "HAND": {"type": "URLTest", "all": [], "now": "6-🇩🇪️", "history": [entry(120)]},
        "AUTO": {"type": "URLTest", "all": list(nodes), "now": "🍯🇹🇷 Turkay¹", "history": [entry(80)]},
    }
    provs = {
        "MAIN": {"vehicleType": "Compatible", "proxies": []},
        "demo": {
            "vehicleType": "HTTP",
            "proxies": [
                {"name": n, "type": "Vless", "history": h, "provider-name": "demo"} for n, h in nodes.items()
            ],
            "subscriptionInfo": {"Upload": 0, "Download": 2 * 2**30, "Total": 50 * 2**30, "Expire": 0},
        },
    }
    return client.State({"proxies": proxies}, {"providers": provs})


class TestMihomoTui(unittest.TestCase):
    node = "🇸🇬 39637 - @ExampleChannel · tg-3f40462915a3e602-1a15b3b9e18a"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(settings, "STARS", Path(tmp.name) / "pick-stars.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.enterContext(mock.patch.object(settings, "TELEGRAM_SOURCES", Path(tmp.name) / "sources.json"))
        self.menu = Menu(self.node, window=False)
        self.menu.worker.background = mock.Mock()
        self.menu.update(self.make_snapshot(), False)

    def make_snapshot(self, *, archive=False):
        st = state({"🇩🇪 Berlin": [entry(80)]})
        groups = st.proxies
        groups["MAIN"]["all"] = ["HAND", "AUTO"]
        for name in ("Travel", "Archive", *(f"Pool {n:02}" for n in range(24))):
            route, auto, provider = (
                routing.pool_route(name),
                routing.pool_auto_route(name),
                routing.pool_key(name),
            )
            nodes = [self.node] if name == "Travel" else []
            groups[route] = {
                "type": "Selector",
                "now": auto,
                "all": [auto, *nodes, *(["🇩🇪 Berlin"] if nodes else [])],
            }
            groups[auto] = {"type": "URLTest", "all": nodes}
            if name != "Archive" and not (name == "Travel" and archive):
                groups["PROXY"]["all"].extend([route, *nodes])
            st.providers[provider] = {
                "vehicleType": "File",
                "proxies": [
                    {
                        "name": node,
                        "type": "Vless",
                        "provider-name": provider,
                        "history": [entry(71)] * 10,
                        "alive": True,
                    }
                    for node in nodes
                ],
            }
        for name in (settings.LINKS_PROVIDER, settings.NODES_PROVIDER):
            st.providers[name] = {"vehicleType": "File", "proxies": []}
        return Snapshot(client.State({"proxies": groups}, {"providers": st.providers}), True, {}, "fixture")

    def press(self, *keys):
        for key in keys:
            self.menu.key(key)

    @staticmethod
    def line(row):
        return "".join(span.text for span in row)

    def assert_frame(self, frame, cols, rows):
        self.assertEqual(len(frame), rows)
        for row in frame:
            text = self.line(row)
            self.assertEqual(display.width(text), cols, text)
            self.assertNotRegex(text, r"[╭╮╰╯]|[┃│]│")

    def test_straight_aligned_frames(self):
        screens = (
            ("main", ()),
            ("Help", ("?",)),
            ("Action palette", (":",)),
            ("Details", ("i",)),
            ("VPN info", ("I",)),
            ("Speed test", ("T",)),
            ("Fallback order", ("f",)),
            ("Pool · Travel", ("p",)),
            ("Add subscription", ("s",)),
            ("Remove subscription", ("S",)),
            ("Traffic mode", ("m",)),
            ("Change proxy port", ("m", "j", "enter")),
            ("Stop the VPN?", ("X",)),
        )
        for label, keys in screens:
            self.press(*keys)
            try:
                for cols, rows in ((88, 20), (100, 20), (108, 22), (140, 32)):
                    with self.subTest(screen=label, cols=cols, rows=rows):
                        frame, _ = Renderer(self.menu, cols, rows).render()
                        self.assert_frame(frame, cols, rows)
                        if keys == ("p",):
                            text = "\n".join(map(self.line, frame))
                            self.assertIn("Pool · Travel", text)
                            self.assertIn("Pools", text)
                            self.assertNotIn("┌", text)
                        elif keys:
                            self.assert_modal_border(
                                frame,
                                label,
                                thumb=rows == 20
                                and label
                                in {
                                    "Help",
                                    "Action palette",
                                    "Details",
                                    "VPN info",
                                    "Fallback order",
                                },
                            )
            finally:
                if keys:
                    while self.menu.modals:
                        self.menu.pop()

    def assert_modal_border(self, frame, label, *, thumb):
        lines = [self.line(row) for row in frame]
        top_index, top = next(
            (index, line) for index, line in enumerate(lines) if "┌" in line and label in line
        )
        left = display.width(top[: top.index("┌")])
        right = display.width(top[: top.index("┐")])
        saw_thumb = False
        for row in frame[top_index + 1 :]:
            opening = slice_line(row, left, left + 1)
            closing = slice_line(row, right, right + 1)
            self.assertEqual(len(closing), 1)
            self.assertEqual(closing[0].role, "accent")
            if self.line(opening) == "└":
                self.assertEqual(self.line(closing), "┘")
                break
            if self.line(opening) == "├":
                self.assertEqual(self.line(closing), "┤")
                continue
            self.assertEqual(self.line(opening), "│")
            self.assertIn(self.line(closing), {"│", "┃"})
            self.assertEqual(self.line(slice_line(row, right - 1, right)), " ")
            saw_thumb |= self.line(closing) == "┃"
        else:
            self.fail(f"{label} is missing its bottom border")
        if thumb:
            self.assertTrue(saw_thumb, label)

    def test_config_columns_and_inspector_padding(self):
        for cols, rows in ((88, 20), (100, 20), (108, 22), (140, 32)):
            with self.subTest(cols=cols, rows=rows):
                renderer = Renderer(self.menu, cols, rows)
                frame, _ = renderer.render()
                header = next(self.line(row) for row in frame if "PING" in self.line(row))
                node = next(
                    self.line(row)
                    for row in frame
                    if "39637" in self.line(row) and "71 ms" in self.line(row) and "SG" in self.line(row)
                )

                def cell_offset(line, token):
                    return display.width(line[: line.index(token)])

                self.assertEqual(cell_offset(header, "PING") + len("PING"), cell_offset(node, "71 ms") + 5)
                spark_start = re.search(r"[▁-█]", node).start()
                self.assertEqual(cell_offset(header, "HISTORY"), display.width(node[:spark_start]))
                self.assertEqual(cell_offset(header, "CC"), cell_offset(node, "SG"))
                self.assertEqual(cell_offset(header, "CONFIG"), cell_offset(node, "39637"))
                for row in frame[-7:-2]:
                    self.assertEqual(
                        self.line(slice_line(row, renderer.left_w - 1, renderer.left_w + 1)),
                        " │",
                    )

    def test_friendly_providers_and_details_labels(self):
        st = self.menu.state
        for provider, label in (
            (routing.pool_key("Travel"), "Travel (pool)"),
            (routing.pool_key("Archive"), "Archive (disabled pool)"),
            (settings.LINKS_PROVIDER, "Local (links)"),
            (settings.NODES_PROVIDER, "Local (manual)"),
            ("demo", "demo"),
        ):
            with self.subTest(provider=provider):
                self.assertEqual(friendly_provider(st, provider), label)
        self.press("i")
        frame, _ = Renderer(self.menu, 88, 20).render()
        self.assert_frame(frame, 88, 20)
        self.assert_modal_border(frame, "Details", thumb=True)
        text = "\n".join(map(self.line, frame))
        self.assertIn("SG 39637 - @ExampleChannel · 1a15", text)
        self.assertIn("Travel (pool)", text)
        self.assertNotRegex(text, r"🇸🇬|tg-3f404|pool-links-")
        self.press("esc", "I")
        card = self.menu.modal
        content = [self.line(row) for row in card.content(76, Renderer(self.menu, 88, 20)) if row is not RULE]
        text = "\n".join(content)
        self.assertIn("Travel (pool) · 1/1 alive", text)
        self.assertIn("Archive (disabled pool) · 0/0 alive", text)
        self.assertIn("demo · 0/1 alive", text)
        self.assertNotIn("pool-links-", text)

    def test_help_switches_categories_filters_and_runs_a_command(self):
        self.press("?", "tab")
        self.assertEqual(CATEGORIES[self.menu.category], "Navigation")
        self.assertTrue(self.menu.help_list.items)
        categories = {COMMANDS[item.id].category for item in self.menu.help_list.items}
        self.assertEqual(categories, {"Navigation"})
        self.press("/", *"search configs")
        self.assertEqual(self.menu.help_query, "search configs")
        self.assertEqual([item.id for item in self.menu.help_list.items], ["search"])
        self.press("enter")
        self.assertIsNone(self.menu.modal)
        self.assertTrue(self.menu.searching)
        self.assertEqual(self.menu.focus, "right")

    def test_pools_only_and_direct_navigation(self):
        menu = self.menu
        self.assertEqual(menu.scope, routing.pool_route("Travel"))
        self.assertTrue(all(i.kind in {"pool", "disabled"} for i in menu.left.items))
        self.assertNotIn("MAIN", [i.id for i in menu.left.items])
        self.press("v")
        self.assertTrue(menu.marked)
        self.press("[")
        self.assertEqual(menu.scope, routing.pool_route("Pool 23"))
        self.assertFalse(menu.marked)
        self.assertEqual(menu.focus, "right")
        self.press("]")
        self.assertEqual(menu.scope, routing.pool_route("Travel"))
        for route in ["HAND", "AUTO", routing.pool_route("Travel")]:
            menu.focus_pool(route)
            self.press("p")
            self.assertEqual(menu.modal.title, f"Pool · {display.pool_label(route)}")
            self.assertIn("u", menu.modal.shortcuts)
            self.press("n")
            self.assertEqual(menu.modal.title, "New pool")
            self.press("esc")
            self.assertIsNone(menu.modal)

    def test_find_across_pools_returns_or_jumps_without_switching(self):
        menu = self.menu
        menu.focus_pool("AUTO")
        self.press("/", *"Travel")
        self.assertEqual(menu.matches, 2)
        self.assertEqual(menu.right.item.id, self.node)
        self.assertEqual(menu.right.item.label, "Travel")
        self.press("esc")
        self.assertEqual((menu.scope, menu.focus), ("AUTO", "left"))
        self.press("/", *"39637", "tab")
        self.assertEqual(menu.scope, routing.pool_route("Travel"))
        self.assertEqual(menu.right.item.id, self.node)
        self.assertTrue(menu.worker.jobs.empty())
        self.press("j", "[", "]")
        self.assertEqual(menu.right.item.id, "🇩🇪 Berlin")
        self.press("/", *"Berlin")
        self.assertEqual(menu.matches, 1)
        self.assertEqual(menu.right.item.label, "Travel")

    def test_refresh_does_not_consume_a_foreground_form_or_change_focus(self):
        menu = self.menu
        menu.sources = {"Travel": telegram.TelegramSource("@fixture")}
        route = menu.scope
        self.press("u", "u")
        _, (task, action, _) = menu.worker.jobs.get_nowait()
        self.assertTrue(menu.worker.jobs.empty())
        self.assertIsNone(menu.modal)
        self.press("[", "n")
        form = menu.modal
        with (
            mock.patch.object(telegram, "telegram_sources", return_value=menu.sources),
            mock.patch.object(client, "api", return_value=(200, {})) as health,
            mock.patch.object(client.State, "load", return_value=menu.state),
            mock.patch.object(pools, "configured_pool_providers", return_value={"demo"}),
            mock.patch.object(telegram, "refresh_telegram_sources", return_value=0) as fetch,
            mock.patch.object(
                client, "refresh_subscription", side_effect=[(False, "failed"), (True, "updated")]
            ) as sub,
        ):
            action()
            menu.worker.events.put(("done", task, (None, "", "")))
            menu.events()
            self.assertIs(menu.modal, form)
            self.assertNotEqual(menu.scope, route)
            self.assertFalse(menu.refreshing)
            self.press("esc", "]", "p")
            self.assertEqual(menu.failed_sources()[0].key, "demo")
            self.assertEqual(
                {s.kind for s in menu.modal.sources.values()}, {"local", "subscription", "telegram"}
            )
            health.assert_called_once()
            self.press("u")
            _, (retry, run, _) = menu.worker.jobs.get_nowait()
            run()
            menu.worker.events.put(("done", retry, (None, "", "")))
            menu.events()
            self.assertEqual(menu.failed_sources(), ())
            fetch.assert_called_once_with("Travel", only="Travel", report_to=mock.ANY)
            self.assertEqual(sub.call_args_list, [mock.call("demo"), mock.call("demo")])
            self.assertEqual(menu.modal.title, "Pool · Travel")

    def test_import_mixed_clipboard_asks_before_writing_and_keeps_urls_out_of_view(self):
        raw = "vless://sample@127.0.0.1:1234#First\nvless://sample@127.0.0.1:1234#Copy\nhttps://fixture.test/private-token"
        self.press("A")
        _, (job, read, _) = self.menu.worker.jobs.get_nowait()
        with mock.patch.object(link_ops, "clipboard_text", return_value=raw):
            result = read()
        self.menu.worker.events.put(("done", job, (result, "", "")))
        self.menu.events()
        self.assertEqual(len(self.menu.modal.rows), 2)
        self.assertEqual(self.menu.modal.rows[0].detail, "1 repeated")
        self.press("j", "enter")
        self.assertIn("Travel", self.menu.modal.detail)
        self.assertNotIn("private-token", self.menu.modal.detail)
        self.press("esc")
        self.assertTrue(self.menu.worker.jobs.empty())

    def test_sort_and_filter_preserve_the_config(self):
        menu = self.menu
        self.press("b", "*")
        self.assertEqual(menu.matches, 1)
        for sort in ("reliability", "country", "name", "ping"):
            self.press("o")
            self.assertEqual(menu.sort_mode, sort)
            self.assertEqual(menu.right.item.id, self.node)
        self.press("esc")
        self.assertFalse(menu.star_filter)
        self.assertEqual(menu.matches, 2)
        self.assertFalse(menu.finished)

    def test_narrow_source_and_search_rows_keep_frame_bounds(self):
        for keys in [("p",), ("tab",), ("esc", "/", *"Berlin"), ("esc", "*")]:
            self.press(*keys)
            for cols, rows in ((56, 12), (78, 16), (80, 20), (98, 21), (142, 32)):
                frame, cursor = Renderer(self.menu, cols, rows).render()
                self.assert_frame(frame, cols, rows)
                if cursor:
                    self.assertLess(cursor[1], cols)

    def test_add_uses_selected_pool(self):
        with mock.patch.object(subscriptions, "add_sub") as add:
            self.press("s")
            form = self.menu.modal
            form.submit("https://example.test/abc", "provider")
            _, (_, action, _) = self.menu.worker.jobs.get_nowait()
            action()
            add.assert_called_once_with("https://example.test/abc", "provider", pool="Travel")

    def test_exact_keymap_has_no_aliases_or_collisions_beyond_navigation(self):
        expected = {
            "use": ("enter",),
            "down": ("j", "down"),
            "up": ("k", "up"),
            "first": ("g",),
            "last": ("G",),
            "page-down": ("ctrl+d", "pagedown"),
            "page-up": ("ctrl+u", "pageup"),
            "left": ("h",),
            "right": ("l",),
            "pane": ("tab", "backtab"),
            "search": ("/",),
            "actions": (":",),
            "help": ("?",),
            "escape": ("esc",),
            "quit": ("q", "ctrl+c"),
            "mark": ("v",),
            "visual": ("V",),
            "star": ("b",),
            "copy": ("y",),
            "delete": ("d",),
            "keep-local": ("D",),
            "all": ("r",),
            "one": ("t",),
            "speed": ("T",),
            "check-gemini": ("c",),
            "gemini-filter": ("C",),
            "mark-gemini": (),
            "details": ("i",),
            "info": ("I",),
            "undo": ("z",),
            "sort": ("o",),
            "star-filter": ("*",),
            "manage-pool": ("p",),
            "visibility": ("space",),
            "default-order": ("f",),
            "update": ("U",),
            "refresh-pool": ("u",),
            "prev-pool": ("[",),
            "next-pool": ("]",),
            "edit-source": ("e",),
            "new-pool": ("n",),
            "failover": ("F",),
            "add-link": ("a",),
            "import": ("A",),
            "add-sub": ("s",),
            "remove-sub": ("S",),
            "traffic-mode": ("m",),
            "ipv6": ("6",),
            "stop": ("X",),
        }
        registry_keys = [key for command in COMMAND_REGISTRY for key in command.keys]
        self.assertEqual(len(registry_keys), len(set(registry_keys)))
        self.assertEqual(len(COMMAND_REGISTRY), len(expected))
        self.assertEqual({command.action: command.keys for command in COMMAND_REGISTRY}, expected)
        self.assertEqual(KEY_ACTIONS, {key: action for action, keys in expected.items() for key in keys})
        for key in [*registry_keys, *KEY_ACTIONS, *(cmd.hint for cmd in COMMAND_REGISTRY)]:
            self.assertNotIn("alt+", key.casefold())

    def test_alt_input_is_consumed_without_running_a_command(self):
        with (
            mock.patch.object(select, "select", return_value=([0], [], [])),
            mock.patch.object(os, "read", return_value=b"\x1bd\x1bp\x10"),
        ):
            keys = Keys(0).read()
        self.press(*keys)
        self.assertIsNone(self.menu.modal)
        self.assertFalse(self.menu.finished)
        self.assertTrue(self.menu.worker.jobs.empty())

    def test_command_palette_lists_each_command_and_runs_selection(self):
        self.press(":")
        palette = self.menu.modal
        self.assertEqual(
            [(row.id, row.badge) for row in palette.rows],
            [(command.action, command.hint) for command in COMMAND_REGISTRY],
        )
        with mock.patch.object(self.menu, "add_form") as add:
            self.press("/", *"add link", "enter")
            add.assert_called_once_with(subscription=False)
        self.assertIsNone(self.menu.modal)

    def test_vpn_info_speed_shortcut_and_ipv6_key(self):
        self.press("I")
        info = self.menu.modal
        self.assertIn(("T", "speed test"), info.hints)
        self.assertIn(("m", "mode"), info.hints)
        self.press("m")
        self.assertEqual(self.menu.modal.title, "Traffic mode")
        self.press("esc")
        self.press("p")
        self.assertIs(self.menu.modal, info)
        self.press("T")
        self.assertIsInstance(self.menu.modal, SpeedModal)
        self.press("esc", "esc", "6")
        self.assertEqual(self.menu.modal.title, "Checking IPv6")
        _, (_, action, _) = self.menu.worker.jobs.get_nowait()
        self.assertIs(action, network.ipv6_now)

    def test_traffic_mode_proxy_indicator_and_actions(self):
        snapshot = self.make_snapshot()
        self.menu.update(snapshot._replace(config={"tun": {"enable": True}, "mixed-port": 7890}), False)
        renderer = Renderer(self.menu, 108, 22)
        tun_rows = len(renderer.inspector())
        self.press("m")
        self.assertEqual(self.menu.modal.rows[0].title, "Switch to Proxy port")
        self.press("j", "enter")
        form = self.menu.modal
        self.assertEqual(form.title, "Proxy on custom port")
        self.assertEqual(form.values, ["7890"])
        self.assertEqual(form.placeholders, ["1024–65535"])
        self.press("ctrl+u", *"65536", "enter")
        self.assertIn("1024 to 65535", form.error)
        self.assertTrue(self.menu.worker.jobs.empty())
        self.press("ctrl+u", *"8080", "enter")
        _, (_, change, refresh) = self.menu.worker.jobs.get_nowait()
        self.assertTrue(refresh)
        with mock.patch.object(network, "set_traffic_mode") as set_mode:
            change()
        set_mode.assert_called_once_with(False, 8080)

        self.menu.modals.clear()
        self.menu.update(snapshot._replace(config={"tun": {"enable": False}, "mixed-port": 8080}), False)
        self.assertIn(Span("  PROXY :8080", "warn", True), renderer.status())
        self.assertEqual(len(renderer.inspector()), tun_rows)
        self.assertTrue(any("Traffic Proxy :8080" in self.line(row) for row in renderer.inspector()))
        self.press("I")
        self.assertIn("Proxy · 127.0.0.1:8080", str(self.menu.modal.content(76, renderer)))
        self.press("m")
        self.assertEqual(self.menu.modal.rows[0].title, "Switch to TUN")
        self.assertEqual(self.menu.modal.rows[1].title, "Change proxy port…")
        self.press("G", "enter")
        _, (busy, copy, refresh) = self.menu.worker.jobs.get_nowait()
        self.assertFalse(refresh)
        self.assertEqual(busy.feedback, "Copied shell export")
        with mock.patch.object(clipboard, "copy") as copy_clip:
            copy()
        self.assertEqual(
            copy_clip.call_args.args[0],
            "export http_proxy=http://127.0.0.1:8080 https_proxy=http://127.0.0.1:8080 "
            "all_proxy=socks5h://127.0.0.1:8080",
        )

    def test_delete_highlighted_local_config_requires_confirmation(self):
        with mock.patch.object(configs, "delete_node") as delete:
            self.assertEqual(self.menu.right.item.id, self.node)
            self.press("d")
            self.assertEqual(self.menu.modal.title, "Delete config?")
            self.assertTrue(self.menu.modal.danger)
            self.press("enter")
            self.assertTrue(self.menu.worker.jobs.empty())
            self.press("d", "y")
            _, (_, action, _) = self.menu.worker.jobs.get_nowait()
            action()
            delete.assert_called_once_with(self.menu.state, self.node)

    def test_delete_prefers_marked_local_configs_over_highlighted_subscription(self):
        self.press("v")
        self.menu.right.replace(self.menu.right.items, "🇩🇪 Berlin")
        self.press("v")
        self.assertEqual(self.menu.right.item.id, "🇩🇪 Berlin")
        self.assertEqual(self.menu.marked, {self.node, "🇩🇪 Berlin"})
        with (
            mock.patch.object(configs, "delete_configs") as delete,
            mock.patch.object(subscriptions, "remove_sub") as remove,
        ):
            self.press("d")
            self.assertEqual(self.menu.modal.title, "Updating configs")
            _, (_, action, _) = self.menu.worker.jobs.get_nowait()
            action()
            delete.assert_called_once_with(
                [self.node], routing.pool_route("Travel"), keep=False, confirm_delete=self.menu.worker.confirm
            )
            remove.assert_not_called()

    def test_delete_highlighted_subscription_requires_confirmation(self):
        self.menu.right.replace(self.menu.right.items, "🇩🇪 Berlin")
        self.assertEqual(self.menu.right.item.id, "🇩🇪 Berlin")
        with mock.patch.object(subscriptions, "remove_sub") as remove:
            self.press("d")
            self.assertEqual(self.menu.modal.title, "Remove subscription 'demo' and its 1 node?")
            self.assertTrue(self.menu.modal.danger)
            self.press("esc")
            self.assertTrue(self.menu.worker.jobs.empty())
            self.press("d", "y")
            _, (_, action, _) = self.menu.worker.jobs.get_nowait()
            action()
            remove.assert_called_once_with("demo")

    def test_delete_explains_left_pane_auto_and_folded_rows(self):
        self.press("h", "d")
        self.assertEqual(
            self.menu.toast[0], "Switch to Configs to delete a config, or press p to manage pools"
        )
        self.press("l")
        for item, message in (
            (Item("auto", settings.AUTO_ROW), "Groups cannot be deleted"),
            (Item("fold", "+demo"), "Expand the folded group first"),
        ):
            with self.subTest(kind=item.kind):
                self.menu.right.replace([item])
                self.press("d")
                self.assertEqual(self.menu.toast[0], message)
        self.assertIsNone(self.menu.modal)
        self.assertTrue(self.menu.worker.jobs.empty())

    def test_visibility_confirms_both_directions(self):
        route = routing.pool_route("Travel")
        self.press("h")
        self.menu.left.replace(self.menu.left.items, route)
        with mock.patch.object(pools, "set_pool_visibility") as set_visibility:
            self.press("space")
            self.assertEqual(self.menu.modal.title, "Disable pool?")
            self.press("enter")
            self.assertIsNone(self.menu.modal)
            self.assertTrue(self.menu.worker.jobs.empty())
            self.press("space", "y")
            _, (_, action, _) = self.menu.worker.jobs.get_nowait()
            action()
            set_visibility.assert_called_once_with("Travel", restore=False)
            self.menu.pop()
            self.menu.update(self.make_snapshot(archive=True), False)
            frame, _ = Renderer(self.menu, 100, 20).render()
            self.assertTrue(any("○ Travel" in line and "disabled" in line for line in map(self.line, frame)))
            self.press("space")
            self.assertEqual(self.menu.modal.title, "Enable pool?")
            self.press("tab", "enter")
            _, (_, action, _) = self.menu.worker.jobs.get_nowait()
            action()
            self.assertEqual(
                set_visibility.call_args_list,
                [mock.call("Travel", restore=False), mock.call("Travel", restore=True)],
            )

    def test_fallback_order_edits_and_keeps_one_active_route(self):
        self.press("f")
        order = self.menu.modal
        self.assertEqual(order.routes[:2], ["HAND", "AUTO"])
        self.press("J")
        self.assertEqual(order.routes[:2], ["AUTO", "HAND"])
        self.press("K")
        self.assertEqual(order.routes[:2], ["HAND", "AUTO"])
        self.press("space", "j", "space")
        self.assertEqual(order.included, {"AUTO"})
        self.assertIn("at least one pool", order.warning)
        self.press("j", "space", "K", "enter")
        added_route = order.routes[1]
        self.assertIsInstance(self.menu.modal, Confirm)
        self.assertIn("Save fallback order?", self.menu.modal.title)
        with mock.patch.object(pools, "set_default_order") as save:
            self.press("y")
            _, (_, action, _) = self.menu.worker.jobs.get_nowait()
            action()
            save.assert_called_once_with([added_route, "AUTO"])

    def test_form_editing_cursor_submit_and_cancel(self):
        submit = mock.Mock()
        form = FormModal("Fixture", [("URL", "", "https://…"), ("Name", "", "optional")], submit)
        self.menu.push(form)
        self.press(*"acd", "left", "left", "b", "right", "backspace")
        self.assertEqual((form.values[0], form.cursors[0]), ("abd", 2))
        self.press("ctrl+u")
        self.assertEqual((form.values[0], form.cursors[0]), ("", 0))
        self.press(*" https://example.test ", "tab", *" test ")
        self.assertEqual(form.index, 1)
        self.press("backtab")
        self.assertEqual(form.index, 0)
        self.press("enter")
        submit.assert_not_called()
        self.press("enter")
        submit.assert_called_once_with("https://example.test", "test")
        self.press("esc")
        self.assertIsNone(self.menu.modal)
        self.assertEqual(submit.call_count, 1)

    def test_form_scrolls_to_the_cursor_inside_a_wide_value(self):
        form = FormModal("Fixture", [("Name", "東" * 70, "name")], mock.Mock())
        self.menu.push(form)
        frame, (y, end) = Renderer(self.menu, 88, 20).render()
        self.assert_frame(frame, 88, 20)
        self.assertRegex(self.line(frame[y]), r"Name +… ?東+ +│")
        self.press("home")
        frame, (y, start) = Renderer(self.menu, 88, 20).render()
        self.assert_frame(frame, 88, 20)
        self.assertGreater(end, start)
        self.assertEqual(self.line(slice_line(frame[y], start, start + 2)), "東")
        self.assertRegex(self.line(frame[y]), r"Name +東+… +│")

    def test_forms_show_placeholders_focus_and_padding(self):
        for keys, placeholder in (
            (("a",), "vless:// / ss:// …"),
            (("s",), "https://…"),
            (("p", "n"), "pool name"),
            (("A",), "group name (optional)"),
            ((), "@username, channel URL, or ID"),
        ):
            with self.subTest(placeholder=placeholder):
                if keys == ("A",):
                    self.menu.focus_pool("HAND")
                self.press(*keys)
                if keys == ("A",):
                    self.menu.worker.events.put(
                        ("done", self.menu.modal, (("fixture", [(1, 0), (0, 0)]), "", ""))
                    )
                    self.menu.events()
                elif not keys:
                    self.menu.telegram_form("Travel", None, done=mock.Mock())
                form = self.menu.modal
                frame, (y, x) = Renderer(self.menu, 88, 20).render()
                first_cell = slice_line(frame[y], x, x + 1)
                self.assertEqual(first_cell, [Span(placeholder[0], "muted", background="panel")])
                self.assertIn(Span("▌ ", "accent", background="panel_alt"), frame[y])
                label = next(span for span in frame[y] if span.text.strip() == form.labels[0])
                self.assertTrue(label.bold)
                self.assertEqual(label.role, "accent")
                text = self.line(frame[y])
                self.assertIn(placeholder, text)
                self.assertIn("  │", text[text.index(placeholder) :])
                last_field = y + len(form.labels) - 1
                self.assertRegex(self.line(frame[last_field + 1]), r"│ +│")
                self.assertIn("├", self.line(frame[last_field + 2]))
                if len(form.labels) > 1:
                    inactive = next(span for span in frame[y + 1] if span.text.strip() == form.labels[1])
                    self.assertEqual(
                        (inactive.role, inactive.bold, inactive.background), ("muted", False, "panel_alt")
                    )
                    self.press("tab")
                    if not keys:
                        self.press("ctrl+u")
                    frame, (next_y, next_x) = Renderer(self.menu, 88, 20).render()
                    self.assertEqual((next_y, next_x), (y + 1, x))
                    next_placeholder = "6h, 08:00,20:00 or off" if not keys else "optional"
                    self.assertIn(next_placeholder, self.line(frame[next_y]))
                self.menu.modals.clear()

    def test_confirm_buttons_show_focus_and_danger(self):
        for label, danger in (("Turn off", False), ("Stop", True)):
            with self.subTest(label=label):
                self.menu.asking("Confirm?", "Example", label, mock.Mock(), danger=danger)
                frame, _ = Renderer(self.menu, 88, 20).render()
                self.assertIn(Span("[ Cancel ]", "fg", True, "panel"), [s for row in frame for s in row])
                self.assertIn(
                    Span(f"  {label}  ", "muted", background="panel_alt"),
                    [s for row in frame for s in row],
                )
                self.press("right")
                frame, _ = Renderer(self.menu, 88, 20).render()
                self.assertIn(
                    Span(f"[ {label} ]", "bad" if danger else "accent", True, "panel"),
                    [s for row in frame for s in row],
                )
                self.assertIn(
                    Span("  Cancel  ", "muted", background="panel_alt"),
                    [s for row in frame for s in row],
                )
                self.press("esc")


class Names(unittest.TestCase):
    def test_flag_becomes_country_code(self):
        self.assertEqual(display.split_name("🍯🇹🇷 Turkay¹"), ("TR", "Turkay¹"))

    def test_variation_selector_and_dash_go(self):
        self.assertEqual(display.split_name("6-🇩🇪️"), ("DE", "6"))

    def test_persian_zwnj_stays(self):
        cc, name = display.split_name("✅ تمامی سرویس‌ها بزودی فعال می‌شوند ✅")
        self.assertEqual(cc, "")
        self.assertIn("‌", name)  # ZWNJ in سرویس‌ها
        self.assertFalse(name.startswith("✅"))

    def test_name_of_only_emoji_is_kept(self):
        self.assertEqual(display.split_name("🔥"), ("", "🔥"))


class Sparkline(unittest.TestCase):
    def test_log_steps_and_colours(self):
        texts = {
            d: display.spark(
                [d],
                dead=False,
            )[-1]
            for d in (59, 61, 95, 450, 900)
        }
        self.assertEqual(texts[59].text, "▁")
        self.assertEqual(texts[61].text, "▂")
        self.assertEqual(texts[95].text, "▃")
        self.assertEqual((texts[95].role, texts[450].role, texts[900].role), ("bar", "warn", "bad"))

    def test_always_ten_columns(self):
        self.assertEqual(len("".join(c.text for c in display.spark([100] * 3, False))), 10)


class BackgroundTest(unittest.TestCase):
    def ago(self, seconds):  # a history time like mihomo's, local with offset
        return datetime.fromtimestamp(time.time() - seconds).astimezone().isoformat()

    def test_last_checked_is_the_stalest_node(self):
        st = state({"a": [entry(90, self.ago(10))], "b": [entry(0, self.ago(300))]})
        self.assertAlmostEqual(client.last_checked(st), time.time() - 300, delta=2)
        self.assertEqual(client.last_checked(state({"new": []})), 0)  # never measured


class Subscriptions(unittest.TestCase):
    def test_count_nodes(self):
        self.assertEqual(subscriptions.count_nodes("proxies:\n  - {name: a}\n  - {name: b}\n"), 2)
        links = "ss://a@h:1#x\nvless://b@h:2#y\n"
        self.assertEqual(subscriptions.count_nodes(base64.b64encode(links.encode()).decode()), 2)
        self.assertEqual(subscriptions.count_nodes(links), 2)
        self.assertEqual(subscriptions.count_nodes(""), 0)

    CONF = textwrap.dedent("""\
        # my config
        dns:
          nameserver-policy:
            "+.ir": [1.1.1.1, 8.8.8.8]
        proxy-providers:
          demo:
            type: http
            url: "https://panel/sub"

        proxy-groups:
          - name: AUTO
            type: url-test
            use: [demo]   # subscriptions
          - name: PROXY
            type: select
            proxies: [MAIN]
            use: [manual, demo]
        rules:
          - MATCH,PROXY
        """)

    def test_edit_config_keeps_comments_and_adds_everything(self):
        out = subscriptions.edit_config(self.CONF, "new", "https://new.example/sub", ua="v2rayN/7.0",
                             host="new.example", groups=("AUTO", "PROXY"))  # fmt: skip
        self.assertIn("# my config", out)
        self.assertIn("use: [demo, new]   # subscriptions", out)
        self.assertIn("use: [manual, demo, new]", out)
        self.assertIn('"new.example": [1.1.1.1, 8.8.8.8]', out)
        self.assertIn("      interval: 900", out)  # health check every 15 min, like the others
        self.assertLess(out.index("  new:"), out.index("proxy-groups:"))

    def test_edit_config_refuses_group_without_use(self):
        conf = self.CONF.replace("    use: [demo]   # subscriptions\n", "")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(common.Fail):
            subscriptions.edit_config(conf, "new", "https://n/sub", ua="x", host="n", groups=("AUTO",))
        self.assertIn("has no 'use: [...]' line", err.getvalue())

    def test_edit_config_skips_dns_for_ip_hosts(self):
        out = subscriptions.edit_config(self.CONF, "ip", "http://10.0.0.1/sub", ua="x", host="10.0.0.1",
                             groups=("AUTO",))  # fmt: skip
        self.assertNotIn('"10.0.0.1"', out)


class TelegramSources(unittest.TestCase):
    def test_schedule_supports_intervals_local_times_and_manual_refresh(self):
        source = telegram.telegram_settings("https://t.me/ExampleChannel", "20:00,08:00", 30, 10)
        self.assertEqual(source.channel, "@examplechannel")
        self.assertEqual(source.schedule, "08:00,20:00")
        morning = datetime(2026, 12, 4, 8).timestamp()
        self.assertFalse(telegram.telegram_due(source, morning - 1))
        self.assertTrue(telegram.telegram_due(source, morning))
        self.assertFalse(telegram.telegram_due(source._replace(refreshed=morning), morning + 60))
        self.assertFalse(telegram.telegram_due(source._replace(attempted=morning), morning + 60))
        self.assertTrue(telegram.telegram_due(source._replace(attempted=morning), morning + 300))
        self.assertFalse(telegram.telegram_due(source._replace(schedule="off"), morning))
        self.assertTrue(
            telegram.telegram_due(source._replace(schedule="30m", refreshed=morning), morning + 1800)
        )
        self.assertEqual(
            telegram.telegram_settings("https://t.me/c/1234567890/42", "off", 30, 10).channel,
            "-1001234567890",
        )

    def test_refresh_keeps_fastest_old_and_manual_configs_and_rolls_back(self):
        pool = "Telegram"
        provider = routing.pool_key(pool)
        prefix = f" · tg-{provider[-16:]}-"
        fast, slow, failed = (f"{name}{prefix}{i:012x}" for i, name in enumerate(("Fast", "Slow", "Failed")))
        records = [
            {"name": name, "history": [entry(delay)]}
            for name, delay in ((fast, 40), (slow, 200), (failed, 0))
        ]
        fixture = state({})
        fixture.providers[provider] = {"proxies": records}
        uri = "vless://fixture@127.0.0.1:1234"
        current = (
            "\n".join(
                link_ops.rename_link(f"{uri}?path={i}", n)
                for i, n in enumerate((fast, slow, failed, "Manual"))
            )
            + "\n"
        )
        incoming = f"{uri}?path=new#Fresh"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "links.txt"
            path.write_text(current)

            def provider_api(endpoint, method="GET", **kwargs):
                if method == "PUT":
                    return 204, {}
                names = [{"name": routing.link_name(line)} for line in path.read_text().splitlines()]
                return 200, {"proxies": names}

            def parse(links):
                return [("Fresh", "Vless")] * len(links)

            with (
                mock.patch.object(settings, "LIBRARY", path.with_suffix(".json")),
                mock.patch.object(settings, "TEST_INSTANCE", True),
                mock.patch.object(client.State, "load", return_value=fixture),
                mock.patch.object(pools, "pool_target", return_value=(provider, path)),
                mock.patch.object(link_ops, "parse_links", side_effect=parse),
                mock.patch.object(storage, "replace_managed_file", side_effect=Path.write_text),
                mock.patch.object(client, "api", side_effect=provider_api) as api,
            ):
                report = telegram.replace_telegram_links(pool, incoming, 1)
                self.assertIn("1 older kept · 2 replaced", report)
                updated = path.read_text()
                names = [routing.link_name(line) for line in updated.splitlines()]
                self.assertEqual(names[:2], ["Manual", fast])
                self.assertTrue(names[2].startswith("Fresh" + prefix))
                telegram.replace_telegram_links(pool, "nothing usable", 0)
                self.assertEqual(updated, path.read_text())
                api.side_effect = [(500, None), (200, {"proxies": []}), (204, None)]
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(common.Fail):
                    telegram.replace_telegram_links(pool, incoming.replace("path=new", "path=next"), 0)
                self.assertEqual(updated, path.read_text())


class BulkConfigs(unittest.TestCase):
    def test_keep_in_my_configs_leaves_named_pools_and_backs_up_local_providers(self):
        fixture = state({})
        named = routing.pool_key("Travel")
        providers = {"links": ["Alexhost", "Old"], "manual": ["YamlOld"], named: ["TravelOnly"]}
        fixture.proxies["HAND"]["all"] = [name for names in providers.values() for name in names]
        fixture.providers.update(
            {
                provider: {"proxies": [{"name": name, "provider-name": provider} for name in names]}
                for provider, names in providers.items()
            }
        )
        fixture.nodes = {
            node["name"]: node for item in fixture.providers.values() for node in item["proxies"]
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            links, yaml = path / "links.txt", path / "nodes.yaml"
            original_links = "ss://example.test#Alexhost\nss://example.test#Old\n"
            original_yaml = "proxies:\n  - {name: YamlOld, type: ss}\n"
            links.write_text(original_links)
            yaml.write_text(original_yaml)
            after = state({})
            with (
                mock.patch.object(client.State, "load", side_effect=[fixture, after]),
                mock.patch.multiple(
                    settings,
                    LIBRARY=path / "state.json",
                    LINKS=links,
                    NODES=yaml,
                    CONF=path / "config.yaml",
                    TEST_INSTANCE=True,
                ),
                mock.patch.object(storage, "replace_managed_file", side_effect=Path.write_text),
                mock.patch.object(client, "restart") as restart,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertTrue(
                    configs.delete_configs(["Alexhost"], "HAND", keep=True, confirm_delete=lambda *_: True)
                )
            self.assertEqual(links.read_text(), "ss://example.test#Alexhost\n")
            self.assertEqual(yaml.read_text(), "proxies:\n")
            restart.assert_called_once()
            backups = list((path / "backups").iterdir())
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
            saved = json.loads(backups[0].read_text())
            self.assertEqual(saved, {str(links): original_links, str(yaml): original_yaml})


class Administration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.files = {key: home / path.name for key, path in settings.ADMIN_FILES.items()}
        self.files["config"].write_text(Subscriptions.CONF)
        self.files["links"].write_text("# existing\n")
        self.files["nodes"].write_text("proxies: []\n")

    def test_pool_helper_restricts_provider_paths(self):
        provider = routing.pool_key("Hand")
        conf = self.files["config"]
        conf.write_text(
            conf.read_text().replace(
                "proxy-providers:\n",
                f"proxy-providers:\n  {provider}: {{type: file, path: ./providers/{provider}.txt}}\n",
            )
        )
        link = "vless://test@127.0.0.1:443#manual\n"
        request = {"action": "write-pool-links", "provider": provider, "text": link}
        helper.admin_action(request, self.files)
        self.assertEqual(self.files["links"].read_text(), "# existing\n")
        self.assertEqual(
            helper.admin_action({"action": "read-pool-links", "provider": provider}, self.files),
            link,
        )
        with self.assertRaises(ValueError):
            helper.admin_action({**request, "provider": routing.pool_key("Other")}, self.files)

    def test_pool_helper_archives_without_rewriting_providers_or_other_pools(self):
        active = pools.edit_pool_config(pools.edit_pool_config(CONFIG, "Work, West"), "Travel")
        archived = helper.admin_config_edit(active, [{"operation": "archive-pool", "pool": "Work, West"}])
        self.assertEqual(archived, active.replace(', "Pool \\u00b7 Work, West"', "", 1))
        restored = helper.admin_config_edit(archived, [{"operation": "restore-pool", "pool": "Work, West"}])
        self.assertEqual(
            restored,
            active.replace(
                '"Pool \\u00b7 Work, West", "Pool \\u00b7 Travel"',
                '"Pool \\u00b7 Travel", "Pool \\u00b7 Work, West"',
            ),
        )

    def test_default_order_only_accepts_active_auto_routes(self):
        active = pools.edit_pool_config(CONFIG, "Travel")
        auto = routing.pool_auto_route("Travel")
        new = helper.admin_config_edit(
            active, [{"operation": "default-order", "routes": [auto, "AUTO", "HAND"]}]
        )
        self.assertIn('proxies: ["Pool Auto · Travel", AUTO, HAND]', new)
        for routes in ([], ["AUTO", "AUTO"], [routing.pool_route("Travel")], ["DIRECT"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(common.Fail):
                pools.edit_default_order(active, routes)
        archived = pools.edit_pool_visibility(new, "Travel", restore=False)
        self.assertIn("proxies: [AUTO, HAND]", archived)
        sole_pool = pools.edit_default_order(active, [auto])
        self.assertIn("proxies: [HAND, AUTO]", pools.edit_pool_visibility(sole_pool, "Travel", restore=False))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(common.Fail):
            pools.edit_default_order(archived, [auto])

    def test_pool_helper_limits_clear_to_a_new_file_for_the_same_pool(self):
        name = "Travel"
        provider = routing.pool_key(name)
        conf = self.files["config"]
        active = pools.edit_pool_config(CONFIG, name)
        conf.write_text(active)
        old_path = helper.admin_links_path(self.files, provider)
        old_path.write_text("vless://test@127.0.0.1:443#original\n")
        generation = "4" * 32
        edits = [{"operation": "clear-pool", "pool": name, "generation": generation}]
        new = pools.edit_clear_pool(active, name, generation)
        request = {
            "action": "config",
            "before": admin.file_digest(active),
            "after": admin.file_digest(new),
            "edits": edits,
        }
        with mock.patch.object(common, "run", return_value=subprocess.CompletedProcess([], 0)):
            backup = helper.admin_action(request, self.files)
            self.assertEqual(
                helper.admin_links_path(self.files, provider).name, f"{provider}-{generation}.txt"
            )
            self.assertIn("#original", old_path.read_text())
            helper.admin_action(
                {"action": "rollback", "backup": backup, "after": request["after"]}, self.files
            )
        self.assertEqual(helper.admin_links_path(self.files, provider), old_path)
        with self.assertRaises(ValueError):
            pools.edit_clear_pool(active, name, "../../other")

    def test_allowed_links_and_fixed_paths(self):
        link = "vless://test@127.0.0.1:443#manual\n"
        helper.admin_action({"action": "write-links", "text": link, "append": True}, self.files)
        self.assertIn(link, helper.admin_action({"action": "read", "file": "links"}, self.files))
        with self.assertRaises(KeyError):
            helper.admin_action({"action": "read", "file": "/etc/shadow"}, self.files)
        with self.assertRaises(ValueError):
            helper.admin_action({"action": "write-links", "text": "rules: [MATCH,DIRECT]"}, self.files)
        self.assertEqual(self.files["links"].read_text(), "# existing\n" + link)

    def test_config_uses_only_validated_subscription_operations(self):
        old = self.files["config"].read_text()
        edits = [
            {
                "operation": "add",
                "name": "new",
                "url": "https://panel.test/list",
                "ua": "mihomo/1.19.34",
            }
        ]
        new = helper.admin_config_edit(old, edits)
        request = {
            "action": "config",
            "edits": edits,
            "before": admin.file_digest(old),
            "after": admin.file_digest(new),
        }
        with mock.patch.object(common, "run", return_value=subprocess.CompletedProcess([], 0)):
            backup = helper.admin_action(request, self.files)
            self.assertEqual(self.files["config"].read_text(), new)
            with self.assertRaises(ValueError):
                helper.admin_action(request, self.files)
            helper.admin_action(
                {"action": "rollback", "backup": backup, "after": request["after"]}, self.files
            )
        self.assertEqual(self.files["config"].read_text(), old)
        with self.assertRaises(ValueError):
            helper.admin_config_edit(old, [{"operation": "set-ipv6", "name": "x"}])
        with self.assertRaises(ValueError):
            helper.admin_config_edit(old, [{**edits[0], "url": "file:///etc/shadow"}])


class Removal(unittest.TestCase):
    CONF = textwrap.dedent("""\
        dns:
          nameserver-policy:
            "+.ir": [1.1.1.1]
            # subscription host (mihomo-tui): fetched DIRECT anyway
            "new.example": [1.1.1.1]
            "+.handwritten.site": [1.1.1.1]
        proxy-providers:
          # Seller subscription
          demo:
            type: http
            url: "https://panel.handwritten.site/sub"
            health-check:
              interval: 900

          # added by mihomo-tui
          new:
            type: http
            url: "https://new.example/sub"
        proxy-groups:
          - name: AUTO
            type: url-test
            use: [demo, new]   # subscriptions
          - name: PROXY
            type: select
            use: [manual, demo, new]
        rules:
          - MATCH,PROXY
        """)

    def quiet(self):
        return contextlib.redirect_stderr(io.StringIO())

    def test_remove_sub_takes_every_reference(self):
        out = subscriptions.remove_sub_text(self.CONF, "new")
        self.assertNotIn("new:", out)
        self.assertNotIn("# added by mihomo-tui", out)
        self.assertIn("use: [demo]   # subscriptions", out)
        self.assertIn("use: [manual, demo]", out)
        self.assertNotIn('"new.example"', out)  # the DNS line -s added
        self.assertIn('"+.handwritten.site"', out)  # hand-written DNS stays
        self.assertIn("# Seller subscription", out)

    def test_remove_sub_takes_its_comment_and_keeps_the_rest(self):
        out = subscriptions.remove_sub_text(self.CONF, "demo")
        self.assertNotIn("# Seller subscription", out)
        self.assertIn("  new:", out)
        self.assertIn("use: [new]   # subscriptions", out)

    def test_remove_sub_refuses_the_only_one(self):
        conf = subscriptions.remove_sub_text(self.CONF, "new")
        with self.quiet(), self.assertRaises(common.Fail):
            subscriptions.remove_sub_text(conf, "demo")

    NODES = textwrap.dedent("""\
        proxies:
          # my VPS
          - name: vps-ssh
            type: ssh
            server: 203.0.113.7
            port: 22
          - {name: "6-🇩🇪️", type: ss, server: 198.51.100.1, port: 8388}

          # spare
          - name: spare
            type: ss
            server: 198.51.100.2
        """)

    def test_remove_yaml_node_block_entry(self):
        out = configs.remove_yaml_node(self.NODES, "vps-ssh")
        self.assertNotIn("vps-ssh", out)
        self.assertNotIn("203.0.113.7", out)
        self.assertIn("# my VPS", out)  # the comment above stays
        self.assertIn("spare", out)

    def test_remove_yaml_node_flow_entry_and_unknown(self):
        out = configs.remove_yaml_node(self.NODES, "6-🇩🇪️")
        self.assertNotIn("198.51.100.1", out)
        self.assertIn("# spare", out)
        with self.quiet(), self.assertRaises(common.Fail):
            configs.remove_yaml_node(self.NODES, "nope")

    def test_link_name(self):
        self.assertEqual(routing.link_name("ss://YWVzOng@1.2.3.4:443#My%20Node"), "My Node")
        vmess = base64.b64encode(json.dumps({"ps": "vm-node", "add": "h"}).encode()).decode()
        self.assertEqual(routing.link_name(f"vmess://{vmess}"), "vm-node")
        self.assertEqual(routing.link_name("vless://uuid@host:443"), "")


class IPv6(unittest.TestCase):
    CONF = textwrap.dedent("""\
        mode: rule
        ipv6: false  # was off
        dns:
          enable: true
          nameserver:
            - https://1.1.1.1/dns-query

        rules:
          - MATCH,PROXY
        """)

    def test_on_sets_it_and_adds_dns_ipv6_false(self):
        out = network.ipv6_text(self.CONF, True)
        self.assertIn("\nipv6: true\n", out)
        self.assertEqual(out.count("ipv6:"), 2)
        self.assertIn("dns:\n  ipv6: false  #", out)  # first in the block, its indent
        self.assertIn("  nameserver:\n    - https://1.1.1.1/dns-query\n\nrules:", out)
        self.assertEqual(network.ipv6_text(out, True), out)  # twice: no second dns line

    def test_off_leaves_dns_alone(self):
        on = network.ipv6_text(self.CONF, True)
        off = network.ipv6_text(on, False)
        self.assertIn("\nipv6: false\n", off)
        self.assertIn("  ipv6: false  #", off)  # dns keeps its line
        self.assertEqual(network.ipv6_text(self.CONF, False).count("ipv6:"), 1)

    def test_dns_ipv6_already_set_is_kept(self):
        conf = self.CONF.replace("  enable: true\n", "  enable: true\n  ipv6: true\n")
        out = network.ipv6_text(conf, True)
        self.assertIn("  ipv6: true\n", out)
        self.assertEqual(out.count("ipv6:"), 2)

    def test_missing_line_goes_after_mode(self):
        out = network.ipv6_text(self.CONF.replace("ipv6: false  # was off\n", ""), True)
        self.assertTrue(out.startswith("mode: rule\nipv6: true\ndns:\n  ipv6: false"))
        self.assertEqual(network.ipv6_text("rules: []\n", False), "ipv6: false\nrules: []\n")


class TrafficMode(unittest.TestCase):
    config = textwrap.dedent("""\
        # keep this heading
        mixed-port: 0 # local listener
        dns:
          enable: true
        tun: # tunnel options
          stack: system
          enable: true  # route traffic
          auto-route: true
          auto-detect-interface: true
          dns-hijack: ["any:53"]
        mode: rule
        """)

    def test_edits_only_traffic_settings_and_keeps_comments(self):
        expected = self.config.replace("mixed-port: 0", "mixed-port: 7890").replace(
            "enable: true  # route", "enable: false  # route"
        )
        self.assertEqual(network.traffic_mode_text(self.config, tun=False), expected)
        self.assertEqual(
            network.traffic_mode_text(expected, tun=True, port=1024),
            self.config.replace("mixed-port: 0", "mixed-port: 1024"),
        )
        self.assertEqual(
            network.traffic_mode_text(
                "tun: {stack: system, auto-route: true} # keep\n", tun=False, port=65535
            ),
            "mixed-port: 65535\ntun: {enable: false, stack: system, auto-route: true} # keep\n",
        )

    def test_adds_missing_sections_or_enable(self):
        self.assertEqual(
            network.traffic_mode_text("mode: rule\n", tun=False),
            "mixed-port: 7890\ntun:\n  enable: false\nmode: rule\n",
        )
        self.assertEqual(
            network.traffic_mode_text("mode: rule\n", tun=True),
            "tun:\n  enable: true\n  stack: system\n  auto-route: true\n  auto-detect-interface: true\n"
            '  dns-hijack: ["any:53"]\nmode: rule\n',
        )
        self.assertEqual(
            network.traffic_mode_text("tun: # options\n    # keep\n    stack: system\n", tun=True),
            "tun: # options\n    # keep\n    enable: true\n    stack: system\n",
        )
        self.assertEqual(
            network.traffic_mode_text("{mode: rule}\n", tun=False),
            "{mixed-port: 7890, tun: {enable: false}, mode: rule}\n",
        )

    def test_admin_operation_validates_and_matches_local_edit(self):
        edit = {"operation": "traffic-mode", "tun": False, "port": 8080}
        self.assertEqual(
            helper.admin_config_edit(self.config, [edit]),
            network.traffic_mode_text(self.config, tun=False, port=8080),
        )
        for port in (True, False, "7890", 7890.0, 0, 1023, 65536):
            with self.subTest(port=port), self.assertRaises(ValueError):
                helper.admin_config_edit(self.config, [{**edit, "port": port}])
        with self.assertRaises(ValueError):
            helper.admin_config_edit(self.config, [{**edit, "tun": "false"}])

    def test_set_mode_uses_admin_edits_only_if_supported(self):
        for supported in (False, True):
            with (
                self.subTest(supported=supported),
                mock.patch.object(
                    client,
                    "get",
                    side_effect=[
                        {"tun": {"enable": True}},
                        {"tun": {"enable": False}, "mixed-port": 7890},
                    ],
                ),
                mock.patch.object(locking, "locked_file", return_value=contextlib.nullcontext()),
                mock.patch.object(admin, "read_root_file", return_value=self.config),
                mock.patch.object(storage, "apply_config") as apply,
                mock.patch.object(admin, "admin_supports", return_value=supported) as supports,
                mock.patch.object(common, "say") as say,
            ):
                self.assertEqual(network.set_traffic_mode(), (False, 7890))
                expected = {"edits": [{"operation": "traffic-mode", "tun": False, "port": None}]}
                apply.assert_called_once_with(
                    network.traffic_mode_text(self.config, tun=False),
                    old=self.config,
                    edits=expected["edits"] if supported else None,
                )
                supports.assert_called_once_with("traffic-mode")
                say.assert_called_once_with("Traffic mode: Proxy on 127.0.0.1:7890 (HTTP/SOCKS5 · TUN off)")

    def test_web_respects_active_traffic_mode(self):
        for config in (
            (200, {"tun": {"enable": True}, "mixed-port": 7890}),
            (200, {"tun": {"enable": False}, "mixed-port": 8080, "port": 8081}),
            (200, {"tun": {"enable": False}, "mixed-port": 0, "port": 8081}),
            (503, None),
        ):
            with (
                self.subTest(config=config),
                mock.patch.object(client, "api", return_value=config),
                mock.patch.object(urllib.request, "build_opener") as build,
            ):
                network.web("https://example.test/")
                handler = build.call_args.args[0]
                cfg = config[1] or {}
                port = cfg.get("mixed-port") or cfg.get("port")
                if port and not cfg["tun"]["enable"]:
                    url = f"http://127.0.0.1:{port}"
                    self.assertEqual(handler.proxies, {"http": url, "https": url})
                else:
                    self.assertEqual(handler.proxies, {})


class LiveMenu(unittest.TestCase):
    def test_delay_cells(self):
        self.assertEqual(display.live_delay(0), display.Cell("   dead", "muted"))
        # the cut-off, not a delay
        self.assertEqual(display.live_delay(settings.LIVE_TIMEOUT), display.Cell("> 2.5 s", "warn"))
        self.assertEqual(display.live_delay(123), display.Cell(" 123 ms", "ok"))

    def test_pool_health_uses_latest_results_for_members_only(self):
        st = state(
            {
                "fast": [entry(80), entry(0)],
                "live": [entry(75)],
                "outside": [entry(10)],
                "unchecked": [],
            }
        )
        route = routing.pool_route("Travel")
        st.proxies[route] = {
            "type": "Selector",
            "all": ["fast", "live", "REJECT", routing.pool_auto_route("Travel")],
        }
        self.assertEqual(
            display.pool_health(st, route), [display.Cell("1/2", "warn"), display.Cell(" 75 ms", "ok")]
        )
        st.proxies[route]["all"] = ["live"]
        self.assertEqual(
            display.pool_health(st, route), [display.Cell("1/1", "ok"), display.Cell(" 75 ms", "ok")]
        )
        st.proxies[route]["all"] = ["fast", "unchecked"]
        self.assertEqual(display.pool_health(st, route), [display.Cell("pending", "muted")])
        st.proxies[route]["all"] = ["fast"]
        self.assertEqual(display.pool_health(st, route), [display.Cell("down", "bad")])
        st.proxies[route]["all"] = ["REJECT"]
        self.assertEqual(display.pool_health(st, route), [display.Cell("empty", "muted")])

    def test_terminal_sparkline(self):
        cells = display.spark([100, 0, 5000], dead=False)
        self.assertEqual([(c.text, c.role) for c in cells[1:]], [("▃", "bar"), ("×", "bad"), ("▇", "bad")])
        dead = display.spark([100, 0], dead=True)
        self.assertEqual({c.role for c in dead[1:]}, {"muted"})
        self.assertEqual("".join(c.text for c in dead[1:]), "▃·")

    def test_price_tag_comes_out_of_the_name(self):
        self.assertEqual(display.cost("تانل¹ – ترکیه (2x ضریب)"), ("تانل¹ – ترکیه", "×2"))
        self.assertEqual(display.cost("تانل² – آمریکا (x2 ضریب)"), ("تانل² – آمریکا", "×2"))
        self.assertEqual(display.cost("تانل¹ – آلبانی (2x) یوتیوب"), ("تانل¹ – آلبانی یوتیوب", "×2"))
        self.assertEqual(display.cost("Box (1080p)"), ("Box (1080p)", ""))

    def test_width_and_cut(self):
        self.assertEqual(display.width(" +--+\t"), 6)
        self.assertEqual(display.width("a\u200cb"), 2)  # ZWNJ takes no cell
        self.assertEqual(display.width("名"), 2)
        self.assertEqual(display.cut("abcdef", 4), "abc…")
        self.assertEqual(display.cut("abc", 4), "abc")

    def test_worker_events_wake_and_drain_without_losing_keys(self):
        with contextlib.ExitStack() as cleanup:
            tty_read, tty_write = os.pipe()
            wake_read, wake_write = os.pipe()
            for fd in (tty_read, tty_write, wake_read, wake_write):
                cleanup.callback(os.close, fd)
            os.set_blocking(wake_read, False)
            os.set_blocking(wake_write, False)
            worker = Worker(wake_write)
            keys = Keys(tty_read, wake_read)
            worker.emit(("probe", "1"))
            worker.emit(("probe", "2"))
            os.write(tty_write, b"r")
            self.assertEqual(keys.read(timeout=None), ["r"])
            self.assertEqual(worker.events.get_nowait(), ("probe", "1"))
            self.assertEqual(worker.events.get_nowait(), ("probe", "2"))
            with self.assertRaises(BlockingIOError):
                os.read(wake_read, 1)

    def test_worker_caches_version_until_refresh(self):
        worker = Worker()
        st = state({})
        replies = {
            "/proxies": {"proxies": st.proxies},
            "/providers/proxies": {"providers": st.providers},
            "/configs": {"ipv6": True},
            "/version": {"version": "before"},
        }
        with mock.patch.object(client, "api", side_effect=lambda path: (200, replies[path])) as api:
            self.assertEqual(worker.snapshot().version, "before")
            replies["/version"] = {"version": "after"}
            self.assertEqual(worker.snapshot().version, "before")
            self.assertEqual(worker.snapshot(refresh_version=True).version, "after")
        self.assertEqual(api.call_args_list.count(mock.call("/version")), 2)

    def test_worker_startup_reuses_recent_history_and_manual_refresh_still_probes(self):
        for last, wait, job in ((94, 0, None), (0, 0, None), (96, 1, "sort"), (99, 4, "sort")):
            with self.subTest(last=last):
                worker = Worker()
                snapshot = Snapshot(state({"node": [entry(80)]}), False)
                first_job = (job, None) if job else queue.Empty
                with (
                    mock.patch.object(worker, "snapshot", return_value=snapshot),
                    mock.patch.object(worker.jobs, "get", side_effect=[first_job, ("close", None)]) as get,
                    mock.patch.object(client, "last_checked", return_value=last),
                    mock.patch.object(settings, "LIVE_EVERY", 5),
                    mock.patch.object(client, "fresh_test") as probe,
                    mock.patch.object(time, "time", return_value=100),
                    mock.patch.object(time, "monotonic", return_value=10),
                ):
                    worker.stop.is_set = mock.Mock(side_effect=lambda: get.call_count >= 2)
                    worker.run()
                self.assertEqual(get.call_args_list[0], mock.call(timeout=wait))
                event = worker.events.get_nowait()
                if job:
                    tested = time.strftime("%H:%M:%S", time.localtime(last))
                    self.assertEqual(event, ("tested", tested, snapshot, False))
                else:
                    self.assertEqual(event, ("snapshot", snapshot, False))
                probe.assert_called_once_with(settings.LIVE_TIMEOUT)

    def test_window_closes_before_launch(self):
        with (
            mock.patch.object(app, "close_window", return_value=True),
            mock.patch.object(app, "open_window") as launch,
        ):
            self.assertEqual(app.main(["--window"]), 0)
            launch.assert_not_called()

    def test_start_prompt(self):
        for key in ("enter", "esc", "n", "y"):
            with self.subTest(key=key):
                picker = Menu(None, window=True)
                picker.offer_start()
                rows, _ = Renderer(picker, 100, 22).render()
                screen = "\n".join("".join(span.text for span in row) for row in rows)
                self.assertIn("VPN is off", screen)
                self.assertIn("Start the VPN", screen)
                with (
                    mock.patch.object(client, "power") as power,
                    mock.patch.object(picker, "launch") as launch,
                ):
                    picker.key(key)
                    if key in {"enter", "y"}:
                        launch.call_args.args[1]()
                        power.assert_called_once_with(True)
                    else:
                        self.assertTrue(picker.finished)
                        launch.assert_not_called()


class Palette(unittest.TestCase):
    def test_reads_theme_and_falls_back(self):
        with tempfile.NamedTemporaryFile("w", suffix=".rasi", delete=False) as f:
            f.write("* {\n    green: #00ff00;\n    bg-window: #040404eb;\n}\n")
        try:
            pal = display.palette(Path(f.name))
        finally:
            os.unlink(f.name)
        self.assertEqual(pal["ok"], "#00ff00")
        self.assertEqual(pal["bar"], settings.FALLBACK["muted-hi"])
        self.assertEqual(display.palette(Path("/nonexistent"))["bad"], settings.FALLBACK["red"])


# ── integration ─────────────────────────────────────────────────────────────


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


SUB1 = """proxies:
  - {name: "🔥🇹🇷 تانل² – ترکیه", type: ss, server: 127.0.0.1, port: DEAD, cipher: aes-128-gcm, password: a}
  - {name: "🍯🇩🇪 Germany³", type: ss, server: 127.0.0.1, port: DEAD, cipher: aes-128-gcm, password: b}
  - {name: "✅ notice ✅", type: ss, server: 127.0.0.1, port: DEAD, cipher: aes-128-gcm, password: c}
"""
SUB2 = """proxies:
  - {name: "🍯🇳🇱 Netherland⁴", type: ss, server: 127.0.0.1, port: DEAD, cipher: aes-128-gcm, password: d}
  - {name: "🍯🇬🇧 United Kingdom⁵", type: ss, server: 127.0.0.1, port: DEAD, cipher: aes-128-gcm, password: e}
"""
MANUAL = """proxies:
  - {name: "6-🇩🇪️", type: ss, server: 127.0.0.1, port: DEAD, cipher: aes-128-gcm, password: f}
  - {name: vps-ssh, type: ss, server: 127.0.0.1, port: DEAD, cipher: aes-128-gcm, password: g}
"""
CONFIG = """external-controller: 127.0.0.1:API
secret: testsecret
log-level: silent
proxy-providers:
  manual:
    type: file
    path: ./providers/manual.yaml
    health-check: {enable: true, url: "http://127.0.0.1:DEAD/", interval: 300, lazy: false}
  links:
    type: file
    path: ./providers/links.txt
  demo:
    type: http
    url: "http://127.0.0.1:WEB/sub1"
    path: ./providers/demo.yaml
    interval: 21600
    proxy: DIRECT
    health-check: {enable: true, url: "http://127.0.0.1:DEAD/", interval: 300, lazy: false}

proxy-groups:
  - name: HAND
    type: url-test
    url: "http://127.0.0.1:DEAD/"
    use: [manual, links]
  - name: AUTO
    type: url-test
    url: "http://127.0.0.1:DEAD/"
    use: [demo]
  - name: MAIN
    type: fallback
    url: "http://127.0.0.1:DEAD/"
    proxies: [HAND, AUTO]
  - name: PROXY
    type: select
    proxies: [MAIN, HAND, AUTO]
    use: [manual, links, demo]
rules:
  - MATCH,PROXY
"""


class Panel(http.server.BaseHTTPRequestHandler):
    """The fake subscription panel, exit-IP trace and speed-test download."""

    dead = 0

    def do_GET(self):
        body = {
            "/sub1": SUB1.replace("DEAD", str(self.dead)).encode(),
            "/sub2": SUB2.replace("DEAD", str(self.dead)).encode(),
            "/sub3": SUB2.replace("DEAD", str(self.dead))
            .replace("Netherland", "Belgium")
            .replace("United Kingdom", "Austria")
            .encode(),
            "/trace": b"fl=1\nip=203.0.113.9\nloc=DE\n",
            "/bytes": b"\0" * 2_000_000,
        }.get(self.path.partition("?")[0])
        self.send_response(200 if body is not None else 404)
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *args):
        pass


class PickerSession:
    """Run the actual picker on a private tmux server and observe its drawn screen."""

    def __init__(self, test, name, cols, rows, *, env=None, window=False):
        self.test = test
        self.env = {**test.live_env(), **(env or {})}
        self.env.pop("TMUX", None)
        self.command = ["tmux", "-S", str(test.dir / f"{name}.sock"), "-f", "/dev/null"]
        test.addCleanup(self.tmux, "kill-server", check=False)
        self.tmux(
            "new-session",
            "-d",
            "-s",
            "picker",
            "-x",
            str(cols),
            "-y",
            str(rows),
            *CLI,
            *(["--picker"] if window else []),
            ";",
            "set-option",
            "-w",
            "remain-on-exit",
            "on",
        )

    def tmux(self, *args, check=True):
        return subprocess.run(
            [*self.command, *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=5,
            check=check,
        ).stdout

    def screen(self):
        return self.tmux("capture-pane", "-p", "-t", "picker")

    def send(self, *keys):
        self.tmux("send-keys", "-t", "picker", *keys)

    def type_text(self, text):
        self.send("-l", text)

    def wait_until(self, condition, *, description="picker state", timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.05)
        self.test.fail(f"Timed out waiting for {description}\n{self.screen()}")

    def wait_for(self, pattern, *, present=True, cursor=False):
        def found():
            screen = self.screen()
            lines = screen.splitlines() if cursor else [screen]
            visible = any(pattern in line and (not cursor or "▌" in line) for line in lines)
            return visible == present

        self.wait_until(found, description=f"{pattern!r} to be {'visible' if present else 'hidden'}")

    def assert_exited(self):
        def status():
            flag = "#{pane_dead}:#{pane_dead_status}"
            return self.tmux("display-message", "-p", "-t", "picker", flag).strip()

        self.wait_until(lambda: status().startswith("1:"), description="picker exit")
        self.test.assertEqual(status(), "1:0", self.screen())


@unittest.skipUnless(shutil.which("mihomo"), "no mihomo binary")
class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp(prefix="mihomo-tui-test."))
        cls.api_port, dead = free_port(), free_port()
        Panel.dead = dead
        cls.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Panel)
        threading.Thread(target=cls.web.serve_forever, daemon=True).start()
        web = cls.web.server_address[1]
        (cls.dir / "providers").mkdir()
        (cls.dir / "providers/manual.yaml").write_text(MANUAL.replace("DEAD", str(dead)))
        (cls.dir / "providers/links.txt").write_text("")
        cfg = CONFIG.replace("API", str(cls.api_port)).replace("WEB", str(web)).replace("DEAD", str(dead))
        (cls.dir / "config.yaml").write_text(cfg)
        (cls.dir / "secret").write_text("testsecret\n")
        cls.stub = cls.dir / "bin"
        cls.stub.mkdir()

        (cls.stub / "notify-send").write_text("#!/bin/sh\nexit 0\n")
        (cls.stub / "wl-paste").write_text("#!/bin/sh\nexit 1\n")
        for f in cls.stub.iterdir():
            f.chmod(0o755)
        cls.proc = subprocess.Popen(["mihomo", "-d", str(cls.dir), "-f", str(cls.dir / "config.yaml")],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
        for _ in range(100):
            if cls.api("/providers/proxies").get("providers", {}).get("demo", {}).get("proxies"):
                break
            time.sleep(0.1)
        else:
            cls.tearDownClass()
            raise unittest.SkipTest("the test mihomo didn't come up")
        cls.env = {
            **os.environ, "MIHOMO_API": f"127.0.0.1:{cls.api_port}",
            "MIHOMO_SECRET_FILE": str(cls.dir / "secret"), "PYTHONPATH": str(SCRIPTS),
            "MIHOMO_CONFIG": str(cls.dir / "config.yaml"),
            "MIHOMO_LINKS": str(cls.dir / "providers/links.txt"),
            "MIHOMO_NODES": str(cls.dir / "providers/manual.yaml"),
            "MIHOMO_TRACE_URL": f"http://127.0.0.1:{web}/trace", "MIHOMO_SPEED_URL": f"http://127.0.0.1:{web}/bytes",
            "PATH": f"{cls.stub}:{os.environ['PATH']}",

        }  # fmt: skip
        cls.web_port = web

    @classmethod
    def tearDownClass(cls):
        cls.proc.kill()
        cls.proc.wait()
        cls.web.shutdown()
        cls.web.server_close()
        shutil.rmtree(cls.dir, ignore_errors=True)

    @classmethod
    def api(cls, path, method="GET", body=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.api_port}{path}", method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer testsecret"},
        )  # fmt: skip
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=3) as r:
                data = r.read()
                return json.loads(data) if data else {}
        except OSError:
            return {}

    def run_pick(self, *args):
        return subprocess.run(
            [*CLI, *args],
            env=self.env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )

    def operation(self, expression, *args):
        """Use the same isolated settings as the terminal, with a fresh module cache per operation."""
        code = (
            "import sys\nfrom pathlib import Path\n"
            "from mihomo_tui import client,links,pools,configs,subscriptions,network,storage,telegram\n"
            "args=sys.argv[1:]\n" + expression
        )
        return subprocess.run(
            [sys.executable, "-c", code, *args],
            cwd=SCRIPTS,
            env=self.env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )

    def now(self):
        return self.api("/proxies")["proxies"]["PROXY"]["now"]

    def select(self, group, name):
        """Selects NAME in GROUP (pins it, for url-test/fallback); undone after the test."""
        before = self.api("/proxies")["proxies"][group]["now"]
        self.api(f"/proxies/{urllib.parse.quote(group)}", "PUT", {"name": name})
        if group == "PROXY":
            self.addCleanup(self.api, "/proxies/PROXY", "PUT", {"name": before})
        else:
            self.addCleanup(self.api, f"/proxies/{urllib.parse.quote(group)}", "DELETE")

    def test_routing_pools_keep_membership_and_selection_scoped(self):
        conf = self.dir / "config.yaml"
        before = conf.read_text()

        def restore():
            conf.write_text(before)
            self.api("/configs?force=true", "PUT", {"path": str(conf)})
            self.api("/proxies/PROXY", "PUT", {"name": "MAIN"})
            for name in ("Hand", "Travel"):
                for file in (self.dir / "providers").glob(f"{routing.pool_key(name)}*.txt"):
                    file.unlink()

        self.addCleanup(restore)
        for pool in ("Hand", "Travel"):
            p = self.operation("pools.create_pool(*args)", pool)
            self.assertEqual(p.returncode, 0, p.stderr)
            path = self.dir / "pool-import.txt"
            path.write_text(f"vless://fixture@127.0.0.1:{Panel.dead}#{pool}Node\n")
            p = self.operation("links.import_links(Path(args[0]).read_text(),None,pool=args[1])", path, pool)
            self.assertEqual(p.returncode, 0, p.stderr)

        cache = self.dir / "providers" / f"{subscriptions.provider_name('127')}.yaml"
        if cache.exists():
            self.addCleanup(cache.write_text, cache.read_text())
        else:
            self.addCleanup(cache.unlink, missing_ok=True)
        cache.write_text(SUB1.replace("DEAD", str(Panel.dead)))
        path.write_text(f"http://127.0.0.1:{self.web_port}/sub3?pool=travel\n")
        p = self.operation(
            "subscriptions.import_subscriptions(Path(args[0]).read_text(),None,pool=args[1])", path, "Travel"
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        proxies = self.api("/proxies")["proxies"]
        hand, travel = routing.pool_route("Hand"), routing.pool_route("Travel")
        hand_auto, travel_auto = routing.pool_auto_route("Hand"), routing.pool_auto_route("Travel")
        self.assertEqual(set(proxies[hand]["all"]), {hand_auto, "HandNode"})
        self.assertEqual(proxies[hand_auto]["all"], ["HandNode"])
        self.assertIn("TravelNode", proxies[travel_auto]["all"])
        self.assertTrue(any("Belgium" in node for node in proxies[travel_auto]["all"]))
        self.assertNotIn("HandNode", proxies[travel_auto]["all"])
        self.assertTrue({"MAIN", "HandNode", "TravelNode", hand, travel} <= set(proxies["PROXY"]["all"]))
        self.assertFalse({"HandNode", "TravelNode"} & set(proxies["HAND"]["all"]))
        p = self.operation("pools.select_pool(*args)", "Hand")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.now(), hand)
        self.assertEqual(self.api("/proxies")["proxies"][hand]["now"], hand_auto)
        p = self.operation("pools.select_pool('Travel', 'TravelNode')")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.now(), travel)
        self.assertEqual(self.api("/proxies")["proxies"][travel]["now"], "TravelNode")

        members = set(proxies[travel_auto]["all"])
        p = self.operation("pools.set_pool_visibility('Travel')")
        self.assertEqual(p.returncode, 0, p.stderr)
        after = self.api("/proxies")["proxies"]
        self.assertNotIn(travel, after["PROXY"]["all"])
        self.assertTrue({hand, *members} <= set(after["PROXY"]["all"]))
        self.assertEqual(self.now(), "MAIN")
        p = self.operation("pools.set_pool_visibility('Travel',restore=True)")
        self.assertEqual(p.returncode, 0, p.stderr)
        after = self.api("/proxies")["proxies"]
        self.assertIn(travel, after["PROXY"]["all"])
        self.assertEqual(set(after[travel_auto]["all"]), members)

        p = self.operation("pools.select_pool(*args)", "Travel")
        self.assertEqual(p.returncode, 0, p.stderr)
        p = self.operation("pools.clear_pool('Travel')")
        self.assertEqual(p.returncode, 0, p.stderr)

        after = self.api("/proxies")["proxies"]
        self.assertFalse(members.intersection(after[travel_auto]["all"]))
        self.assertFalse(members.intersection(after[travel]["all"]))
        self.assertNotIn("TravelNode", after["PROXY"]["all"])
        self.assertIn("HandNode", after["PROXY"]["all"])
        self.assertEqual(self.now(), "MAIN")

        p = self.operation(
            "subscriptions.import_subscriptions(Path(args[0]).read_text(),None,pool=args[1])", path, "Travel"
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        path.write_text(f"vless://fixture@127.0.0.1:{Panel.dead}#FreshNode\n")
        p = self.operation("links.import_links(Path(args[0]).read_text(),None,pool=args[1])", path, "Travel")
        self.assertEqual(p.returncode, 0, p.stderr)
        after = self.api("/proxies")["proxies"]
        self.assertEqual(set(after[travel_auto]["all"]), members - {"TravelNode"} | {"FreshNode"})
        p = self.operation("client.set_to('MAIN')")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.now(), "MAIN")

    def test_update_subs(self):
        p = self.operation("print(client.refresh_subscription('demo')[1])")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("demo: updated · 3 → 3 nodes", p.stdout)

    def test_add_link_then_refuse_duplicate(self):
        dead = Panel.dead
        link = (
            f"ss://{base64.urlsafe_b64encode(b'aes-128-gcm:x').decode().rstrip('=')}@127.0.0.1:{dead}#newnode"
        )
        p = self.operation("links.add_link(*args)", link)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("added 'newnode'", p.stdout)
        self.assertIn(link, (self.dir / "providers/links.txt").read_text())
        names = [n["name"] for n in self.api("/providers/proxies/links")["proxies"]]
        self.assertIn("newnode", names)
        p = self.operation("links.add_link(*args)", link)
        self.assertEqual(p.returncode, 1)
        self.assertIn("already in", p.stderr)

    def test_batch_import_telegram_and_save_groups(self):
        path = self.dir / "telegram.txt"
        links_file = self.dir / "providers/links.txt"
        previous = links_file.read_text()

        def restore():
            links_file.write_text(previous)
            self.api("/configs?force=true", "PUT", {"path": str(self.dir / "config.yaml")})
            (self.dir / "pick-groups.json").unlink(missing_ok=True)

        self.addCleanup(restore)
        prefix = f"vless://SoonTeam@127.0.0.1:{Panel.dead}"
        # Names, options and scale model the original paste using only local addresses.
        long_link = prefix + "?security=reality&pqv=" + "a" * 2500 + "#PQ"
        links = [f"{prefix}?type=tcp&encryption=none&security=none#France"]
        links.append(f"{prefix}?security=none&type=tcp&encryption=none#Duplicate")
        links.extend(f"vless://fake-{n}@127.0.0.1:{Panel.dead}?type=raw#Node{n}" for n in range(108))
        text = (
            "[12/3/26 2:32 AM] Source: prose\nلوکیشن: فرانسه 🇫🇷\n\n"
            + long_link
            + "\n"
            + "\n".join(links)
            + "\n@Source\n"
            + "[12/3/26 2:44 AM] Source: prose\nلوکیشن: اسپانیا 🇪🇸\n"
            + f"trojan://fake@127.0.0.1:{Panel.dead}#France\n"
            + "vless://broken#Reject\n"
        )
        self.assertEqual(len(link_ops.import_candidates(text, None, False)[0]), 113)
        path.write_text(text)
        p = self.operation("links.import_links(Path(args[0]).read_text(),None)", path)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("110 ready · 1 duplicates · 2 rejected", p.stdout)
        self.assertIn("REALITY pqv", p.stdout)
        library = json.loads((self.dir / "pick-groups.json").read_text())
        self.assertEqual(library["links"]["France"], "Imported links / 🇫🇷")
        self.assertEqual(library["links"]["France (2)"], "Imported links / 🇪🇸")
        self.assertNotIn(long_link, (self.dir / "providers/links.txt").read_text())

        p = self.operation("links.import_links(Path(args[0]).read_text(),None)", path)
        self.assertEqual(p.returncode, 1)
        self.assertIn("0 ready · 111 duplicates · 2 rejected", p.stderr)

    def test_telegram_source_refreshes_real_pool_from_fixture(self):
        conf = self.dir / "config.yaml"
        previous = conf.read_text()
        pool = "Telegram test"
        provider = routing.pool_key(pool)
        uri = f"vless://fixture@127.0.0.1:{Panel.dead}"
        posts = self.dir / "telegram-posts.jsonl"
        worker = self.stub / "uv"

        def restore():
            conf.write_text(previous)
            self.api("/configs?force=true", "PUT", {"path": str(conf)})
            for path in (
                worker,
                posts,
                self.dir / "pick-telegram.json",
                self.dir / "providers" / f"{provider}.txt",
            ):
                path.unlink(missing_ok=True)

        self.addCleanup(restore)
        worker.write_text('#!/bin/sh\n[ "$5" = "--limit" ] && [ "$6" = "3" ] || exit 1\ncat "$TG_FIXTURE"\n')
        worker.chmod(0o755)
        with mock.patch.dict(self.env, {"HOME": str(self.dir), "TG_FIXTURE": str(posts)}):
            p = self.operation("pools.create_pool(*args)", pool)
            self.assertEqual(p.returncode, 0, p.stderr)
            p = self.operation(
                "telegram.save_telegram_source(args[0],telegram.telegram_settings('@ExampleChannel','off',3,0))",
                pool,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            p = self.run_pick("--telegram-refresh", "--due")
            self.assertEqual(p.returncode, 0, p.stderr)
            for i in range(2):
                posts.write_text(json.dumps({"text": "", "links": [f"{uri}?path={i}#Telegram{i}"]}) + "\n")
                p = self.operation("telegram.refresh_telegram_sources(*args)", pool)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(f"{i} replaced", p.stdout)
                record = self.api(f"/providers/proxies/{provider}")
                names = [node["name"] for node in record["proxies"]]
                self.assertEqual(len(names), 1)
                self.assertTrue(names[0].startswith(f"Telegram{i} · tg-"))
            if shutil.which("tmux"):
                self.select("PROXY", routing.pool_route(pool))
                picker = PickerSession(self, "tg-refresh", 104, 22)
                picker.wait_for("Configs · Telegram test")
                picker.wait_for("u refresh TG")
                posts.write_text(json.dumps({"text": "", "links": [f"{uri}?path=2#Telegram2"]}) + "\n")
                picker.send("u")
                picker.wait_for("Telegram2")
                picker.wait_for("Telegram1", present=False)
                picker.wait_for("Telegram refresh", present=False)
                picker.send("q")
                picker.assert_exited()

            # A second channel must never replace links managed by the first.
            old = [node["name"] for node in self.api(f"/providers/proxies/{provider}")["proxies"]]
            posts.write_text(json.dumps({"text": "", "links": [f"{uri}?path=3#Extra"]}) + "\n")
            p = self.operation(
                "telegram.save_telegram_source(args[0],telegram.telegram_settings('@extra','off',3,0),extra=True)\n"
                "key=next(k for k in telegram.telegram_sources() if k!=args[0])\n"
                "assert telegram.refresh_telegram_sources(args[0],only=key)==0",
                pool,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            loaded = [node["name"] for node in self.api(f"/providers/proxies/{provider}")["proxies"]]
            self.assertEqual(len(loaded), 2)
            self.assertIn(old[0], loaded)
            self.assertTrue(any(name.startswith("Extra · tg-") for name in loaded))

    def test_batch_subscription_uses_one_config_apply(self):
        path = self.dir / "subs.txt"
        conf = self.dir / "config.yaml"
        before = set(self.dir.glob("config.yaml.bak-*"))
        base = f"http://127.0.0.1:{self.web_port}"
        path.write_text(f"{base}/sub1?batch=1\n{base}/sub1?batch=1\n{base}/sub2?batch=1\n")
        p = self.operation(
            "subscriptions.import_subscriptions(Path(args[0]).read_text(),args[1])", path, "Paid"
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("2 ready · 1 duplicates", p.stdout)
        self.assertEqual(len(set(self.dir.glob("config.yaml.bak-*")) - before), 1)
        subs = json.loads((self.dir / "pick-groups.json").read_text())["subscriptions"]
        self.assertEqual(len(subs), 2)
        for name, group in subs.items():
            self.assertEqual(group, "Paid")
            self.assertIn(name, conf.read_text())
            self.addCleanup(self.operation, "subscriptions.remove_sub(*args)", name)

    def test_add_sub(self):
        url = f"http://127.0.0.1:{self.web_port}/sub2"
        p = self.operation("subscriptions.add_sub(*args)", url, "extra")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("extra: added", p.stdout)
        conf = (self.dir / "config.yaml").read_text()
        self.assertIn("# added by mihomo-tui", conf)
        self.assertIn("use: [demo, extra]", conf)
        self.assertTrue(list(self.dir.glob("config.yaml.bak-*")))
        nodes = self.api("/providers/proxies/extra").get("proxies") or []
        self.assertEqual(len(nodes), 2)
        p = self.operation("subscriptions.add_sub(*args)", url)
        self.assertEqual(p.returncode, 1)
        self.assertIn("already in the config", p.stderr)

    def test_delete_hand_link(self):
        dead = Panel.dead
        key = base64.urlsafe_b64encode(b"aes-128-gcm:x").decode().rstrip("=")
        for name in ("keepme", "delme"):
            self.assertEqual(
                self.operation("links.add_link(*args)", f"ss://{key}@127.0.0.1:{dead}#{name}").returncode, 0
            )
        p = self.operation("configs.delete_node(client.State.load(),*args)", "delme")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("deleted 'delme'", p.stdout)
        text = (self.dir / "providers/links.txt").read_text()
        self.assertNotIn("#delme", text)
        self.assertIn("#keepme", text)
        names = [n["name"] for n in self.api("/providers/proxies/links")["proxies"]]
        self.assertNotIn("delme", names)
        self.assertIn("keepme", names)

    def test_delete_yaml_node_and_refuse_subscription_node(self):
        p = self.operation("configs.delete_node(client.State.load(),*args)", "vps-ssh")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("vps-ssh", (self.dir / "providers/manual.yaml").read_text())
        self.assertNotIn("vps-ssh", [n["name"] for n in self.api("/providers/proxies/manual")["proxies"]])
        p = self.operation("configs.delete_node(client.State.load(),*args)", "🍯🇩🇪 Germany³")
        self.assertEqual(p.returncode, 1)
        self.assertIn("remove the subscription instead", p.stderr)

    def test_add_then_remove_sub(self):
        url = f"http://127.0.0.1:{self.web_port}/sub3"
        self.assertEqual(self.operation("subscriptions.add_sub(*args)", url, "extra3").returncode, 0)
        self.assertIn("extra3", self.api("/providers/proxies")["providers"])
        p = self.operation("subscriptions.remove_sub(*args)", "extra3")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("removed the subscription 'extra3'", p.stdout)
        self.assertNotIn("extra3", (self.dir / "config.yaml").read_text())
        self.assertNotIn("extra3", self.api("/providers/proxies")["providers"])

    def test_ipv6_toggle(self):
        conf = self.dir / "config.yaml"
        before = conf.read_text()
        self.addCleanup(conf.write_text, before)  # the test config has no dns block: ipv6 is the only change
        start = self.api("/configs")["ipv6"]
        for want in (not start, start):
            p = self.operation("network.set_ipv6()")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("IPv6 through the VPN" if want else "IPv6 around the VPN", p.stdout)
            self.assertEqual(self.api("/configs")["ipv6"], want)

    # ── VPN on/off (a fake systemctl: the real service is never touched) ────

    def fake_systemctl(self, state):
        """systemctl on PATH that keeps mihomo's state in a file and logs calls."""
        st, log = self.dir / "unit-state", self.dir / "systemctl.log"
        st.write_text(state)
        log.unlink(missing_ok=True)
        (self.stub / "systemctl").write_text(
            textwrap.dedent(f"""\
            #!/bin/sh
            echo "$@" >> {log}
            case "$*" in
              *is-active*) [ "$(cat {st})" = on ] ;;
              *start*) echo on > {st} ;;
              *stop*) echo off > {st} ;;
            esac
        """)
        )
        (self.stub / "systemctl").chmod(0o755)
        self.addCleanup((self.stub / "systemctl").unlink)
        return st, log

    def test_off_never_starts(self):
        st, log = self.fake_systemctl("on")
        p = self.run_pick("--off")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("VPN off", p.stdout)
        self.assertEqual(st.read_text().strip(), "off")
        self.assertIn("--no-ask-password stop mihomo", log.read_text())
        p = self.run_pick("--off")
        self.assertIn("already off", p.stdout)
        self.assertEqual(st.read_text().strip(), "off")
        self.assertNotIn("start", log.read_text())

    # ── the live terminal picker ──────────────────────────────────────────

    def live_env(self):
        run = self.dir / "run"
        run.mkdir(exist_ok=True)
        return {**self.env, "XDG_RUNTIME_DIR": str(run), "TERM": "xterm-256color",
                "MIHOMO_PICK_LIVE_EVERY": "0.3", "MIHOMO_PICK_LIVE_TIMEOUT": "300"}  # fmt: skip

    def checks(self, name="🍯🇩🇪 Germany³"):
        provs = self.api("/providers/proxies")["providers"].values()
        nodes = {n["name"]: n for p in provs for n in p["proxies"]}
        return [h["time"] for h in nodes[name].get("history") or []]

    @unittest.skipUnless(shutil.which("tmux"), "no tmux")
    def test_live_menu_tests_while_open_selects_and_stops(self):
        self.select("PROXY", "MAIN")
        picker = PickerSession(self, "live", 120, 30)
        picker.wait_for("Pools")
        picker.wait_for("Configs · Local")
        picker.send("h", "j", "l")
        picker.wait_for("Configs · Subscriptions")
        picker.wait_for("3 dead nodes")
        picker.wait_for("Germany³", present=False)
        first = self.checks()[-1:]
        picker.wait_until(lambda: len(self.checks()) >= 2 and self.checks()[-1:] != first)
        picker.send("/")
        picker.wait_for("Type to filter")
        picker.type_text("Germany")
        picker.wait_for("1 found")
        picker.wait_for("Germany³", cursor=True)
        picker.wait_for("dead nodes", present=False)
        picker.send("Enter")
        picker.assert_exited()
        self.assertEqual(self.now(), "🍯🇩🇪 Germany³")
        stopped = self.checks()
        time.sleep(1.2)
        self.assertEqual(self.checks(), stopped)
        self.assertEqual(list((self.dir / "run").iterdir()), [])

    @unittest.skipUnless(shutil.which("tmux"), "no tmux")
    def test_vim_marks_yank_and_keep_in_current_pool(self):
        conf = self.dir / "config.yaml"
        previous = conf.read_text()
        pool = "Visual fixture"
        provider = routing.pool_key(pool)
        path = self.dir / "providers" / f"{provider}.txt"
        clipboard = self.dir / "visual-clipboard"
        wl_copy = self.stub / "wl-copy"
        wl_copy.write_text('#!/bin/sh\ncat > "$MIHOMO_TEST_CLIPBOARD"\n')
        wl_copy.chmod(0o755)
        self.addCleanup(wl_copy.unlink, missing_ok=True)

        def restore():
            conf.write_text(previous)
            self.api("/configs?force=true", "PUT", {"path": str(conf)})
            self.api("/proxies/PROXY", "PUT", {"name": "MAIN"})
            path.unlink(missing_ok=True)
            clipboard.unlink(missing_ok=True)

        self.addCleanup(restore)
        p = self.operation("pools.create_pool(*args)", pool)
        self.assertEqual(p.returncode, 0, p.stderr)
        source = self.dir / "visual-links.txt"
        links = [
            f"vless://fixture-{idx}@127.0.0.1:{Panel.dead}#{name}%20example"
            for idx, name in enumerate(("Alexhost", "OldOne", "OldTwo", "TrashOne", "TrashTwo"))
        ]
        source.write_text("\n".join(links) + "\n")
        p = self.operation("links.import_links(Path(args[0]).read_text(),None,pool=args[1])", source, pool)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.select("PROXY", routing.pool_route(pool))
        picker = PickerSession(
            self,
            "visual",
            120,
            27,
            env={"MIHOMO_TEST_CLIPBOARD": str(clipboard)},
        )
        picker.wait_for("Configs · Visual fixture")
        picker.send("/")
        picker.wait_for("Type to filter")
        picker.type_text("example")
        picker.wait_for("5 found")
        picker.wait_for("Alexhost example", cursor=True)
        picker.send("Escape")
        picker.wait_for("Type to filter", present=False)
        picker.send("j")
        picker.wait_for("5 dead nodes", cursor=True)
        picker.send("Enter", "j")
        picker.wait_for("Alexhost example", cursor=True)
        picker.send("V")
        picker.wait_for("1 marked")
        picker.send("j")
        picker.wait_for("2 marked")
        picker.send("j")
        picker.wait_for("3 marked")
        picker.send("k")
        picker.wait_for("2 marked")
        picker.send("y")
        picker.wait_for("Copied 2")
        self.assertEqual(clipboard.read_text().splitlines(), links[:2])
        picker.send("Escape")
        picker.wait_for("2 marked", present=False)

        picker.send("G")
        picker.wait_for("TrashTwo example", cursor=True)
        picker.send("V", "k")
        picker.wait_for("2 marked")
        picker.send("d")
        picker.wait_for("Delete selected configs?")
        picker.send("y")
        picker.wait_for("Deleted 2")
        self.assertEqual(path.read_text().splitlines(), links[:3])
        picker.wait_for("2 marked", present=False)
        picker.send("g", "j", "j")
        picker.wait_for("Alexhost example", cursor=True)
        picker.send("v")
        picker.wait_for("1 marked")
        picker.send("D")
        picker.wait_for("Keep only marked configs?")
        picker.wait_for("[ Cancel ]")
        picker.send("Enter")
        picker.wait_for("Updating configs", present=False)
        picker.wait_for("Keep only marked configs?", present=False)
        self.assertEqual(path.read_text().splitlines(), links[:3])
        picker.send("D")
        picker.wait_for("Keep only marked configs?")
        picker.send("Tab")
        picker.wait_for("[ Delete ]")
        picker.send("Enter")
        picker.wait_until(lambda: path.read_text().splitlines() == links[:1], description="pool file update")
        picker.wait_for("Deleted 2")
        self.assertEqual(path.read_text().splitlines(), links[:1])
        self.assertTrue(self.api("/providers/proxies/demo").get("proxies"))
        picker.send("q")
        picker.assert_exited()

    @unittest.skipUnless(shutil.which("tmux"), "no tmux")
    def test_live_vim_navigation_search_and_pool_shortcut(self):
        conf = self.dir / "config.yaml"
        previous = conf.read_text()

        def restore():
            conf.write_text(previous)
            self.api("/configs?force=true", "PUT", {"path": str(conf)})
            self.api("/proxies/PROXY", "PUT", {"name": "MAIN"})
            (self.dir / "providers" / f"{routing.pool_key('Travel')}.txt").unlink(missing_ok=True)

        self.addCleanup(restore)
        for name in ("Office", "Travel"):
            p = self.operation("pools.create_pool(*args)", name)
            self.assertEqual(p.returncode, 0, p.stderr)
        link = self.dir / "travel-fixture.txt"
        link.write_text(f"vless://fixture@127.0.0.1:{Panel.dead}#TravelFixture\n")
        p = self.operation("links.import_links(Path(args[0]).read_text(),None,pool=args[1])", link, "Travel")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.api("/proxies/PROXY", "PUT", {"name": "MAIN"})
        picker = PickerSession(self, "split", 88, 20, env={"MIHOMO_PICK_LIVE_EVERY": "2"})
        picker.wait_for("Configs · Local")
        picker.wait_for("Subscriptions")
        picker.wait_for("empty")
        picker.send("f")
        picker.wait_for("Fallback order")
        picker.wait_for("1.  Local")
        picker.wait_for("2.  Subscriptions")
        picker.send("space", "G", "K", "K", "space")
        picker.wait_for("1.  Travel")
        picker.wait_for("2.  Subscriptions")
        picker.send("Enter")
        picker.wait_for("Save fallback order?")
        picker.send("y")
        expected = [routing.pool_auto_route("Travel"), "AUTO"]

        def order():
            return self.api("/proxies")["proxies"]["MAIN"]["all"]

        picker.wait_until(lambda: order() == expected, description="saved fallback order")
        picker.wait_for("Saving fallback order", present=False)
        self.assertEqual(order(), expected)

        picker.send("Tab")
        picker.wait_for("Configs · Local")
        picker.send("j")
        picker.wait_for("Configs · Subscriptions")
        picker.send("j")
        picker.wait_for("▌  Office")
        picker.wait_for("No configs in this pool")
        picker.send("j")
        picker.wait_for("Travel", cursor=True)
        picker.wait_for("Configs · Travel")
        picker.wait_for("fastest in this pool")
        picker.wait_for("TravelFixture")
        picker.send("k")
        picker.wait_for("▌  Office")
        picker.wait_for("No configs in this pool")
        picker.send("l")
        picker.wait_for("▌  Office", present=False)
        picker.send("h", "j")
        picker.wait_for("Travel", cursor=True)
        picker.send("/")
        picker.wait_for("Type to filter")
        picker.type_text("hkjl/q")
        picker.wait_for("hkjl/q")
        picker.wait_for("0 found")
        picker.send("Escape")
        picker.wait_for("hkjl/q", present=False)
        picker.send("h")
        picker.wait_for("Travel", cursor=True)
        picker.send(":")
        picker.wait_for("Action palette")
        picker.wait_for("filter actions…")
        picker.send("Escape")
        picker.wait_for("Action palette", present=False)
        picker.send("p")
        picker.wait_for("Pool · Travel")
        picker.wait_for("Sources")
        picker.send("Tab")
        picker.wait_for("Clear pool")
        picker.wait_for("Link Telegram")
        picker.send("space")
        picker.wait_for("Disable pool?")
        picker.send("Escape")
        picker.wait_for("Disable pool?", present=False)
        picker.wait_for("Pool · Travel", present=False)
        picker.send("e")
        picker.wait_for("Telegram · Travel")
        picker.send("Escape")
        picker.wait_for("Telegram · Travel", present=False)
        picker.send("n")
        picker.wait_for("New pool")
        picker.send("Escape")
        picker.wait_for("New pool", present=False)
        picker.wait_for("Travel", cursor=True)
        picker.send("Enter")
        picker.assert_exited()
        route = routing.pool_route("Travel")
        self.assertEqual(self.now(), route)
        travel = self.api("/proxies")["proxies"][route]
        self.assertEqual(travel["now"], routing.pool_auto_route("Travel"))

        manual = PickerSession(self, "manual", 88, 20)
        manual.wait_for("Configs · Travel")
        manual.wait_for("fastest in this pool", cursor=True)
        manual.send("j")
        manual.wait_for("TravelFixture", cursor=True)
        manual.send("Enter")
        manual.assert_exited()
        travel = self.api("/proxies")["proxies"][route]
        self.assertEqual(travel["now"], "TravelFixture")
        undo = PickerSession(self, "undo", 88, 20)
        undo.wait_for("Configs · Travel")
        undo.send("z")
        undo.assert_exited()
        self.assertEqual(self.api("/proxies")["proxies"][route]["now"], routing.pool_auto_route("Travel"))
        self.assertEqual(self.now(), route)
        self.assertEqual(list((self.dir / "run").iterdir()), [])

    @unittest.skipUnless(shutil.which("tmux"), "no tmux")
    def test_live_space_disables_and_enables_pool(self):
        pool = "Weekend"
        route, provider = routing.pool_route(pool), routing.pool_key(pool)
        conf = self.dir / "config.yaml"
        previous = conf.read_text()
        provider_file = self.dir / "providers" / f"{provider}.txt"

        def restore():
            conf.write_text(previous)
            self.api("/configs?force=true", "PUT", {"path": str(conf)})
            self.api("/proxies/PROXY", "PUT", {"name": "MAIN"})
            provider_file.unlink(missing_ok=True)

        self.addCleanup(restore)
        p = self.operation("pools.create_pool(*args)", pool)
        self.assertEqual(p.returncode, 0, p.stderr)
        fixture = self.dir / "weekend-fixture.txt"
        fixture.write_text(f"vless://fixture@127.0.0.1:{Panel.dead}#WeekendFixture\n")
        p = self.operation("links.import_links(Path(args[0]).read_text(),None,pool=args[1])", fixture, pool)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.select("PROXY", route)

        picker = PickerSession(self, "visibility", 100, 20)
        picker.wait_for("WeekendFixture")
        picker.send("h", "space")
        picker.wait_for("Disable pool?")
        picker.send("y")
        picker.wait_for("Disabled Weekend")
        picker.wait_for("▌○ Weekend")
        picker.wait_for("Weekend is disabled")
        groups = self.api("/proxies")["proxies"]
        self.assertNotIn(route, groups["PROXY"]["all"])
        self.assertIn("WeekendFixture", groups[route]["all"])
        self.assertEqual(provider_file.read_text(), fixture.read_text())

        picker.send("space")
        picker.wait_for("Enable pool?")
        picker.send("Tab", "Enter")
        picker.wait_for("Enabled Weekend")
        picker.wait_for("WeekendFixture")
        groups = self.api("/proxies")["proxies"]
        self.assertIn(route, groups["PROXY"]["all"])
        self.assertIn("WeekendFixture", groups[route]["all"])
        self.assertEqual(provider_file.read_text(), fixture.read_text())
        picker.send("Enter")
        picker.assert_exited()
        self.assertEqual(self.now(), route)
        self.assertEqual(list((self.dir / "run").iterdir()), [])

    def test_window_opens_kitty_and_closes_the_open_one(self):
        env = self.live_env()
        log = self.dir / "kitty.log"
        (self.stub / "kitty").write_text(f'#!/bin/sh\necho "$@" > {log}\n')
        (self.stub / "uwsm-app").write_text('#!/bin/sh\nshift\nexec "$@"\n')
        for f in ("kitty", "uwsm-app"):
            (self.stub / f).chmod(0o755)
            self.addCleanup((self.stub / f).unlink)
        pidfile = self.dir / "run/mihomo-tui.window.pid"
        pidfile.unlink(missing_ok=True)
        p = subprocess.run([*CLI, "--window"], env=env, timeout=10, check=False)
        self.assertEqual(p.returncode, 0)
        self.assertIn("--class mihomo-tui", log.read_text())
        self.assertTrue(log.read_text().rstrip().endswith("-m mihomo_tui --picker"))
        with mock.patch.object(app, "Path") as path, mock.patch.object(os, "kill") as kill:
            path.return_value.read_text.return_value = "1234"
            path.return_value.read_bytes.return_value = b"python\0" + b"mihomo_tui" + b"\0--picker\0"
            self.assertTrue(app.close_window())
            kill.assert_called_once()
            path.return_value.read_bytes.return_value = b"python\0unrelated-process\0"
            self.assertFalse(app.close_window())
            kill.assert_called_once()

    @unittest.skipUnless(shutil.which("tmux"), "no tmux")
    def test_second_shortcut_closes_real_picker(self):
        picker = PickerSession(self, "window", 100, 22, window=True)
        picker.wait_for("Configs")
        env = self.live_env()
        pidfile = Path(env["XDG_RUNTIME_DIR"]) / "mihomo-tui.window.pid"
        self.assertTrue(pidfile.is_file())
        # Leave no path to a real terminal if the PID check regresses.
        env["PATH"] = str(self.stub)
        result = subprocess.run([*CLI, "--window"], env=env, timeout=5, check=False)
        self.assertEqual(result.returncode, 0)
        picker.assert_exited()
        self.assertFalse(pidfile.exists())

    def test_star_and_clear_pool_preserves_starred_configs(self):
        pool = "StarPool"
        route, provider = routing.pool_route(pool), routing.pool_key(pool)
        conf = self.dir / "config.yaml"
        previous = conf.read_text()
        stars_file = self.dir / "pick-stars.json"

        def restore():
            conf.write_text(previous)
            self.api("/configs?force=true", "PUT", {"path": str(conf)})
            self.api("/proxies/PROXY", "PUT", {"name": "MAIN"})
            for path in (self.dir / "providers").glob(f"{provider}*.txt"):
                path.unlink(missing_ok=True)
            stars_file.unlink(missing_ok=True)
            stars_file.with_suffix(".lock").unlink(missing_ok=True)

        self.addCleanup(restore)
        self.assertEqual(self.operation("pools.create_pool(*args)", pool).returncode, 0)
        fixture = self.dir / "star-fixture.txt"
        fixture.write_text(
            f"vless://keep@127.0.0.1:{Panel.dead}#StarKeep\nvless://drop@127.0.0.1:{Panel.dead}#StarDrop\n"
        )
        self.assertEqual(
            self.operation(
                "links.import_links(Path(args[0]).read_text(),None,pool=args[1])", fixture, pool
            ).returncode,
            0,
        )

        p = self.operation("storage.toggle_stars(['StarKeep'])")
        self.assertEqual(p.returncode, 0, p.stderr)
        # Select the unstarred node in the pool, then clear the pool: StarKeep must survive.
        self.select(route, "StarDrop")
        self.select("PROXY", route)
        p = self.operation("pools.clear_pool(args[0])", pool)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("kept 1 starred config", p.stdout)

        groups = self.api("/proxies")["proxies"]
        self.assertIn("StarKeep", groups[route]["all"])
        self.assertNotIn("StarDrop", groups[route]["all"])
        self.assertEqual(groups[route]["now"], routing.pool_auto_route(pool))
        self.assertEqual(self.now(), route)


class TestGeminiCheck(unittest.TestCase):
    def test_parse_gemini_response_verdicts(self):
        ok_de = gemini.parse_gemini_response(
            200, {}, '{"vXmutd":"%.@.\\"DE\\",\\"ZZ\\"]"} ,2,1,200,"DEU"', now=100.0
        )
        self.assertEqual((ok_de.status, ok_de.country), ("ok", "DE"))

        ok_hk = gemini.parse_gemini_response(
            200, {}, '{"vXmutd":"%.@.\\"HK\\",\\"ZZ\\"]"} ,2,1,200,"HKG"', now=100.0
        )
        self.assertEqual((ok_hk.status, ok_hk.country), ("ok", "HK"))

        geo_ru = gemini.parse_gemini_response(
            200, {}, '{"vXmutd":"%.@.\\"RU\\",\\"ZZ\\"]"} ,2,1,200,"RUS"', now=100.0
        )
        self.assertEqual((geo_ru.status, geo_ru.country), ("geo", "RU"))

        geo_ir = gemini.parse_gemini_response(200, {}, ',2,1,200,"IRN"', now=100.0)
        self.assertEqual((geo_ir.status, geo_ir.country), ("geo", "IR"))

        geo_cn = gemini.parse_gemini_response(200, {}, '{"vXmutd":"%.@.\\"CN\\",\\"ZZ\\"]"}', now=100.0)
        self.assertEqual((geo_cn.status, geo_cn.country), ("geo", "CN"))

        geo_text = gemini.parse_gemini_response(
            200, {}, "<p>Gemini isn’t currently supported in your country. Stay tuned!</p>", now=100.0
        )
        self.assertEqual(geo_text.status, "geo")

        unk_zz = gemini.parse_gemini_response(200, {}, '{"vXmutd":"%.@.\\"ZZ\\",\\"ZZ\\"]"}', now=100.0)
        self.assertEqual(unk_zz.status, "unknown")

        unk_empty = gemini.parse_gemini_response(200, {}, "<html>ok</html>", now=100.0)
        self.assertEqual(unk_empty.status, "unknown")

        sorry = gemini.parse_gemini_response(
            302, {"Location": "https://www.google.com/sorry/index?continue=https://gemini.google.com/"}, ""
        )
        self.assertEqual(sorry.status, "sorry")

        consent = gemini.parse_gemini_response(
            302, {"Location": "https://consent.google.com/m?continue=https://gemini.google.com/"}, ""
        )
        self.assertEqual(consent.status, "unknown")

        blocked = gemini.parse_gemini_response(403, {}, "Forbidden")
        self.assertEqual((blocked.status, blocked.detail), ("blocked", "HTTP 403"))

    def test_parse_youtube_geo_catches_poisoned_ips_without_false_positives(self):
        de_ok = gemini.GeminiResult("ok", "DE", "Google sees DE", 100.0)
        us_ok = gemini.GeminiResult("ok", "US", "Google sees US", 100.0)
        tr_ok = gemini.GeminiResult("ok", "TR", "Google sees TR", 100.0)
        al_ok = gemini.GeminiResult("ok", "AL", "Google sees AL", 100.0)

        clean_de = gemini.parse_youtube_geo(
            200, '{"INNERTUBE_CONTEXT_GL":"DE","countryCode":"DE"} YouTube Premium', de_ok
        )
        self.assertEqual((clean_de.status, clean_de.country), ("ok", "DE"))

        clean_us = gemini.parse_youtube_geo(200, '{"INNERTUBE_CONTEXT_GL":"US"} YouTube Premium', us_ok)
        self.assertEqual((clean_us.status, clean_us.country), ("ok", "US"))

        # Turkay¹ real-world case: Gemini signed-out says TR, YouTube says not available with no countryCode.
        poison_tr = gemini.parse_youtube_geo(
            200, '{"INNERTUBE_CONTEXT_GL":"US"} YouTube Premium is not available in your country', tr_ok
        )
        self.assertEqual((poison_tr.status, poison_tr.country), ("poison", "TR"))
        self.assertEqual(gemini.gemini_badge(poison_tr), ("✗ TR*", "bad"))
        self.assertLessEqual(display.width(gemini.gemini_badge(poison_tr)[0]), 5)

        # Clean Albania genuinely lacks YouTube Premium, so it must not be falsely flagged as poisoned.
        clean_al = gemini.parse_youtube_geo(
            200, '{"INNERTUBE_CONTEXT_GL":"US"} YouTube Premium is not available in your country', al_ok
        )
        self.assertEqual((clean_al.status, clean_al.country), ("ok", "AL"))

        # Direct blocked consumer GeoIP country is caught as geo.
        blocked_ru = gemini.parse_youtube_geo(200, '{"INNERTUBE_CONTEXT_GL":"RU","countryCode":"RU"}', de_ok)
        self.assertEqual((blocked_ru.status, blocked_ru.country), ("geo", "RU"))

    def test_gemini_badges_and_cache_roundtrip(self):
        now = time.time()
        cases = [
            (gemini.GeminiResult("ok", "DE", "Google sees DE", now), "✓ DE", "ok"),
            (gemini.GeminiResult("ok", "DE", "Google sees DE", now - 7200), "✓ DE", "bar"),
            (gemini.GeminiResult("poison", "TR", "Google GeoIP poisoned", now), "✗ TR*", "bad"),
            (gemini.GeminiResult("geo", "RU", "Google sees RU (unsupported)", now), "✗ RU", "bad"),
            (gemini.GeminiResult("sorry", "", "Google /sorry challenge", now), "sorry", "warn"),
            (gemini.GeminiResult("blocked", "", "HTTP 403", now), "403", "bad"),
            (gemini.GeminiResult("unknown", "", "no marker", now), "?", "muted"),
            (gemini.GeminiResult("error", "", "timeout", now), "err", "muted"),
        ]
        for res, expected_text, expected_role in cases:
            text, role = gemini.gemini_badge(res)
            self.assertEqual((text, role), (expected_text, expected_role))
            self.assertLessEqual(display.width(text), 5)
        self.assertEqual(gemini.gemini_badge(None, pending=True), ("…", "accent"))

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "pick-gemini.json"
            with mock.patch.object(settings, "GEMINI_CACHE", cache):
                self.assertEqual(gemini.load_gemini_cache(), {})
                saved = gemini.save_gemini_cache(
                    {
                        "n1": gemini.GeminiResult("ok", "DE", "Google sees DE", now),
                        "old": gemini.GeminiResult("geo", "RU", "old", now - 8 * 86400),
                    },
                    valid_names={"n1", "old"},
                )
                self.assertEqual(set(saved), {"n1"})
                loaded = gemini.load_gemini_cache()
                self.assertEqual(loaded["n1"].status, "ok")
                self.assertEqual(loaded["n1"].country, "DE")

    def test_admin_read_provider_security(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provs = root / "providers"
            provs.mkdir()
            (provs / "demo2.yaml").write_text("proxies:\n  - {name: DE, type: direct}\n")
            (root / "secret.txt").write_text("top-secret")
            conf = root / "config.yaml"
            conf.write_text(
                "proxy-providers:\n"
                "  demo2:\n"
                "    type: http\n"
                "    path: ./providers/demo2.yaml\n"
                "  evil:\n"
                "    type: file\n"
                "    path: ./secret.txt\n"
            )
            files = {"config": conf, "links": provs / "links.txt", "nodes": provs / "nodes.yaml"}
            content = helper.admin_action({"action": "read-provider", "provider": "demo2"}, files)
            self.assertIn("name: DE", content)
            with self.assertRaises(ValueError):
                helper.admin_action({"action": "read-provider", "provider": "evil"}, files)
            with self.assertRaises(ValueError):
                helper.admin_action({"action": "read-provider", "provider": "missing"}, files)

    def test_tui_gemini_badges_filter_mark_and_alignment(self):
        st = state(
            {
                "🇩🇪 Clean": [entry(90)],
                "🇫🇮 Poisoned": [entry(110)],
                "🇸🇪 Sorry": [entry(140)],
            }
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(settings, "GEMINI_CACHE", Path(tmp) / "pick-gemini.json"),
        ):
            menu = Menu(None, window=False)
            menu.worker.background = mock.Mock()
            menu.update(Snapshot(st, True, {}, "test"), False)
            now = time.time()
            menu.gemini = {
                "🇩🇪 Clean": gemini.GeminiResult("ok", "DE", "Google sees DE", now),
                "🇫🇮 Poisoned": gemini.GeminiResult("geo", "RU", "Google sees RU (unsupported)", now),
                "🇸🇪 Sorry": gemini.GeminiResult("sorry", "", "Google /sorry challenge", now),
            }
            menu.rebuild()
            self.assertTrue(menu.has_gemini_column())

            # Straight-aligned frames across terminal widths with GEM column visible
            for cols in (80, 100, 120):
                frame, _ = Renderer(menu, cols, 22).render()
                self.assertEqual(len(frame), 22)
                for row in frame:
                    self.assertEqual(cells(row), cols)
                text = "\n".join("".join(span.text for span in row) for row in frame)
                self.assertIn("GEM", text)
                self.assertIn("✓ DE", text)
                self.assertIn("✗ RU", text)
                self.assertIn("sorry", text)
                self.assertIn("Gemini", text)

            # Search matches Gemini status
            menu.query = "sorry"
            menu.rebuild()
            visible_ids = [item.id for item in menu.right.items if item.kind == "node"]
            self.assertEqual(visible_ids, ["🇸🇪 Sorry"])
            menu.clear_search()

            # C toggles Gemini-only filter, Esc clears it
            menu.key("C")
            self.assertTrue(menu.gemini_only)
            visible_ids = [item.id for item in menu.right.items if item.kind == "node"]
            self.assertEqual(visible_ids, ["🇩🇪 Clean"])
            frame, _ = Renderer(menu, 100, 22).render()
            text = "\n".join("".join(span.text for span in row) for row in frame)
            self.assertIn("Gemini only", text)

            menu.key("esc")
            self.assertFalse(menu.gemini_only)
            self.assertEqual(len([i for i in menu.right.items if i.kind == "node"]), 3)

            # Mark Gemini ok action marks only passing nodes
            menu.dispatch("mark-gemini")
            self.assertEqual(menu.marked, {"🇩🇪 Clean"})

            # Check Gemini live event updates
            menu.marked.clear()
            cancel = menu.gemini_cancel = threading.Event()
            menu.gemini_pending = {"🇩🇪 Clean"}
            menu.gemini_progress = (0, 1)
            menu.worker.events.put(
                ("gemini-one", cancel, "🇩🇪 Clean", gemini.GeminiResult("ok", "NL", "Google sees NL", now))
            )
            menu.worker.events.put(
                (
                    "gemini-done",
                    cancel,
                    {"🇩🇪 Clean": gemini.GeminiResult("ok", "NL", "Google sees NL", now)},
                    "",
                )
            )
            menu.events()
            self.assertEqual(menu.gemini_pending, set())
            self.assertEqual(menu.gemini["🇩🇪 Clean"].country, "NL")
            self.assertIn("1/1 working", menu.toast[0])

    @unittest.skipUnless(shutil.which("mihomo"), "no mihomo binary")
    def test_check_gemini_nodes_with_throwaway_mihomo(self):
        # Local HTTP mock proxy servers that answer Mihomo's proxied CONNECT by path.
        def make_server(routes):
            def build_resp(status_code, headers, body_bytes):
                reason = {200: "OK", 302: "Found", 403: "Forbidden"}.get(status_code, "OK")
                hdr_lines = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                return (
                    f"HTTP/1.1 {status_code} {reason}\r\n"
                    f"{hdr_lines}"
                    f"Content-Length: {len(body_bytes)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode() + body_bytes

            canned = {path: build_resp(*spec) for path, spec in routes.items()}
            default_resp = next(iter(canned.values()))

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_CONNECT(self):
                    self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    self.wfile.flush()
                    buf = b""
                    while b"\r\n\r\n" not in buf and len(buf) < 65536:
                        chunk = self.connection.recv(4096)
                        if not chunk:
                            break
                        buf += chunk
                    first = buf.split(b"\r\n", 1)[0].decode(errors="replace").split(" ")
                    req_path = first[1] if len(first) > 1 else "/"
                    self.connection.sendall(canned.get(req_path, default_resp))

                def do_GET(self):
                    self.connection.sendall(canned.get(self.path, default_resp))

                def log_message(self, *_args):
                    pass

            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(srv.shutdown)
            self.addCleanup(srv.server_close)
            return srv.server_address[1]

        p_ok = make_server(
            {
                "/gemini": (200, {}, b'{"vXmutd":"%.@.\\"DE\\",\\"ZZ\\"]"} ,2,1,200,"DEU"'),
                "/yt": (200, {}, b'{"INNERTUBE_CONTEXT_GL":"DE","countryCode":"DE"} YouTube Premium'),
            }
        )
        p_poison = make_server(
            {
                "/gemini": (200, {}, b'{"vXmutd":"%.@.\\"TR\\",\\"ZZ\\"]"} ,2,1,200,"TUR"'),
                "/yt": (
                    200,
                    {},
                    b'{"INNERTUBE_CONTEXT_GL":"US"} YouTube Premium is not available in your country',
                ),
            }
        )
        p_geo = make_server(
            {
                "/gemini": (200, {}, b'{"vXmutd":"%.@.\\"RU\\",\\"ZZ\\"]"} ,2,1,200,"RUS"'),
            }
        )
        p_sorry = make_server(
            {
                "/gemini": (
                    302,
                    {"Location": "https://www.google.com/sorry/index?continue=https://gemini.google.com/"},
                    b"",
                ),
            }
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provs = root / "providers"
            provs.mkdir()
            nodes_yaml = provs / "nodes.yaml"
            nodes_yaml.write_text(
                "proxies:\n"
                f"  - {{name: DE-ok, type: http, server: 127.0.0.1, port: {p_ok}}}\n"
                f"  - {{name: TR-poison, type: http, server: 127.0.0.1, port: {p_poison}}}\n"
                f"  - {{name: FI-ru, type: http, server: 127.0.0.1, port: {p_geo}}}\n"
                f"  - {{name: DE-sorry, type: http, server: 127.0.0.1, port: {p_sorry}}}\n"
            )
            conf = root / "config.yaml"
            conf.write_text("proxy-providers:\n  manual:\n    type: file\n    path: ./providers/nodes.yaml\n")
            names = ("DE-ok", "TR-poison", "FI-ru", "DE-sorry")
            proxies = {
                "PROXY": {"type": "Selector", "now": "MAIN", "all": ["MAIN", *names]},
                "MAIN": {"type": "Fallback", "now": "DE-ok", "all": ["DE-ok"]},
            }
            providers = {
                "manual": {
                    "vehicleType": "File",
                    "proxies": [
                        {"name": n, "type": "Http", "provider-name": "manual", "history": [entry(50)]}
                        for n in names
                    ],
                }
            }
            st = client.State({"proxies": proxies}, {"providers": providers})
            cache = root / "pick-gemini.json"
            seen = []
            with (
                mock.patch.object(settings, "CONF", conf),
                mock.patch.object(settings, "NODES", nodes_yaml),
                mock.patch.object(settings, "GEMINI_CACHE", cache),
                mock.patch.object(settings, "GEMINI_URL", "http://127.0.0.1:9/gemini"),
                mock.patch.object(settings, "GEMINI_YT_URL", "http://127.0.0.1:9/yt"),
                mock.patch.object(settings, "TEST_INSTANCE", True),
            ):
                results = gemini.check_gemini_nodes(
                    st,
                    list(names),
                    on_result=lambda name, res: seen.append((name, res.status)),
                    timeout=5,
                    workers=4,
                )
            self.assertEqual(len(seen), 4)
            self.assertEqual((results["DE-ok"].status, results["DE-ok"].country), ("ok", "DE"))
            self.assertEqual((results["TR-poison"].status, results["TR-poison"].country), ("poison", "TR"))
            self.assertEqual((results["FI-ru"].status, results["FI-ru"].country), ("geo", "RU"))
            self.assertEqual(results["DE-sorry"].status, "sorry")
            self.assertTrue(cache.exists())


class TestStars(unittest.TestCase):
    def test_persistence_toggle_forget_and_corrupt_handling(self):
        with tempfile.TemporaryDirectory() as tmp:
            stars = Path(tmp) / "pick-stars.json"
            with mock.patch.object(settings, "STARS", stars):
                self.assertEqual(storage.load_stars(), set())

                self.assertFalse(stars.exists())

                starred, current = storage.toggle_stars(["A"])
                self.assertTrue(starred)
                self.assertEqual(current, {"A"})
                # Mixed batch (one starred, one unstarred) stars all
                starred, current = storage.toggle_stars(["A", "B"])
                self.assertTrue(starred)
                self.assertEqual(current, {"A", "B"})
                # All-starred batch unstars all
                starred, current = storage.toggle_stars(["A", "B"])
                self.assertFalse(starred)
                self.assertEqual(current, set())

                storage.toggle_stars(list({"A", "C"}))
                storage.toggle_stars(["A"])
                self.assertEqual(storage.load_stars(), {"C"})

                stars.write_text("{corrupt")
                self.assertEqual(storage.load_stars(strict=False), set())
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(common.Fail):
                    storage.load_stars(strict=True)

    def test_telegram_refresh_keeps_starred_dead_and_slow_without_consuming_keep(self):
        pool = "Telegram"
        provider = routing.pool_key(pool)
        prefix = f" · tg-{provider[-16:]}-"
        fast, medium, star_dead, star_slow, drop_dead = (
            f"{name}{prefix}{i:012x}"
            for i, name in enumerate(("Fast", "Medium", "StarDead", "StarSlow", "DropDead"))
        )
        records = [
            {"name": name, "history": [entry(delay)]}
            for name, delay in ((fast, 40), (medium, 120), (star_dead, 0), (star_slow, 900), (drop_dead, 0))
        ]
        fixture = state({})
        fixture.providers[provider] = {"proxies": records}
        uri = "vless://fixture@127.0.0.1:1234"
        current = (
            "\n".join(
                link_ops.rename_link(f"{uri}?path={i}", n)
                for i, n in enumerate((fast, medium, star_dead, star_slow, drop_dead))
            )
            + "\n"
        )
        incoming = f"{uri}?path=new#Fresh\n{uri}?path=3#StarSlowAgain"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "links.txt"
            path.write_text(current)
            stars = Path(directory) / "pick-stars.json"

            def provider_api(endpoint, method="GET", **kwargs):
                if method == "PUT":
                    return 204, {}
                names = [{"name": routing.link_name(line)} for line in path.read_text().splitlines()]
                return 200, {"proxies": names}

            with (
                mock.patch.object(settings, "LIBRARY", path.with_suffix(".json")),
                mock.patch.object(settings, "STARS", stars),
                mock.patch.object(settings, "TEST_INSTANCE", True),
                mock.patch.object(client.State, "load", return_value=fixture),
                mock.patch.object(pools, "pool_target", return_value=(provider, path)),
                mock.patch.object(link_ops, "parse_links", return_value=[("Fresh", "Vless")]),
                mock.patch.object(storage, "replace_managed_file", side_effect=Path.write_text),
                mock.patch.object(client, "api", side_effect=provider_api),
            ):
                storage.toggle_stars(list({star_dead, star_slow}))
                # keep=1: Fast uses the 1 keep slot; StarDead is kept extra; StarSlow matched incoming!
                report = telegram.replace_telegram_links(pool, incoming, 1)
                self.assertIn("2 from Telegram · 2 older kept (1 starred) · 2 replaced", report)
                names = [routing.link_name(line) for line in path.read_text().splitlines()]
                self.assertIn(fast, names)
                self.assertIn(star_dead, names)
                self.assertIn(star_slow, names)
                self.assertNotIn(medium, names)
                self.assertNotIn(drop_dead, names)

                # Even with keep=0 and neither starred node in incoming, both starred survive!
                report2 = telegram.replace_telegram_links(pool, f"{uri}?path=other#Other", 0)
                self.assertIn("1 from Telegram · 2 older kept (2 starred)", report2)
                names2 = [routing.link_name(line) for line in path.read_text().splitlines()]
                self.assertIn(star_dead, names2)
                self.assertIn(star_slow, names2)

    def test_keep_marked_protects_starred_and_explicit_delete_clears_star(self):
        fixture = state({})
        fixture.proxies["HAND"]["all"] = ["Marked", "Starred", "Unstarred"]
        fixture.providers["links"] = {
            "vehicleType": "File",
            "proxies": [
                {"name": n, "provider-name": "links", "history": [entry(50)]}
                for n in ("Marked", "Starred", "Unstarred")
            ],
        }
        fixture.nodes.update({n["name"]: n for n in fixture.providers["links"]["proxies"]})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            links = path / "links.txt"
            links.write_text(
                "ss://a@127.0.0.1:1#Marked\nss://b@127.0.0.1:2#Starred\nss://c@127.0.0.1:3#Unstarred\n"
            )
            stars = path / "pick-stars.json"
            prompts = []

            def fake_confirm(question, detail, yes):
                prompts.append((question, detail))
                return True

            after_keep = state({})
            after_keep.providers["links"] = {
                "vehicleType": "File",
                "proxies": [
                    {"name": "Marked", "provider-name": "links"},
                    {"name": "Starred", "provider-name": "links"},
                ],
            }
            after_keep.nodes.update({n["name"]: n for n in after_keep.providers["links"]["proxies"]})
            after_del = state({})
            after_del.providers["links"] = {
                "vehicleType": "File",
                "proxies": [{"name": "Marked", "provider-name": "links"}],
            }
            after_del.nodes.update({n["name"]: n for n in after_del.providers["links"]["proxies"]})
            with (
                mock.patch.multiple(
                    settings,
                    LIBRARY=path / "state.json",
                    STARS=stars,
                    LINKS=links,
                    NODES=path / "nodes.yaml",
                    CONF=path / "config.yaml",
                    TEST_INSTANCE=True,
                ),
                mock.patch.object(storage, "replace_managed_file", side_effect=Path.write_text),
                mock.patch.object(client, "api", return_value=(204, None)),
                mock.patch.object(
                    client.State, "load", side_effect=[fixture, after_keep, after_keep, after_del]
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                storage.toggle_stars(list({"Starred"}))
                self.assertTrue(
                    configs.delete_configs(["Marked"], "HAND", keep=True, confirm_delete=fake_confirm)
                )
                self.assertIn("Also keeping 1 starred config(s).", prompts[0][1])
                remaining = [routing.link_name(line) for line in links.read_text().splitlines()]
                self.assertEqual(remaining, ["Marked", "Starred"])
                self.assertEqual(storage.load_stars(), {"Starred"})

                # Explicit delete warns and unstars on deletion
                self.assertTrue(
                    configs.delete_configs(["Starred"], "HAND", keep=False, confirm_delete=fake_confirm)
                )
                self.assertIn("Includes 1 starred config(s)", prompts[1][1])
                self.assertEqual(
                    [routing.link_name(line) for line in links.read_text().splitlines()], ["Marked"]
                )
                self.assertEqual(storage.load_stars(), set())

    def test_tui_star_sorting_unfolding_search_details_and_alignment(self):
        st = state(
            {
                "🇩🇪 Fast": [entry(60)],
                "🇫🇷 Dead1": [entry(0)],
                "🇺🇸 Dead2": [entry(0)],
                "🇯🇵 Dead3": [entry(0)],
                "🇬🇧 Dead4": [entry(0)],
            },
            now="🇩🇪 Fast",
        )
        with tempfile.TemporaryDirectory() as tmp:
            stars = Path(tmp) / "pick-stars.json"
            with mock.patch.multiple(settings, STARS=stars, GEMINI_CACHE=Path(tmp) / "pick-gemini.json"):
                menu = Menu(None, window=False)
                menu.worker.background = mock.Mock()
                menu.update(Snapshot(st, True, {}, "test"), False)

                # Initially 4 dead nodes fold into a single fold row
                self.assertTrue(any(i.kind == "fold" and i.count == 4 for i in menu.right.items))

                # Expand fold, highlight Dead2, press b -> jumps to top under ★ Starred and never folds!
                fold_item = next(i for i in menu.right.items if i.kind == "fold")
                menu.right.replace(menu.right.items, fold_item.id)
                menu.key("enter")
                menu.right.replace(menu.right.items, "🇺🇸 Dead2")
                menu.key("b")
                self.assertEqual(menu.stars, {"🇺🇸 Dead2"})
                self.assertEqual(menu.right.item.id, "🇺🇸 Dead2")

                # Re-sort (like pressing r): Dead2 STILL stays on top above Fast!
                menu.update(Snapshot(st, True, {}, "test"), True)
                node_ids = [i.id for i in menu.right.items if i.kind == "node"]
                self.assertEqual(node_ids[0], "🇺🇸 Dead2")
                # Remaining 3 dead nodes still fold, while Dead2 stays unfolded
                self.assertTrue(any(i.kind == "fold" and i.count == 3 for i in menu.right.items))
                self.assertTrue(any(i.kind == "section" and "★ Starred" in i.label for i in menu.right.items))

                # Search by "star" AND by real provider name "demo" both find Dead2
                menu.query = "star"
                menu.rebuild()
                self.assertEqual([i.id for i in menu.right.items if i.kind == "node"], ["🇺🇸 Dead2"])
                menu.query = "demo"
                menu.rebuild()
                self.assertIn("🇺🇸 Dead2", [i.id for i in menu.right.items if i.kind == "node"])
                menu.clear_search()

                # Frames align across widths with both ★ and GEM column visible
                menu.gemini = {"🇺🇸 Dead2": gemini.GeminiResult("ok", "US", "Google sees US", time.time())}
                menu.rebuild()
                for cols in (80, 100, 120):
                    frame, _ = Renderer(menu, cols, 22).render()
                    self.assertEqual(len(frame), 22)
                    for row in frame:
                        self.assertEqual(cells(row), cols)
                    text = "\n".join("".join(span.text for span in row) for row in frame)
                    self.assertIn("★ Dead2", text)
                    self.assertIn("· ★ 1", text)

                # Details modal shows Starred and supports b toggle
                menu.right.replace(menu.right.items, "🇺🇸 Dead2")
                menu.key("i")
                card = menu.modal
                rows = [
                    "".join(span.text for span in row)
                    for row in card.content(70, Renderer(menu, 100, 22))
                    if row is not RULE
                ]
                self.assertTrue(any("Starred" in r and "★ yes" in r for r in rows))
                menu.key("b")
                self.assertEqual(menu.stars, set())
                menu.key("esc")

                # Batch star via v marks
                menu.right.replace(menu.right.items, "🇩🇪 Fast")
                menu.key("v")
                menu.key("b")
                self.assertEqual(menu.stars, {"🇩🇪 Fast"})
                menu.key("b")
                self.assertEqual(menu.stars, set())
                menu.key("esc")  # clear marks

                # Stale worker snapshot must not undo a newer TUI star toggle
                stale_rev = menu.worker.star_rev
                menu.right.replace(menu.right.items, "🇺🇸 Dead2")
                menu.key("b")
                self.assertEqual(menu.stars, {"🇺🇸 Dead2"})
                menu.update(Snapshot(st, True, {}, "test", frozenset(), stale_rev), False)
                self.assertEqual(menu.stars, {"🇺🇸 Dead2"})
                # A snapshot captured after the toggle (matching star_rev) is honored
                menu.update(Snapshot(st, True, {}, "test", frozenset(), menu.star_rev), False)
                self.assertEqual(menu.stars, set())

                # Unstarring a highlighted dead config when dead fold is closed keeps cursor on it
                menu.opened.clear()
                menu.stars = {"🇺🇸 Dead2"}
                self.assertEqual(storage.load_stars(), menu.stars)
                menu.rebuild("🇺🇸 Dead2", prefer_auto=False)
                self.assertEqual(menu.right.item.id, "🇺🇸 Dead2")
                menu.key("b")
                self.assertEqual(menu.stars, set())
                self.assertEqual(menu.right.item.id, "🇺🇸 Dead2")
                # Pressing b again re-stars the exact same node
                menu.key("b")
                self.assertEqual(menu.stars, {"🇺🇸 Dead2"})

                # Saved groups modal floats starred nodes to the top with ★ icon
                menu.saved_members("demo", set(), {"demo"})
                saved_modal = menu.modal
                self.assertEqual(saved_modal.rows[1].id, "node:🇺🇸 Dead2")
                self.assertEqual(saved_modal.rows[1].icon, "★")
                menu.pop()

                # Removing a subscription warns about starred nodes
                menu.remove_subscription("demo")
                self.assertIn("Includes 1 starred config", menu.modal.detail)
                menu.pop()

    def test_star_race_clear_rollback_lock_failure(self):
        # 1. Starring a target during delete_configs confirmation aborts before modifying disk
        fixture = state({})
        fixture.proxies["HAND"]["all"] = ["Marked", "Unstarred"]
        fixture.providers["links"] = {
            "vehicleType": "File",
            "proxies": [
                {"name": n, "provider-name": "links", "history": [entry(50)]} for n in ("Marked", "Unstarred")
            ],
        }
        fixture.nodes.update({n["name"]: n for n in fixture.providers["links"]["proxies"]})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            links = path / "links.txt"
            original = "ss://a@127.0.0.1:1#Marked\nss://b@127.0.0.1:2#Unstarred\n"
            links.write_text(original)
            stars = path / "pick-stars.json"

            def star_during_confirm(*_args):
                storage.toggle_stars(list({"Unstarred"}))
                return True

            with (
                mock.patch.multiple(
                    settings,
                    LIBRARY=path / "state.json",
                    STARS=stars,
                    LINKS=links,
                    NODES=path / "nodes.yaml",
                    CONF=path / "config.yaml",
                    TEST_INSTANCE=True,
                ),
                mock.patch.object(client.State, "load", return_value=fixture),
                contextlib.redirect_stderr(io.StringIO()) as err,
                self.assertRaises(common.Fail),
            ):
                configs.delete_configs(["Marked"], "HAND", keep=True, confirm_delete=star_during_confirm)
            self.assertIn("starred configs changed during confirmation", err.getvalue())
            self.assertEqual(links.read_text(), original)

            # 2. Holding stars.lock causes delete_node to fail BEFORE touching links.txt
            import fcntl  # noqa: PLC0415

            with stars.with_suffix(".lock").open("a") as lock_handle:
                fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with (
                    mock.patch.multiple(
                        settings,
                        LIBRARY=path / "state.json",
                        STARS=stars,
                        LINKS=links,
                        NODES=path / "nodes.yaml",
                        CONF=path / "config.yaml",
                        TEST_INSTANCE=True,
                    ),
                    contextlib.redirect_stderr(io.StringIO()),
                    self.assertRaises(common.Fail),
                ):
                    configs.delete_node(fixture, "Unstarred")
            self.assertEqual(links.read_text(), original)

            # 3. Deleting a starred node succeeds when unlocked, reports (was starred), and clears star
            with (
                mock.patch.multiple(
                    settings,
                    LIBRARY=path / "state.json",
                    STARS=stars,
                    LINKS=links,
                    NODES=path / "nodes.yaml",
                    CONF=path / "config.yaml",
                    TEST_INSTANCE=True,
                ),
                mock.patch.object(storage, "replace_managed_file", side_effect=Path.write_text),
                mock.patch.object(client, "api", return_value=(204, None)),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                configs.delete_node(fixture, "Unstarred")
                self.assertEqual(storage.load_stars(), set())
            self.assertIn("deleted 'Unstarred' (was starred)", out.getvalue())

            # 5. clear_pool rolls config.yaml back if writing or loading starred configs fails
            pool = "RollbackPool"
            provider = routing.pool_key(pool)
            conf = path / "config.yaml"
            old_conf = pools.edit_pool_config(Subscriptions.CONF, pool)
            conf.write_text(old_conf)
            old_links = path / f"{provider}.txt"
            old_links.write_text("vless://keep@127.0.0.1:443#KeepMe\n")
            backup = path / "config.yaml.bak-1"
            backup.write_text(old_conf)
            pool_state = state({})
            pool_state.proxies["PROXY"]["all"].append(routing.pool_route(pool))
            pool_state.proxies[routing.pool_route(pool)] = {
                "type": "Selector",
                "all": [routing.pool_auto_route(pool)],
            }
            pool_state.providers[provider] = {"vehicleType": "File", "proxies": []}

            def fake_apply(new_text, **_kw):
                conf.write_text(new_text)
                return str(backup)

            def fail_pool_write(target_path, text):
                if target_path == conf:
                    target_path.write_text(text)
                    return
                raise OSError("disk full")

            with (
                mock.patch.multiple(
                    settings,
                    LIBRARY=path / "state.json",
                    STARS=stars,
                    LINKS=path / "links.txt",
                    CONF=conf,
                    TEST_INSTANCE=True,
                ),
                mock.patch.object(client.State, "load", return_value=pool_state),
                mock.patch.object(storage, "apply_config", side_effect=fake_apply),
                mock.patch.object(storage, "replace_managed_file", side_effect=fail_pool_write),
                mock.patch.object(client, "restart") as restart_mock,
                contextlib.redirect_stderr(io.StringIO()) as err,
                self.assertRaises(common.Fail),
            ):
                storage.toggle_stars(list({"KeepMe"}))
                pools.clear_pool(pool)
            self.assertIn("Restored the previous config", err.getvalue())
            self.assertEqual(conf.read_text(), old_conf)
            restart_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
