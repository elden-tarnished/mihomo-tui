"""Cross-platform clipboard helpers (Wayland, X11, macOS, and OSC 52 fallback)."""

from __future__ import annotations

import base64
import shutil
import subprocess
import sys

from . import common


def _copy_cmd() -> list[str] | None:
    if shutil.which("wl-copy"):
        return ["wl-copy", "--type", "text/plain"]
    if shutil.which("xclip"):
        return ["xclip", "-selection", "clipboard"]
    if shutil.which("xsel"):
        return ["xsel", "--clipboard", "--input"]
    if shutil.which("pbcopy"):
        return ["pbcopy"]
    return None


def _paste_cmd() -> list[str] | None:
    if shutil.which("wl-paste"):
        return ["wl-paste", "-n"]
    if shutil.which("xclip"):
        return ["xclip", "-selection", "clipboard", "-o"]
    if shutil.which("xsel"):
        return ["xsel", "--clipboard", "--output"]
    if shutil.which("pbpaste"):
        return ["pbpaste"]
    return None


def copy(text: str, *, timeout: float = 5) -> None:
    """Copy text to the system clipboard, falling back to OSC 52 on a TTY."""
    cmd = _copy_cmd()
    if cmd is None:
        if sys.stdout.isatty():
            encoded = base64.b64encode(text.encode()).decode("ascii")
            sys.stdout.write(f"\x1b]52;c;{encoded}\a")
            sys.stdout.flush()
            return
        common.die("no clipboard tool found (install wl-clipboard, xclip, or xsel)")
    try:
        result = subprocess.run(
            cmd,
            input=text,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        common.die("could not write to the clipboard")
    if result.returncode:
        common.die("could not write to the clipboard")


def paste(*, timeout: float = 3) -> str:
    """Read text from the system clipboard."""
    cmd = _paste_cmd()
    if cmd is None:
        common.die("no clipboard tool found (install wl-clipboard, xclip, or xsel)")
    try:
        result = common.run(cmd, timeout=timeout)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        common.die("could not read text from the clipboard")
    if result.returncode:
        common.die("could not read text from the clipboard")
    return result.stdout
