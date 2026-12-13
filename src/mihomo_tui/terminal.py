"""Handle terminal modes, text layout and screen updates."""

from __future__ import annotations

import contextlib
import sys
import termios
import textwrap
import tty
from typing import NamedTuple

from . import common, display, routing, settings


class Span(NamedTuple):
    text: str
    role: str = "fg"
    bold: bool = False
    background: str = ""


def fit(text, width):
    if width <= 0:
        return ""
    if display.width(text) <= width:
        return text
    remaining = width - 1
    for index, char in enumerate(text):
        remaining -= display.width(char)
        if remaining < 0:
            return text[:index] + "…"
    return text


def cells(spans):
    return sum(display.width(span.text) for span in spans)


def fixed(spans, width, *, background="", fill=" ", role="line"):
    """Pad a styled line to its allotted cells, retaining the span colors."""
    line = []
    left = width
    for span in spans:
        if left <= 0:
            break
        text = fit(span.text, left)
        line.append(span._replace(text=text, background=background or span.background))
        left -= display.width(text)
    if left > 0:
        line.append(Span(fill * left, role, background=background))
    return line


def slice_line(spans, start, end):
    """Clip at an overlay edge, blanking any wide glyph split by the edge."""
    result = []
    position = 0
    for span in spans:
        last = position + display.width(span.text)
        if position >= end:
            break
        if start <= position and last <= end:
            result.append(span)
        elif last > start:
            text = []
            kept_base = False
            for char in span.text:
                width = display.width(char)
                overlap = min(position + width, end) - max(position, start)
                if overlap > 0:
                    if overlap == width:
                        text.append(char)
                        kept_base = True
                    else:
                        text.append(" " * overlap)
                        kept_base = False
                elif width == 0 and kept_base and start < position <= end:
                    text.append(char)
                position += width
                if position > end:
                    break
            result.append(span._replace(text="".join(text)))
        position = last
    return result


def clean(value):
    return common.menu_text(str(value))


def friendly_provider(st, pname):
    if pname in st.pool_links:
        return f"{st.pool_links[pname]} (pool)"
    for name in routing.archived_pool_names(st):
        if routing.pool_key(name) == pname:
            return f"{name} (disabled pool)"
    if pname == settings.LINKS_PROVIDER:
        return "Local (links)"
    if pname == settings.NODES_PROVIDER:
        return "Local (manual)"
    return pname


def wrap_text(text, width):
    width = max(1, width)
    for part in str(text).splitlines() or [""]:
        for line in textwrap.wrap(clean(part), width) or [""]:
            if display.width(line) <= width:
                yield line
                continue
            buffer, used = [], 0
            for char in line:
                char_width = display.width(char)
                if buffer and used + char_width > width:
                    yield "".join(buffer)
                    buffer, used = [], 0
                buffer.append(char)
                used += char_width
            if buffer:
                yield "".join(buffer)


def text_rows(text, width, role="fg"):
    return [[Span("  " + line, role)] for line in wrap_text(text, width - 4)]


def metadata_rows(fields, width):
    label_width = max(display.width(label) for label, _ in fields)
    prefix = 4 + label_width
    result = []
    for label, value in fields:
        span = value if isinstance(value, Span) else Span(str(value))
        for number, line in enumerate(wrap_text(span.text, width - prefix - 2)):
            key = ("  " + label.ljust(label_width) + "  ") if number == 0 else " " * prefix
            result.append([Span(key, "muted"), span._replace(text=line)])
    return result


class Terminal:
    """Paint changed lines as a single DEC synchronized update."""

    def __init__(self, palette):
        self.fd = sys.stdin.fileno()
        self.output = sys.stdout
        self.saved = termios.tcgetattr(self.fd)
        self.fg = {key: self.rgb(value, 38) for key, value in palette.items()}
        self.bg = {key: self.rgb(value, 48) for key, value in palette.items()}
        self.previous = {}
        self.cursor = None

    @staticmethod
    def rgb(hex_color, plane):
        red, green, blue = bytes.fromhex(hex_color[1:])
        return f"{plane};2;{red};{green};{blue}"

    def write(self, text):
        self.output.write(text)
        self.output.flush()

    @contextlib.contextmanager
    def alternate(self):
        try:
            tty.setraw(self.fd)
            self.previous.clear()
            self.cursor = None
            self.write("\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0;49m\x1b[2J")
            yield
        finally:
            try:
                self.write("\x1b[?2026l\x1b[0;49m\x1b[?7h\x1b[?25h\x1b[?1049l")
            finally:
                termios.tcsetattr(self.fd, termios.TCSANOW, self.saved)

    def paint(self, frame, cursor):
        updated = {i: tuple(line) for i, line in enumerate(frame, 1)}
        changes = [(i, line) for i, line in updated.items() if self.previous.get(i) != line]
        if not changes and cursor == self.cursor:
            return
        output = ["\x1b[?2026h\x1b[?25l"]
        for row, spans in changes:
            output.append(f"\x1b[{row};1H")
            last_style = None
            for text, role, bold, background in spans:
                if not text:
                    continue
                style = (role, bold, background)
                if style != last_style:
                    weight = 1 if bold else 22
                    output.append(f"\x1b[{weight}m\x1b[{self.fg[role]}m\x1b[{self.bg.get(background, '49')}m")
                    last_style = style
                output.append(text)
        output.append("\x1b[0;49m")
        if cursor is not None:
            row, col = cursor
            output.append(f"\x1b[{row + 1};{col + 1}H\x1b[?25h")
        output.append("\x1b[?2026l")
        self.write("".join(output))
        self.previous, self.cursor = updated, cursor
