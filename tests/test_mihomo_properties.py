"""Property-based tests for historical bugs and implicit invariants of mihomo-pick.

Each property exercises randomized inputs across the domain of a pure transform,
state machine, or config editor, turning every past regression and implicit
invariant into a fast, deterministic check with no external dependencies.
"""

from __future__ import annotations

import base64
import json
import os
import random
import string
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime
from pathlib import Path
from unittest import mock

import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / "src"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from mihomo_tui import (  # noqa: E402
    admin,
    client,
    common,
    configs,
    display,
    gemini,
    helper,
    keys,
    links,
    menu,
    network,
    pools,
    renderer,
    routing,
    settings,
    subscriptions,
    telegram,
    terminal,
    widgets,
)
from mihomo_tui.worker import Snapshot  # noqa: E402

BASE_CONF = """mode: rule
ipv6: false
mixed-port: 7890
tun:
  enable: true
  stack: system
dns:
  enable: true
  nameserver-policy:
    "+.ir": [1.1.1.1]
proxy-providers:
  manual:
    type: file
    path: ./providers/nodes.yaml
  links:
    type: file
    path: ./providers/links.txt
  demo:
    type: http
    url: "https://example.com/sub"
    path: ./providers/demo.yaml
proxy-groups:
  - name: PROXY
    type: select
    proxies: [MAIN, HAND, AUTO]
    use: [manual, links, demo]
  - name: MAIN
    type: fallback
    proxies: [HAND, AUTO]
  - name: HAND
    type: url-test
    use: [manual, links]
  - name: AUTO
    type: url-test
    use: [demo]
"""

ALPHABET = (
    list(string.ascii_letters)
    + list(string.digits)
    + [" ", "-", "_", ":", "/", "·", "#", '"', "'", "[", "]", "\\", ","]
    + ["中", "文", "日", "本", "ای", "ر", "ا", "ن", "\u200c", "\u200d", "\u0301", "🇩🇪", "🔥", "★"]
)


def rand_text(rng: random.Random, min_len: int = 0, max_len: int = 24) -> str:
    return "".join(rng.choice(ALPHABET) for _ in range(rng.randint(min_len, max_len)))


def rand_pool_name(rng: random.Random) -> str:
    # Printable 1..40 chars, stripped, non-empty, not "all"
    chars = [
        *(string.ascii_letters + string.digits + ' _-:.,/[]\\"\'()'),
        "ا",
        "ی",
        "ر",
        "中",
        "文",
        "🇩🇪",
        "🇺🇸",
        "🔥",
    ]
    while True:
        s = "".join(rng.choice(chars) for _ in range(rng.randint(1, 24))).strip()
        if s and s.casefold() != "all" and common.menu_text(s) == s:
            return s


class TextGeometryProperties(unittest.TestCase):
    """Invariants for display.width/cut and terminal.fit/fixed/slice_line/wrap_text.

    Covers: 7bccccb (footer resize), 1f55669 (straight-line TUI), and falsified
    counterexamples (cut infinite loop at w=0, wrap_text wide-char/w=0, slice_line
    orphaned combining marks).
    """

    def test_cut_and_fit_always_terminate_and_respect_width(self):
        rng = random.Random(101)
        for _ in range(250):
            s = rand_text(rng, 0, 30)
            for w in (0, 1, 2, 3, 5, 12):
                c = display.cut(s, w)
                self.assertLessEqual(display.width(c), w, (s, w, c))
                f = terminal.fit(s, w)
                self.assertLessEqual(display.width(f), w, (s, w, f))

    def test_fixed_conserves_exact_cell_width(self):
        rng = random.Random(102)
        for _ in range(200):
            spans = [terminal.Span(rand_text(rng, 0, 12)) for _ in range(rng.randint(0, 4))]
            w = rng.randint(0, 40)
            out = terminal.fixed(spans, w)
            self.assertEqual(terminal.cells(out), w, (spans, w, out))

    def test_slice_line_conserves_exact_width_and_never_orphans_combining_marks(self):
        rng = random.Random(103)
        for _ in range(200):
            spans = [terminal.Span(rand_text(rng, 0, 10)) for _ in range(rng.randint(1, 3))]
            total = terminal.cells(spans)
            start = rng.randint(0, total + 2)
            end = rng.randint(start, total + 3)
            sliced = terminal.slice_line(spans, start, end)
            want = max(0, min(end, total) - start)
            self.assertEqual(terminal.cells(sliced), want, (spans, start, end, sliced))
        # Explicit regression: combining mark on split wide char must not attach to padding space
        sliced = terminal.slice_line([terminal.Span("中\u0301b")], 1, 2)
        self.assertEqual(sliced[0].text, " ")

    def test_wrap_text_never_crashes_and_never_emits_spurious_empty_lines(self):
        rng = random.Random(104)
        for _ in range(150):
            s = rand_text(rng, 1, 30)
            for w in (0, 1, 2, 5, 15):
                lines = list(terminal.wrap_text(s, w))
                self.assertTrue(lines)
                if w >= 2:
                    for line in lines:
                        self.assertLessEqual(display.width(line), w, (s, w, line))
        self.assertEqual(list(terminal.wrap_text("中文", 1)), ["中", "文"])


