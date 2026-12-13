"""Map terminal escape sequences and picker commands to actions."""

from __future__ import annotations

import contextlib
import os
import re
import select
import time
from typing import NamedTuple


class Command(NamedTuple):
    keys: tuple[str, ...]
    hint: str
    category: str
    title: str
    description: str
    action: str


CATEGORIES = ("All", "Navigation", "Configs", "Pools", "Subs & Links", "VPN")
STARRED_SECTION = "__starred__"
COMMAND_REGISTRY = (
    Command(
        ("enter",), "⏎", "Navigation", "Use selection", "Activate a config or pool, or toggle a fold", "use"
    ),
    Command(("j", "down"), "j / ↓", "Navigation", "Move down", "Highlight the next item", "down"),
    Command(("k", "up"), "k / ↑", "Navigation", "Move up", "Highlight the previous item", "up"),
    Command(("g",), "g", "Navigation", "First item", "Jump to the top of the pane", "first"),
    Command(("G",), "G", "Navigation", "Last item", "Jump to the bottom of the pane", "last"),
    Command(
        ("ctrl+d", "pagedown"), "Ctrl+d", "Navigation", "Page down", "Move down half a page", "page-down"
    ),
    Command(("ctrl+u", "pageup"), "Ctrl+u", "Navigation", "Page up", "Move up half a page", "page-up"),
    Command(("h",), "h", "Navigation", "Pools", "Focus the left pane", "left"),
    Command(("l",), "l", "Navigation", "Configs", "Focus the right pane", "right"),
    Command(("tab", "backtab"), "Tab", "Navigation", "Switch panes", "Move focus between panes", "pane"),
    Command(
        ("/",),
        "/",
        "Navigation",
        "Search configs",
        "Find across pools by name, country, source or star",
        "search",
    ),
    Command((":",), ":", "Navigation", "Command palette", "Search and run any action", "actions"),
    Command(("?",), "?", "Navigation", "Help", "Browse, search, and run commands", "help"),
    Command(
        ("esc",), "Esc", "Navigation", "Clear / close", "Clear search or marks, or close the picker", "escape"
    ),
    Command(("q", "ctrl+c"), "q", "Navigation", "Quit", "Close the picker", "quit"),
    Command(("v",), "v", "Configs", "Toggle mark", "Mark or unmark the highlighted config", "mark"),
    Command(
        ("V",), "V", "Configs", "Visual range", "Start a range and extend or shrink it by moving", "visual"
    ),
    Command(
        ("b",),
        "b",
        "Configs",
        "Star / unstar",
        "Pin config to top and protect from refresh and pruning",
        "star",
    ),
    Command(("y",), "y", "Configs", "Copy configs", "Copy marked or highlighted local configs", "copy"),
    Command(
        ("d",),
        "d",
        "Configs",
        "Delete",
        "Delete marked/highlighted local config, or remove highlighted node's subscription",
        "delete",
    ),
    Command(
        ("D",), "D", "Configs", "Keep marked", "Delete all other local configs in this pool", "keep-local"
    ),
    Command(("r",), "r", "Configs", "Re-test all", "Measure all nodes and re-sort by delay", "all"),
    Command(("t",), "t", "Configs", "Ping this", "Measure the highlighted node or route", "one"),
    Command(("T",), "T", "Configs", "Speed test", "Download 2 MB through the current route", "speed"),
    Command(
        ("c",),
        "c",
        "Configs",
        "Check Gemini",
        "Probe alive configs in this pool for Gemini region unlock",
        "check-gemini",
    ),
    Command(
        ("C",),
        "C",
        "Configs",
        "Gemini filter",
        "Show only configs that passed the Gemini check",
        "gemini-filter",
    ),
    Command(
        (),
        "",
        "Configs",
        "Mark Gemini ok",
        "Mark all configs in this pool that passed the Gemini check",
        "mark-gemini",
    ),
    Command(("i",), "i", "Configs", "Node details", "Inspect the highlighted node or route", "details"),
    Command(("I",), "I", "Configs", "VPN info", "Show route, exit IP, providers, and quota", "info"),
    Command(("o",), "o", "Configs", "Sort configs", "Cycle ping, reliability, country and name", "sort"),
    Command(("*",), "*", "Configs", "Starred only", "Toggle the pool’s starred configs", "star-filter"),
    Command(("z",), "z", "Navigation", "Undo route switch", "Restore the previous selection", "undo"),
    Command(("[",), "[", "Pools", "Previous pool", "Move up one pool from either pane", "prev-pool"),
    Command(("]",), "]", "Pools", "Next pool", "Move down one pool from either pane", "next-pool"),
    Command(
        ("p",), "p", "Pools", "Pool sources", "Inspect sources and manage the selected pool", "manage-pool"
    ),
    Command(("n",), "n", "Pools", "New pool", "Create and focus a pool", "new-pool"),
    Command(
        ("u",),
        "u",
        "Pools",
        "Refresh pool",
        "Update pool sources or retry failed ones",
        "refresh-pool",
    ),
    Command(
        ("e",), "e", "Pools", "Telegram channel", "Link or edit the pool’s Telegram source", "edit-source"
    ),
    Command(("F",), "F", "Pools", "Use failover", "Connect using the fallback order", "failover"),
    Command(
        ("space",),
        "Space",
        "Pools",
        "Enable / disable",
        "Toggle availability of the highlighted pool",
        "visibility",
    ),
    Command(("f",), "f", "Pools", "Fallback order", "Choose which pools to try in order", "default-order"),
    Command(
        ("U",),
        "U",
        "Subs & Links",
        "Update all subscriptions",
        "Download and re-test subscriptions",
        "update",
    ),
    Command(("a",), "a", "Subs & Links", "Add link", "Add an individual share link", "add-link"),
    Command(
        ("A",),
        "A",
        "Subs & Links",
        "Batch import",
        "Import share links or subscriptions from clipboard",
        "import",
    ),
    Command(
        ("s",),
        "s",
        "Subs & Links",
        "Add subscription",
        "Add a provider from a subscription URL",
        "add-sub",
    ),
    Command(
        ("S",),
        "S",
        "Subs & Links",
        "Remove subscription",
        "Choose a provider to remove",
        "remove-sub",
    ),
    Command(("m",), "m", "VPN", "Traffic mode", "Switch between TUN and local proxy port", "traffic-mode"),
    Command(("6",), "6", "VPN", "Toggle IPv6", "Route IPv6 through TUN or direct", "ipv6"),
    Command(("X",), "X", "VPN", "Stop VPN", "Stop Mihomo and return to a direct connection", "stop"),
)
KEY_ACTIONS = {key: command.action for command in COMMAND_REGISTRY for key in command.keys}
COMMANDS = {command.action: command for command in COMMAND_REGISTRY}

