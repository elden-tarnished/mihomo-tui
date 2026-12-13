"""CLI dispatcher, floating window launcher, init wizard, and admin-helper installer."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__

USAGE = """\
usage: mihomo-tui [COMMAND | OPTION]

Fast, zero-framework terminal UI for Mihomo (Clash Meta).

commands:
  (default)                 Open the interactive TUI in the current terminal
  init                      Write a starter ~/.config/mihomo-tui/config.toml
  install-admin             Install the root-owned service-account helper (Linux/systemd)
  telegram-setup            Sign in once for Telegram channel scraping (interactive)
  telegram-channels         List your Telegram broadcast channels and their numeric IDs

options:
  --window                  Open or toggle the TUI in a floating terminal window
  --picker                  Internal entrypoint used by --window
  --off                     Stop the Mihomo system service
  --telegram-refresh --due  Refresh due scheduled Telegram sources
  -V, --version             Print version and exit
  -h, --help                Show this help and exit
"""

SAMPLE_CONFIG = """\
# mihomo-tui configuration (~/.config/mihomo-tui/config.toml)
# Environment variables (MIHOMO_API, MIHOMO_CONFIG, MIHOMO_TUI_THEME, ...) override these.

# Mihomo REST controller address
api = "127.0.0.1:9090"

# Top-level selector group managed by the picker
group = "PROXY"

# Built-in theme: "tokyo-night", "catppuccin-mocha", or "catppuccin-latte"
theme = "tokyo-night"

# Paths to your Mihomo config & providers (defaults shown)
# config_path = "/etc/mihomo/config.yaml"
# secret_file = "~/.local/state/mihomo/api-secret"
# service = "mihomo.service"
# reload = "api"  # set to "api" for user-owned / macOS Mihomo (no sudo or systemctl)

# Optional custom terminal command for `mihomo-tui --window`
# terminal = ["kitty", "--class", "mihomo-tui", "--title", "VPN"]