class SparklineAndPaletteProperties(unittest.TestCase):
    """Covers: 26a45c4 (log sparklines), 0b06c5d (bar cap <= ▇, dead muted, > 2.5 s),
    a79342c / 052bca6 (Latte light-mode contrast)."""

    def test_sparkline_always_10_cells_and_capped_below_full_block(self):
        rng = random.Random(201)
        for _ in range(200):
            delays = (0, -1, 1, 59, 60, 150, 400, 800, 2500, 99999)
            hs = [rng.choice(delays) for _ in range(rng.randint(0, 10))]
            for dead in (False, True):
                cells = display.spark(hs, dead)
                text = "".join(c.text for c in cells)
                self.assertEqual(display.width(text), 10)
                self.assertNotIn("█", text)
                if dead:
                    self.assertTrue(all(c.role in (None, "muted") for c in cells))

    def test_live_delay_never_prints_timeout_as_measurement(self):
        rng = random.Random(202)
        for _ in range(100):
            d = rng.randint(settings.LIVE_TIMEOUT, settings.LIVE_TIMEOUT + 5000)
            cell = display.live_delay(d)
            self.assertIn(">", cell.text)
            self.assertEqual(cell.role, "warn")

    def test_light_palette_meets_wcag_contrast_on_panel(self):
        rng = random.Random(203)
        for _ in range(40):
            # Random light panel (#c0..#f5) with dark fg (#10..#50) and arbitrary pastel accents
            p_rgb = [rng.randint(0xC0, 0xF5) for _ in range(3)]
            fg_rgb = [rng.randint(0x10, 0x45) for _ in range(3)]
            rasi = [
                f"panel: #{bytes(p_rgb).hex()};",
                f"panel-alt: #{bytes(min(255, c + 10) for c in p_rgb).hex()};",
                f"fg: #{bytes(fg_rgb).hex()};",
            ]
            for var in ("green", "yellow", "red", "muted", "cyan", "muted-hi", "accent"):
                col = bytes(rng.randint(0, 255) for _ in range(3)).hex()
                rasi.append(f"{var}: #{col};")
            with tempfile.NamedTemporaryFile("w", suffix=".rasi", delete=False) as f:
                f.write("* {\n" + "\n".join(rasi) + "\n}\n")
                path = Path(f.name)
            try:
                pal = display.palette(path)
            finally:
                path.unlink(missing_ok=True)
            for role in ("ok", "warn", "bad", "muted", "loc", "bar", "accent", "key"):
                ratio = display._contrast(pal[role], pal["panel"])
                self.assertGreaterEqual(ratio, 4.5, (role, pal[role], pal["panel"], ratio))