ESCAPES = {
    b"[A": "up",
    b"[B": "down",
    b"[C": "right",
    b"[D": "left",
    b"OA": "up",
    b"OB": "down",
    b"OC": "right",
    b"OD": "left",
    b"[H": "home",
    b"[F": "end",
    b"OH": "home",
    b"OF": "end",
    b"[1~": "home",
    b"[4~": "end",
    b"[3~": "delete-key",
    b"[5~": "pageup",
    b"[6~": "pagedown",
    b"[Z": "backtab",
    b"[1;2A": "shift+up",
    b"[1;2B": "shift+down",
}
CONTROLS = {
    3: "ctrl+c",
    4: "ctrl+d",
    8: "backspace",
    9: "tab",
    10: "enter",
    13: "enter",
    21: "ctrl+u",
    22: "ctrl+v",
    32: "space",
    127: "backspace",
}
CONTROL_SEQUENCE = re.compile(rb"(?:\[[0-?]*[ -/]*[@-~]|O[@-~])")


class Keys:
    """Decode terminal input, allowing a short interval for split ESC sequences."""

    def __init__(self, fd, wake_fd=None):
        self.fd = fd
        self.wake_fd = wake_fd
        self.inputs = [fd] if wake_fd is None else [fd, wake_fd]
        self.pending = b""
        self.received = 0.0

    def read(self, timeout=0.04):
        readable, _, _ = select.select(self.inputs, [], [], timeout)
        if self.wake_fd in readable:
            with contextlib.suppress(BlockingIOError):
                while os.read(self.wake_fd, 4096):
                    pass
        if self.fd in readable:
            chunk = os.read(self.fd, 4096)
            if not chunk:
                return ["ctrl+c"]
            self.pending += chunk
            self.received = time.monotonic()
        keys = []
        while self.pending:
            data = self.pending
            expired = time.monotonic() - self.received >= 0.035
            code = data[0]
            if code == 27:
                if match := CONTROL_SEQUENCE.match(data, 1):
                    keys.append(ESCAPES.get(match[0], "unknown"))
                    length = match.end()
                elif len(data) > 1 and 32 <= data[1] <= 126 and data[1] not in b"[O":
                    keys.append(f"alt+{chr(data[1]).lower()}")
                    length = 2
                elif expired or data[1:2] == b"\x1b":
                    keys.append("esc")
                    length = 1
                else:
                    break
            elif code < 33 or code == 127:
                keys.append(CONTROLS.get(code, "unknown"))
                length = 1
            else:
                length = (
                    1
                    if code < 0x80
                    else 2
                    if 0xC2 <= code <= 0xDF
                    else 3
                    if 0xE0 <= code <= 0xEF
                    else 4
                    if 0xF0 <= code <= 0xF4
                    else 1
                )
                if len(data) < length and not expired:
                    break
                try:
                    word = data[:length].decode()
                except UnicodeDecodeError:
                    keys.append("unknown")
                else:
                    keys.append(word if len(word) == 1 and word.isprintable() else "unknown")
            self.pending = data[length:]
        return keys