# Optional subscription defaults
# exclude_filter = "📊|📆|⚠|x5"
# dns_policy_key = "+.ir"
"""

HELPER_MODULES = (
    "__init__",
    "admin",
    "client",
    "clipboard",
    "common",
    "configs",
    "display",
    "helper",
    "links",
    "locking",
    "network",
    "pools",
    "routing",
    "settings",
    "storage",
    "subscriptions",
)


def _telegram_has_due() -> bool:
    """Fast check before importing the full package on no-op timer ticks."""
    if os.environ.get("MIHOMO_API"):
        return True
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "mihomo"
    path = state_dir / "pick-telegram.json"
    try:
        import json  # noqa: PLC0415
        import re  # noqa: PLC0415
        import time  # noqa: PLC0415
        from datetime import datetime, timedelta  # noqa: PLC0415

        data = json.loads(path.read_text())
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    if not isinstance(data, dict) or not data:
        return False
    now = time.time()
    today = None
    for item in data.values():
        if not isinstance(item, dict):
            return True
        schedule = item.get("schedule", "6h")
        refreshed = float(item.get("refreshed", 0) or 0)
        attempted = float(item.get("attempted", 0) or 0)
        if schedule == "off" or (attempted > refreshed and now - attempted < 300):
            continue
        if interval := re.fullmatch(r"([0-9]+)([mh])", str(schedule)):
            if now - refreshed >= int(interval[1]) * (3600 if interval[2] == "h" else 60):
                return True
            continue
        slots = str(schedule).split(",")
        if today is None:
            today = datetime.fromtimestamp(now)
        matched_today = False
        for slot in reversed(slots):
            try:
                hour, minute = map(int, slot.split(":"))
            except ValueError:
                return True
            start = today.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
            if start <= now:
                matched_today = True
                if refreshed < start:
                    return True
                break
        if not matched_today and refreshed > 0:
            try:
                hour, minute = map(int, slots[-1].split(":"))
            except ValueError:
                return True
            yesterday = (today - timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
            if refreshed < yesterday.timestamp():
                return True
    return False


def _picker_argv() -> list[str]:
    return [sys.executable, "-m", "mihomo_tui", "--picker"]


def close_window() -> bool:
    """Close the running window when its PID still belongs to the picker."""
    import signal  # noqa: PLC0415

    from . import settings  # noqa: PLC0415

    pidfile = Path(settings.RUNTIME, "mihomo-tui.window.pid")
    with contextlib.suppress(OSError, ValueError):
        pid = int(pidfile.read_text())
        if pid > 1:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            is_picker = b"--picker" in cmdline and any(
                b"mihomo_tui" in part or b"mihomo-tui" in part for part in cmdline
            )
            if is_picker:
                os.kill(pid, signal.SIGTERM)
                return True
    return False


def _terminal_prefix() -> list[str]:
    from . import settings  # noqa: PLC0415

    if settings.TERMINAL_CMD:
        return list(settings.TERMINAL_CMD)
    if shutil.which("kitty"):
        return [
            "kitty",
            "--class",
            settings.WINDOW_CLASS,
            "--title",
            "VPN",
            "-o",
            "confirm_os_window_close=0",
            "-o",
            "remember_window_size=no",
        ]
    if shutil.which("foot"):
        return ["foot", "--app-id", settings.WINDOW_CLASS, "--title", "VPN"]
    if shutil.which("alacritty"):
        return ["alacritty", "--class", settings.WINDOW_CLASS, "--title", "VPN", "-e"]
    if shutil.which("wezterm"):
        return ["wezterm", "start", "--class", settings.WINDOW_CLASS, "--"]
    term = os.environ.get("TERMINAL")
    if term and shutil.which(term):
        return [term, "-e"]
    from . import common  # noqa: PLC0415

    common.die("no supported terminal emulator found (set `terminal` in config.toml)")
    return []


def open_window() -> None:
    """Open the live picker in its own terminal window."""
    launcher = ["uwsm-app", "--"] if shutil.which("uwsm-app") else []
    cmd = [*launcher, *_terminal_prefix(), *_picker_argv()]
    os.execvp(cmd[0], cmd)


def init_config() -> int:
    from . import settings  # noqa: PLC0415

    target = settings.APP_CONFIG
    if target.exists():
        print(f"Config already exists: {target}")
        return 0
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.write_text(SAMPLE_CONFIG)
    print(f"Wrote starter config to {target}")
    return 0


def run_telegram_worker(worker_args: list[str]) -> int:
    """Invoke the bundled telethon worker script (for --setup / --list-channels)."""
    from . import common, settings  # noqa: PLC0415

    worker = Path(__file__).with_name("telegram_worker.py")
    uv = settings.HOME / ".local/bin/uv"
    uv_bin = str(uv) if uv.is_file() else shutil.which("uv")
    if uv_bin:
        cmd = [uv_bin, "run", "--script", str(worker), *worker_args]
    else:
        cmd = [sys.executable, str(worker), *worker_args]
    try:
        return subprocess.run(cmd, check=False).returncode
    except FileNotFoundError:
        common.die("install uv or telethon (`pip install 'mihomo-tui[telegram]'`) to use Telegram commands")
        return 1


def install_admin() -> int:
    """Bundle a root-owned zipapp helper and sudoers rule for Linux systemd Mihomo."""
    import getpass  # noqa: PLC0415
    import re  # noqa: PLC0415
    import zipapp  # noqa: PLC0415

    from . import common, settings  # noqa: PLC0415

    account = getpass.getuser()
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*", account) or account == "root":
        common.die("run install-admin from your normal desktop account, not root")

    pkg_dir = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        app_dir = stage / "app"
        mod_dir = app_dir / "mihomo_tui"
        mod_dir.mkdir(parents=True)
        for module in HELPER_MODULES:
            shutil.copyfile(pkg_dir / f"{module}.py", mod_dir / f"{module}.py")
        (app_dir / "__main__.py").write_text(
            "import os, sys\n"
            "if sys.argv[1:] != ['--admin']:\n"
            "    sys.exit(1)\n"
            "for k in list(os.environ):\n"
            "    if k.startswith('MIHOMO_'):\n"
            "        del os.environ[k]\n"
            "from mihomo_tui.helper import admin_main\n"
            "sys.exit(admin_main())\n"
        )
        helper_bin = stage / "helper"
        zipapp.create_archive(app_dir, target=helper_bin, interpreter="/usr/bin/python3 -I")
        rule = stage / "rule"
        rule.write_text(
            f"{account} ALL=(mihomo) NOPASSWD: {settings.ADMIN} --admin\n"
            f"{account} ALL=(root) NOPASSWD: /usr/bin/systemctl restart {settings.SERVICE}\n"
        )
        script = (
            "set -euo pipefail\n"
            'stage=$1; dst=$2\n'
            '/usr/bin/visudo -cf "$stage/rule"\n'
            '/usr/bin/install -d -o root -g root -m 0755 "$(dirname "$dst")"\n'
            '/usr/bin/install -o root -g root -m 0755 "$stage/helper" "$dst"\n'
            '/usr/bin/install -o root -g root -m 0440 "$stage/rule" /etc/sudoers.d/mihomo-tui\n'
            "/usr/bin/visudo -c\n"
        )
        sudo = [*settings.SUDO] if settings.SUDO else ["sudo"]
        proc = subprocess.run(
            [*sudo, "/usr/bin/bash", "-s", "--", str(stage), str(settings.ADMIN)],
            input=script,
            text=True,
            check=False,
        )
        if proc.returncode:
            common.die("failed to install mihomo-tui admin helper")
    print(f"Installed {settings.ADMIN} and /etc/sudoers.d/mihomo-tui")
    return 0


# ── command line ────────────────────────────────────────────────────────────


def main(args: list[str]) -> int:
    if args in (["-h"], ["--help"]):
        print(USAGE, end="")
        return 0
    if args in (["-V"], ["--version"]):
        print(f"mihomo-tui {__version__}")
        return 0
    if args == ["--telegram-refresh", "--due"] and not _telegram_has_due():
        return 0
    from . import common  # noqa: PLC0415

    try:
        match args:
            case ["init"]:
                return init_config()
            case ["install-admin"]:
                return install_admin()
            case ["telegram-setup"]:
                return run_telegram_worker(["--setup"])
            case ["telegram-channels"]:
                return run_telegram_worker(["--list-channels"])
            case ["--window"]:
                if not close_window():
                    open_window()
            case [] | ["--picker"]:
                from .ui import run_live_menu  # noqa: PLC0415

                run_live_menu(window=bool(args))
            case ["--off"]:
                from .client import power  # noqa: PLC0415

                power(False)
            case ["--telegram-refresh", "--due"]:
                from .telegram import refresh_telegram_sources  # noqa: PLC0415

                return refresh_telegram_sources(due=True)
            case [opt, *_]:
                common.die(f"unknown option {opt} (try --help)")
    except common.Fail:
        return 1
    except KeyboardInterrupt:
        return 130
    except ValueError as error:
        print(f"mihomo-tui: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"mihomo-tui: {error.strerror or 'system operation failed'}", file=sys.stderr)
        return 1
    return 0


def cli() -> None:
    sys.exit(main(sys.argv[1:]))