class ConfigEditProperties(unittest.TestCase):
    """Invariants for YAML-preserving config editors (pools, subs, ipv6, traffic-mode, nodes.yaml)."""

    def test_pools_full_lifecycle_preserves_exact_unicode_and_emoji_names(self):
        rng = random.Random(301)
        for _ in range(40):
            pname = rand_pool_name(rng)
            c1 = pools.edit_pool_config(BASE_CONF, pname)
            y1 = yaml.safe_load(c1)
            names = {g["name"] for g in y1["proxy-groups"]}
            self.assertIn(routing.pool_route(pname), names)
            self.assertIn(routing.pool_auto_route(pname), names)
            c2 = pools.attach_pool_subscription(c1, pname, "demo")
            c3 = pools.edit_default_order(c2, [routing.pool_auto_route(pname), "HAND"])
            c4 = pools.edit_clear_pool(c3, pname, f"{rng.getrandbits(128):032x}")
            c5 = pools.edit_pool_visibility(c4, pname, restore=False)
            c6 = pools.edit_pool_visibility(c5, pname, restore=True)
            y6 = yaml.safe_load(c6)
            proxy_group = next(g for g in y6["proxy-groups"] if g["name"] == "PROXY")
            self.assertIn(routing.pool_route(pname), proxy_group["proxies"])

    def test_ipv6_text_handles_all_yaml_booleans_and_is_idempotent(self):
        for form in ("true", "false", "True", "False", "yes", "no", "on", "off"):
            cfg = f"mode: rule\nipv6: {form}  # keep\ndns:\n  enable: true\n"
            for on in (True, False):
                out = network.ipv6_text(cfg, on)
                parsed = yaml.safe_load(out)
                self.assertIs(parsed["ipv6"], on, (form, on, out))
                self.assertEqual(network.ipv6_text(out, on), out)
                if on:
                    self.assertIs(parsed["dns"]["ipv6"], False)

    def test_traffic_mode_text_idempotent_across_yaml_shapes(self):
        configs_in = [
            "mixed-port: 7890\ntun:\n  enable: true\n  stack: system\n",
            "tun: {}\n",
            "tun:\nmode: rule\n",
            "mode: rule\ntun:",
            "mixed-port: 0\ntun:\n  enable: true\n",
            "{mode: rule, tun: {enable: true}}",
            "mixed-port: 7890\r\ntun:\r\n  enable: true\r\n",
        ]
        rng = random.Random(302)
        for cfg in configs_in:
            for tun in (True, False):
                port = rng.choice([None, 1080, 7890, 65535])
                out = network.traffic_mode_text(cfg, tun=tun, port=port)
                parsed = yaml.safe_load(out)
                self.assertIs(bool((parsed.get("tun") or {}).get("enable")), tun)
                if port is not None:
                    self.assertEqual(parsed.get("mixed-port"), port)
                self.assertEqual(network.traffic_mode_text(out, tun=tun, port=port), out)

    def test_subscription_add_remove_roundtrip_and_cache_isolation(self):
        rng = random.Random(303)
        for comment in ("", "  # domestic"):
            cfg = BASE_CONF.replace("  nameserver-policy:\n", f"  nameserver-policy:{comment}\n")
            for i in range(15):
                sub = f"sub{i}"
                host = f"s{i}.example-{rng.randint(10, 99)}.org"
                url = f"https://{host}/api/v1?tok={rng.randint(100, 999)}"
                added = subscriptions.edit_config(
                    cfg, sub, url, ua="mihomo/1.19.34", host=host, groups=("AUTO", "PROXY")
                )
                y_add = yaml.safe_load(added)
                self.assertIn(host, y_add["dns"]["nameserver-policy"])
                removed = subscriptions.remove_sub_text(added, sub)
                self.assertEqual(yaml.safe_load(removed), yaml.safe_load(cfg))
        # Stale-cache isolation (96d64b5): distinct pool/URL produces distinct cache path
        c_p = pools.edit_pool_config(BASE_CONF, "alpha")
        groups = pools.pool_sub_groups("alpha")
        a1 = subscriptions.edit_config(
            c_p, "s1", "https://a.example/1", ua="mihomo/1.19.34", host="a.example", groups=groups
        )
        a2 = subscriptions.edit_config(
            c_p, "s1", "https://a.example/2", ua="mihomo/1.19.34", host="a.example", groups=groups
        )
        self.assertNotEqual(
            yaml.safe_load(a1)["proxy-providers"]["s1"]["path"],
            yaml.safe_load(a2)["proxy-providers"]["s1"]["path"],
        )

    def test_remove_yaml_nodes_removes_exact_subset_and_preserves_comments(self):
        rng = random.Random(304)
        for _ in range(40):
            n = rng.randint(2, 8)
            names = [f"node-{i}" for i in range(n)]
            body = ["# header comment", "proxies:"]
            for name in names:
                body.append(f"  # before {name}")
                body.append(f"  - name: {json.dumps(name)}")
                body.append("    type: ss")
            text = "\n".join(body) + "\n"
            k = rng.randint(1, n)
            targets = set(rng.sample(names, k))
            out, left = configs.remove_yaml_nodes(text, targets)
            rem = [p["name"] for p in (yaml.safe_load(out) or {}).get("proxies") or []]
            self.assertEqual(set(rem), set(names) - targets)
            self.assertEqual(left, len(rem))
            self.assertIn("# header comment", out)


