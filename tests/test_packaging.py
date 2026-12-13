"""Tests for standalone packaging features: config.toml, themes, clipboard, and CLI."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from mihomo_tui import __version__, app, clipboard, display, pools, routing, settings, subscriptions  # noqa: E402


class StandalonePackagingTests(unittest.TestCase):
    def test_cli_help_and_version(self):
        env = {**os.environ, "PYTHONPATH": str(SRC)}
        for flag, expected in (("--help", "usage: mihomo-tui"), ("--version", f"mihomo-tui {__version__}")):
            proc = subprocess.run(
                [sys.executable, "-m", "mihomo_tui", flag],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(expected, proc.stdout)
        help_out = subprocess.run(
            [sys.executable, "-m", "mihomo_tui", "--help"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        self.assertIn("telegram-setup", help_out)
        self.assertIn("telegram-channels", help_out)

    def test_init_writes_valid_toml_config(self):
        import tomllib  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "mihomo-tui/config.toml"
            with mock.patch.object(settings, "APP_CONFIG", target):
                self.assertEqual(app.init_config(), 0)
                parsed = tomllib.loads(target.read_text())
                self.assertEqual(parsed["api"], "127.0.0.1:9090")
                self.assertEqual(parsed["group"], "PROXY")
                # Second init is idempotent
                self.assertEqual(app.init_config(), 0)

    def test_config_toml_reload_api_enables_api_reload_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text('api = "127.0.0.1:9099"\nreload = "api"\n')
            env = {k: v for k, v in os.environ.items() if not k.startswith("MIHOMO_")}
            env.update({"PYTHONPATH": str(SRC), "MIHOMO_TUI_CONFIG": str(cfg)})
            code = "from mihomo_tui import settings; print(settings.TEST_INSTANCE, settings.API)"
            proc = subprocess.run(
                [sys.executable, "-c", code],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "True 127.0.0.1:9099")

    def test_builtin_themes_all_resolve_and_latte_meets_wcag(self):
        for name in ("tokyo-night", "catppuccin-mocha", "catppuccin-latte"):
            pal = display.palette(theme=name)
            self.assertEqual(set(pal), set(settings.ROLE_VARS))
            if name == "catppuccin-latte":
                for role in ("ok", "warn", "bad", "muted", "loc", "bar", "accent", "key"):
                    self.assertGreaterEqual(display._contrast(pal[role], pal["panel"]), 4.5, role)

    def test_clipboard_detects_wayland_x11_macos(self):
        only_xclip = lambda b: "/usr/bin/xclip" if b == "xclip" else None  # noqa: E731
        only_pbcopy = lambda b: "/usr/bin/pbcopy" if b == "pbcopy" else None  # noqa: E731
        with mock.patch.object(clipboard.shutil, "which", side_effect=only_xclip):
            self.assertEqual(clipboard._copy_cmd(), ["xclip", "-selection", "clipboard"])
            self.assertEqual(clipboard._paste_cmd(), ["xclip", "-selection", "clipboard", "-o"])
        with mock.patch.object(clipboard.shutil, "which", side_effect=only_pbcopy):
            self.assertEqual(clipboard._copy_cmd(), ["pbcopy"])

    def test_readme_sample_config_is_valid_mihomo_and_editable(self):
        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
        match = re.search(r"```yaml\n(.*?)```", readme, re.S)
        self.assertIsNotNone(match, "README.md must contain a ```yaml sample config")
        sample = match[1]

        # Must be editable by mihomo-tui's own config editors
        with_pool = pools.edit_pool_config(sample, "Demo")
        with_sub = subscriptions.edit_config(
            with_pool,
            "example",
            "https://example.org/sub",
            ua="mihomo/1.19.34",
            host="example.org",
            groups=("AUTO", "PROXY"),
        )
        reordered = pools.edit_default_order(with_sub, [routing.pool_auto_route("Demo"), "HAND", "AUTO"])
        self.assertIn("Pool Auto · Demo", reordered)

        # Must pass real `mihomo -t` when mihomo is installed (always runs in CI)
        if shutil.which("mihomo"):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "providers").mkdir()
                (root / "providers/nodes.yaml").write_text("proxies:\n  - {name: sample, type: direct}\n")
                (root / "providers/links.txt").write_text("")
                conf = root / "config.yaml"
                conf.write_text(sample)
                env = {**os.environ, "SAFE_PATHS": str(root)}
                proc = subprocess.run(
                    ["mihomo", "-t", "-d", str(root), "-f", str(conf)],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("test is successful", proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
