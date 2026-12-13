"""Shared process, notification and text helpers."""

from __future__ import annotations

import contextlib
import subprocess
import sys


class Fail(Exception):
    """A reported failure: already printed and notified."""


# ── output ──────────────────────────────────────────────────────────────────


_notify_in_terminal = False  # the live window: it closes on Enter, the print would vanish
_suppress_notify = False  # background timer runs log to the journal, not critical desktop popups


def notify(msg: str, title: str = "VPN", urgency: str | None = None, ms: int | None = None) -> None:
    """Desktop notification, only when not run from a terminal (it prints there)."""
    if _suppress_notify or (sys.stdout.isatty() and not _notify_in_terminal):
        return
    cmd = ["notify-send", "-a", "mihomo"]
    cmd += ["-u", urgency] if urgency else []
    cmd += ["-t", str(ms)] if ms else []
    with contextlib.suppress(FileNotFoundError):  # no notify-send: the message was printed
        subprocess.run([*cmd, title, msg], stderr=subprocess.DEVNULL, check=False)


def say(msg: str) -> None:
    print(msg)
    notify(msg)


def die(msg: str) -> None:
    print(f"mihomo-tui: {msg}", file=sys.stderr)
    notify(msg, urgency="critical")
    raise Fail(msg)


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=True, check=False, **kw)


def menu_text(text: str) -> str:
    if text.isascii() and text.isprintable():
        return text
    return "".join(c for c in text if c.isprintable() or c in "\u200c\u200d")