class LinksNetworkAndCodecProperties(unittest.TestCase):
    """Covers: dadb0f2 (link identity/rename/pqv/trojan pin), ff95da9 (dechunk, q)."""

    def test_rename_preserves_identity_and_roundtrips_link_name(self):
        rng = random.Random(401)
        samples = [
            "vless://11111111-1111-1111-1111-111111111111@1.2.3.4:443?security=reality&pbk=abc&sni=x.com#a",
            "ss://YWVzLTI1Ni1nY206cGFzcw@1.2.3.4:8388#b",
            "trojan://pass@1.2.3.4:443?sni=x.com#c",
            "vmess://"
            + base64.b64encode(
                json.dumps({"v": "2", "ps": "orig", "add": "1.2.3.4", "port": "443", "id": "1111"}).encode()
            ).decode(),
        ]
        for uri in samples:
            ident = links.link_identity(uri)
            for _ in range(25):
                name = rand_text(rng, 1, 20).replace("\n", "").replace("\r", "")
                renamed = links.rename_link(uri, name)
                self.assertEqual(links.link_identity(renamed), ident)
                self.assertEqual(routing.link_name(renamed), name)

    def test_dechunk_and_percent_encode_roundtrip(self):
        rng = random.Random(402)
        for _ in range(100):
            payload = rng.randbytes(rng.randint(0, 4096))
            chunks = []
            pos = 0
            while pos < len(payload):
                step = rng.randint(1, max(1, len(payload) - pos))
                part = payload[pos : pos + step]
                ext = ";foo=bar" if rng.random() < 0.3 else ""
                chunks.append(f"{len(part):x}{ext}\r\n".encode() + part + b"\r\n")
                pos += step
            chunks.append(b"0\r\n\r\n")
            self.assertEqual(client.dechunk(b"".join(chunks)), payload)
        for _ in range(100):
            s = rand_text(rng, 0, 25)
            self.assertEqual(urllib.parse.unquote(client.q(s)), s)


class TelegramGeminiAndKeysProperties(unittest.TestCase):
    """Covers: 3435c84 (Telegram schedules), 8df8649 / 265f698 (Gemini + YouTube cross-check),
    75bdd64 / 1f55669 / 6ae1cb2 (Keys decoder)."""

    def test_telegram_due_interval_backoff_and_midnight_slot(self):
        rng = random.Random(501)
        for _ in range(100):
            mins = rng.randint(1, 600)
            src = telegram.TelegramSource("@ch", f"{mins}m", 20, 10, refreshed=1_700_000_000.0)
            due_at = src.refreshed + mins * 60
            self.assertFalse(telegram.telegram_due(src, due_at - 1))
            self.assertTrue(telegram.telegram_due(src, due_at))
            # Backoff suppresses retry for < 300 s after a failed attempt
            failed = src._replace(attempted=due_at)
            self.assertFalse(telegram.telegram_due(failed, due_at + 299))
            self.assertTrue(telegram.telegram_due(failed, due_at + 300))
        # Midnight-crossing slot: existing source missed yesterday's 23:00
        t_prev = datetime(2026, 12, 12, 10, 0).timestamp()
        t_0005 = datetime(2026, 12, 13, 0, 5).timestamp()
        src = telegram.TelegramSource("@ch", "23:00", 20, 10, refreshed=t_prev)
        self.assertTrue(telegram.telegram_due(src, t_0005))
        # Brand-new source (refreshed=0) still waits for today's slot
        self.assertFalse(telegram.telegram_due(src._replace(refreshed=0), t_0005))

    def test_gemini_lattice_never_marks_blocked_country_ok_or_upgrades_failure(self):
        rng = random.Random(502)
        for cc in settings.GEMINI_BLOCKED_CC2:
            body = f'"vXmutd":"%.@.\\"{cc}\\"'
            res = gemini.parse_gemini_response(200, {}, body, now=1.0)
            self.assertEqual(res.status, "geo")
        for cc3 in settings.GEMINI_BLOCKED_CC3:
            body = f',2,1,200,"{cc3}"'
            res = gemini.parse_gemini_response(200, {}, body, now=1.0)
            self.assertEqual(res.status, "geo")
        for _ in range(100):
            status = rng.choice([200, 302, 403, 429, 500])
            hdrs = {"Location": rng.choice(["", "https://www.google.com/sorry/index", "https://consent.google.com/"])}
            res = gemini.parse_gemini_response(status, hdrs, rand_text(rng, 0, 60), now=1.0)
            if res.status != "ok":
                after = gemini.parse_youtube_geo(200, '"countryCode":"US"', res, now=1.0)
                self.assertEqual(after, res)

    def test_keys_chunking_invariance_and_invalid_utf8_never_swallows_next_key(self):
        def feed(seq: bytes, chunk: int) -> list[str]:
            r_fd, w_fd = os.pipe()
            os.set_blocking(r_fd, False)
            dec = keys.Keys(r_fd)
            out: list[str] = []
            try:
                for i in range(0, len(seq), chunk):
                    os.write(w_fd, seq[i : i + chunk])
                    out.extend(dec.read(timeout=0))
                dec.received -= 1.0
                out.extend(dec.read(timeout=0))
            finally:
                os.close(r_fd)
                os.close(w_fd)
            return out

        rng = random.Random(503)
        tokens = [
            b"\x1b[A",
            b"\x1b[B",
            b"\x1b[1;2A",
            b"\x1b[5~",
            b"\x1ba",
            b"j",
            b"k",
            "中".encode(),
            "ا".encode(),
        ]
        for _ in range(40):
            seq = b"".join(rng.choice(tokens) for _ in range(rng.randint(1, 10)))
            self.assertEqual(feed(seq, len(seq)), feed(seq, 1))
        for bad_byte in (0x80, 0xBF, 0xC0, 0xC1, 0xF5, 0xFF):
            self.assertEqual(feed(bytes([bad_byte]) + b"q", 2), ["unknown", "q"])


