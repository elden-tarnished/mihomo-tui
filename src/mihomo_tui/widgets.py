"""List, form and confirmation components for the terminal picker."""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

from . import display, pools
from .terminal import Span


class Node(NamedTuple):
    name: str
    section: str
    country: str
    label: str
    price: str
    history: list[int]
    delay: int


class Item(NamedTuple):
    kind: str
    id: str = ""
    label: str = ""
    count: int = 0

    @property
    def selectable(self):
        return self.kind in {"pool", "disabled", "node", "auto", "fold"}


class ListView:
    """Selection is an item id, while scrolling counts physical rows."""

    def __init__(self):
        self.items = []
        self.index = 0
        self.offset = 0
        self.height = 0

    @property
    def item(self):
        return self.items[self.index] if self.items else Item("empty")

    def replace(self, items, preferred=None):
        previous = self.item
        self.items = items
        choices = [i for i, row in enumerate(items) if row.selectable]
        if choices:
            index = next((i for i in choices if items[i].id == preferred), None)
            if index is None:
                identity = (previous.kind, previous.id)
                index = next((i for i in choices if (items[i].kind, items[i].id) == identity), choices[0])
            self.index = index
        else:
            self.index = 0
        self.reveal()

    def move(self, action):
        choices = [i for i, row in enumerate(self.items) if row.selectable]
        if not choices or self.index not in choices:
            return
        step = max(1, self.height // 2)
        position = choices.index(self.index)
        target = {
            "up": position - 1,
            "down": position + 1,
            "first": 0,
            "last": len(choices) - 1,
            "page-up": position - step,
            "page-down": position + step,
        }[action]
        self.index = choices[max(0, min(target, len(choices) - 1))]
        self.reveal()

    def reveal(self):
        if not self.height:
            return
        self.offset = min(self.offset, self.index)
        if self.index >= self.offset + self.height:
            self.offset = self.index - self.height + 1
        self.offset = max(0, min(self.offset, len(self.items) - self.height))

    def visible(self, height):
        self.height = max(1, height)
        self.reveal()
        return enumerate(self.items[self.offset : self.offset + height], self.offset)

    def scrollbar(self, row):
        total = len(self.items)
        if total <= self.height:
            return Span(" ")
        length = max(1, self.height * self.height // total)
        start = round((self.height - length) * self.offset / (total - self.height))
        return Span("┃", "accent") if start <= row < start + length else Span("│", "line")


class ModalRule:
    """A horizontal rule that joins the modal's outer border."""


RULE = ModalRule()
MOVE_KEYS = {
    "j": "down",
    "k": "up",
    "down": "down",
    "up": "up",
    "pagedown": "page-down",
    "pageup": "page-up",
    "g": "first",
    "G": "last",
}
ACTION_ICONS = {
    "use": "󰄬",
    "search": "󰍉",
    "mark": "󰄬",
    "visual": "󰗧",
    "star": "󰓎",
    "copy": "󰗧",
    "keep-local": "󰃢",
    "all": "󰑓",
    "one": "󰑓",
    "check-gemini": "󰛨",
    "gemini-filter": "󰈲",
    "mark-gemini": "󰄬",
    "details": "󰋽",
    "delete": "󰆴",
    "visibility": "󰀘",
    "manage-pool": "󰒓",
    "default-order": "󰓩",
    "update": "󰑓",
    "add-link": "󰌷",
    "import": "󰐕",
    "add-sub": "󰇮",
    "remove-sub": "󰆴",
    "info": "󰖂",
    "speed": "󰓅",
    "ipv6": "󰍎",
    "stop": "󰐥",
    "help": "󰘥",
    "quit": "󰐥",
}


class ModalItem(NamedTuple):
    id: str
    title: str
    detail: str = ""
    badge: str = ""
    icon: str = ""
    role: str = "fg"
    action: Callable[[], object] | None = None
    detail_role: str = "muted"


class ListModal:
    def __init__(self, title, rows=(), *, load=None, preferred=None, filterable=False, hints=None, stats=()):
        self.title = title
        self.stats = stats
        self.rows = rows
        self.load = load
        self.filterable = filterable
        self.query = ""
        self.typing = False
        self.view = ListView()
        self.entries = {}
        self.shortcuts = {}
        self.hints = hints or (("j/k", "move"), ("⏎", "open"), ("Esc", "back"))
        self.refresh(preferred)

    @property
    def selection(self):
        return self.entries.get(self.view.item.id)

    def refresh(self, preferred=None):
        if self.load:
            self.rows = self.load()
        self.filter(preferred)

    def filter(self, preferred=None):
        query = self.query.casefold()
        self.entries = {}
        items = []
        for row in self.rows:
            if row is RULE:
                if not query:
                    items.append(Item("rule"))
            elif query in " ".join((row.title, row.detail, row.badge)).casefold():
                self.entries[row.id] = row
                items.append(Item("node", row.id))
        self.view.replace(items, preferred)

    def key(self, menu, key):
        if key in {"esc", "ctrl+c"}:
            menu.pop()
        elif key in self.shortcuts:
            self.shortcuts[key]()
        elif key in MOVE_KEYS and (
            len(key) > 1 or not self.filterable or (key in {"j", "k"} and not self.typing)
        ):
            self.view.move(MOVE_KEYS[key])
        elif key == "enter" and self.selection and self.selection.action:
            self.selection.action()
        elif self.filterable:
            if key == "/" and not self.typing:
                self.typing = True
            elif key in {"backspace", "ctrl+u"}:
                self.query = self.query[:-1] if key == "backspace" else ""
                self.typing = bool(self.query)
                self.filter()
            elif key == "space" or len(key) == 1:
                self.typing = True
                self.query += " " if key == "space" else key
                self.filter()


class CardModal:
    def __init__(self, title, content, *, actions=None, hints=(("Esc", "close"),)):
        self.title = title
        self.content = content
        self.actions = actions or {}
        self.hints = hints
        self.offset = 0
        self.height = 1
        self.total = 0
        self.pending = False

    def key(self, menu, key):
        if key in {"esc", "ctrl+c"}:
            menu.pop()
        elif key in self.actions:
            self.actions[key]()
        elif key in MOVE_KEYS:
            step = max(1, self.height - 1)
            limit = max(0, self.total - self.height)
            self.offset = max(
                0,
                min(
                    limit,
                    {
                        "up": self.offset - 1,
                        "down": self.offset + 1,
                        "page-up": self.offset - step,
                        "page-down": self.offset + step,
                        "first": 0,
                        "last": limit,
                    }[MOVE_KEYS[key]],
                ),
            )


class FormModal:
    def __init__(self, title, fields, submit, *, note=""):
        self.title = title
        self.labels = [label for label, _, _ in fields]
        self.values = [value for _, value, _ in fields]
        self.placeholders = [placeholder for _, _, placeholder in fields]
        self.cursors = [len(value) for value in self.values]
        self.submit = submit
        self.note = note
        self.error = ""
        self.edited = set()
        self.index = 0
        self.view = ListView()
        self.view.replace([Item("node", str(i)) for i in range(len(fields))])

    def key(self, menu, key):
        index = self.index
        if key in {"esc", "ctrl+c"}:
            menu.pop()
        elif key == "enter" and index == len(self.values) - 1:
            self.submit(*(value.strip() for value in self.values))
        elif key in {"tab", "backtab", "enter", "up", "down"}:
            direction = -1 if key in {"up", "backtab"} else 1
            self.index = (index + direction) % len(self.values)
            self.view.index = self.index
        else:
            value = self.values[index]
            cursor = self.cursors[index]
            if key == "ctrl+v":
                self.edited.add(index)
                menu.paste_form(self, index, cursor)
                return
            match key:
                case "left":
                    cursor = max(0, cursor - 1)
                case "right":
                    cursor = min(len(value), cursor + 1)
                case "home":
                    cursor = 0
                case "end":
                    cursor = len(value)
                case "backspace" if cursor:
                    value = value[: cursor - 1] + value[cursor:]
                    cursor -= 1
                case "delete-key":
                    value = value[:cursor] + value[cursor + 1 :]
                case "ctrl+u":
                    value, cursor = "", 0
                case _ if key == "space" or len(key) == 1:
                    char = " " if key == "space" else key
                    value = value[:cursor] + char + value[cursor:]
                    cursor += 1
            if value != self.values[index]:
                self.edited.add(index)
                self.error = ""
            self.values[index], self.cursors[index] = value, cursor


class OrderModal(ListModal):
    def __init__(self, menu):
        self.menu = menu
        st = menu.state
        self.options = pools.fallback_routes(st.proxies, runtime=True)
        self.original = [route for route in st.rec("MAIN").get("all") or [] if route in self.options]
        self.routes = [*self.original, *(route for route in self.options if route not in self.original)]
        self.included = set(self.original)
        self.warning = ""
        super().__init__(
            "Fallback order",
            load=self.order_rows,
            hints=(
                ("j/k", "move"),
                ("J/K", "reorder"),
                ("Space", "toggle"),
                ("⏎", "save"),
                ("Esc", "cancel"),
            ),
        )

    def order_rows(self):
        st = self.menu.state
        rows = []
        rank = 0
        for route in self.routes:
            active = route in self.included
            rank += active
            delay = display.mode_ping(st, route)[-1]
            number = f"{rank}." if active else ""
            rows.append(
                ModalItem(
                    route,
                    f"{number:>3}  {self.options[route]}",
                    delay.text.strip(),
                    icon="[●]" if active else "[○]",
                    role="ok" if active else "muted",
                    detail_role=delay.role or "muted",
                )
            )
        return rows

    def key(self, menu, key):
        self.warning = ""
        row = self.selection
        if row and key in {"J", "K", "shift+up", "shift+down"}:
            index = self.routes.index(row.id)
            other = index + (-1 if key in {"K", "shift+up"} else 1)
            if 0 <= other < len(self.routes):
                self.routes[index], self.routes[other] = self.routes[other], self.routes[index]
                self.refresh(row.id)
        elif row and key == "space":
            if self.included == {row.id}:
                self.warning = "Keep at least one pool in the fallback order."
            else:
                self.included.symmetric_difference_update({row.id})
                self.refresh(row.id)
        elif key == "enter":
            order = [route for route in self.routes if route in self.included]
            if order and order != self.original:
                menu.save_order(self, order)
            else:
                self.warning = "Fallback order is unchanged."
        else:
            super().key(menu, key)


class SpeedModal:
    title = "Speed test"

    def __init__(self):
        self.node = ""
        self.cancel = None
        self.transferred = 0
        self.elapsed = 0.0
        self.started = None
        self.running = False
        self.verdict = ""
        self.role = "accent"

    def key(self, menu, key):
        if key in {"esc", "ctrl+c"}:
            menu.pop()
        elif key == "r":
            menu.measure_speed(self)


class Confirm(NamedTuple):
    title: str
    detail: str
    yes: str
    reply: Callable[[bool], object]
    danger: bool = False


class BusyModal(NamedTuple):
    title: str
    done: Callable[[object, str], object] | None = None
    feedback: str = ""
    close: bool = False