class StateMachineAndSecurityProperties(unittest.TestCase):
    """Covers: ListView bounds (e7d2a4e), Renderer frame invariants, power() notify gate,
    mark_gemini_ok + D, custom-pool context bar, helper backup pruning & ipv6/nodes actions."""

    def test_listview_bounds_under_random_operations(self):
        rng = random.Random(601)
        lv = widgets.ListView()
        kinds = ["node", "section", "fold", "auto", "rule"]
        moves = ["up", "down", "first", "last", "page-up", "page-down"]
        for _ in range(250):
            op = rng.choice(["replace", "move", "visible", "scrollbar"])
            if op == "replace":
                items = [widgets.Item(rng.choice(kinds), f"id-{i}") for i in range(rng.randint(0, 20))]
                lv.replace(items)
            elif op == "move":
                lv.move(rng.choice(moves))
            elif op == "visible":
                h = rng.randint(1, 15)
                rows = list(lv.visible(h))
                self.assertLessEqual(len(rows), h)
            elif lv.height > 0:
                lv.scrollbar(rng.randint(0, max(0, lv.height - 1)))
            choices = [i for i, it in enumerate(lv.items) if it.selectable]
            if choices:
                self.assertTrue(lv.items[lv.index].selectable)
                if lv.height > 0:
                    self.assertGreaterEqual(lv.offset, 0)
                    self.assertLessEqual(lv.offset, max(0, len(lv.items) - lv.height))
                    self.assertLessEqual(lv.offset, lv.index)
                    self.assertLess(lv.index, lv.offset + lv.height)

    def test_power_always_restores_notify_in_terminal_flag(self):
        self.assertFalse(common._notify_in_terminal)
        with mock.patch.object(client, "running", return_value=True), mock.patch.object(common, "say"):
            client.power(True)
        self.assertFalse(common._notify_in_terminal)
        with (
            mock.patch.object(client, "running", return_value=False),
            mock.patch.object(common, "run", return_value=mock.Mock(returncode=1)),
            mock.patch.object(common, "notify"),
            self.assertRaises(common.Fail),
        ):
            client.power(True)
        self.assertFalse(common._notify_in_terminal)

    def test_renderer_frame_geometry_and_custom_pool_context(self):
        tg_prov = routing.pool_key("tg")
        st = client.State(
            {
                "proxies": {
                    "PROXY": {
                        "type": "Selector",
                        "all": ["MAIN", "HAND", "AUTO", "Pool · tg"],
                        "now": "Pool · tg",
                    },
                    "MAIN": {"type": "Fallback", "all": ["HAND", "AUTO"], "now": "HAND"},
                    "HAND": {"type": "URLTest", "all": ["local1"], "now": "local1"},
                    "AUTO": {"type": "URLTest", "all": ["sub1"], "now": "sub1"},
                    "Pool · tg": {"type": "Selector", "all": ["Pool Auto · tg", "p1", "sub1"], "now": "p1"},
                    "Pool Auto · tg": {"type": "URLTest", "all": ["p1", "sub1"], "now": "p1"},
                }
            },
            {
                "providers": {
                    "links": {
                        "vehicleType": "File",
                        "proxies": [
                            {
                                "name": "local1",
                                "type": "Vless",
                                "provider-name": "links",
                                "history": [{"delay": 90}],
                            }
                        ],
                    },
                    tg_prov: {
                        "vehicleType": "File",
                        "proxies": [
                            {
                                "name": "p1",
                                "type": "Vless",
                                "provider-name": tg_prov,
                                "history": [{"delay": 100}],
                            }
                        ],
                    },
                    "demo": {
                        "vehicleType": "HTTP",
                        "proxies": [
                            {
                                "name": "sub1",
                                "type": "Vless",
                                "provider-name": "demo",
                                "history": [{"delay": 120}],
                            }
                        ],
                    },
                }
            },
        )
        snap = Snapshot(st, True, {"tun": {"enable": True}, "mixed-port": 1080}, "1.19.34", frozenset(), 0)
        rng = random.Random(602)
        for _ in range(30):
            cols, rows = rng.randint(10, 180), rng.randint(5, 50)
            m = menu.Menu(None, False)
            m.update(snap, False)
            frame, cur = renderer.Renderer(m, cols, rows).render()
            self.assertEqual(len(frame), rows)
            for line in frame:
                self.assertEqual(terminal.cells(line), cols)
            if cur is not None:
                self.assertTrue(0 <= cur[0] < rows and 0 <= cur[1] < cols)

        # Custom pool active pinned config shows "Current config" and mark_gemini_ok focuses right
        m = menu.Menu(None, False)
        m.update(snap, False)
        m.focus = "right"
        m.right.replace(m.right.items, "p1")
        m.toast = None
        self.assertIn("Current config", renderer.Renderer(m, 120, 30).context()[0])
        m.focus = "left"
        m.gemini = {
            "p1": gemini.GeminiResult("ok", "DE", "ok", 1e12),
            "sub1": gemini.GeminiResult("ok", "US", "ok", 1e12),
        }
        m.mark_gemini_ok()
        self.assertEqual(m.focus, "right")

    def test_helper_ipv6_batch_yaml_delete_and_backup_pruning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conf = root / "config.yaml"
            nodes = root / "nodes.yaml"
            links_f = root / "links.txt"
            conf.write_text(BASE_CONF)
            nodes.write_text(
                "proxies:\n  - name: a\n    type: ss\n  - name: b\n    type: ss\n  - name: c\n    type: ss\n"
            )
            links_f.write_text("")
            files = {"config": conf, "nodes": nodes, "links": links_f}

            # Batch YAML delete through helper
            helper.admin_action({"action": "delete-yaml-nodes", "names": ["a", "c"]}, files)
            rem = [p["name"] for p in yaml.safe_load(nodes.read_text())["proxies"]]
            self.assertEqual(rem, ["b"])

            # IPv6 edit through helper + backup pruning to 5
            ok_run = mock.Mock(returncode=0, stdout="test is successful", stderr="")
            with (
                mock.patch.object(helper, "admin_replace", wraps=helper.admin_replace),
                mock.patch.object(common, "run", return_value=ok_run),
            ):
                for on in (True, False, True, False, True, False, True):
                    old = conf.read_text()
                    new = network.ipv6_text(old, on)

                    helper.admin_action(
                        {
                            "action": "config",
                            "before": admin.file_digest(old),
                            "after": admin.file_digest(new),
                            "edits": [{"operation": "ipv6", "on": on}],
                        },
                        files,
                    )
            self.assertEqual(len(list(root.glob("config.yaml.pick-*.bak"))), 5)
            self.assertIs(yaml.safe_load(conf.read_text())["ipv6"], True)


if __name__ == "__main__":
    unittest.main()
