"""Format names, latency history, quotas and routing status for the picker."""

from __future__ import annotations

import contextlib
import functools
import re
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from . import routing, settings

if TYPE_CHECKING:
    from . import client


class Cell(NamedTuple):
    text: str
    role: str | None = None  # colour role (palette()); None = the row's own colour


# ── formatting ──────────────────────────────────────────────────────────────


def palette(path: Path | None = None, *, theme: str | None = None) -> dict[str, str]:
    """Resolve colour roles from a built-in theme or optional .rasi palette file."""
    theme_name = theme if theme is not None else settings.THEME_NAME
    base = settings.THEMES.get(theme_name, settings.FALLBACK)
    found: dict[str, str] = {}
    if path is not None or not theme_name:
        for p in [path] if path else [settings.THEME, settings.THEME_MODE]:
            with contextlib.suppress(OSError):
                found |= dict(re.findall(r"^\s*([\w-]+):\s*(#[0-9a-fA-F]{6})\b", p.read_text(), re.M))
    palette = {role: found.get(var, base[var]) for role, var in settings.ROLE_VARS.items()}
    # Muted text is used for controls and metadata, not just decoration.
    # Mix toward this theme's text color so light themes work as well.
    muted, fg = (bytes.fromhex(palette[key][1:]) for key in ("muted", "fg"))
    palette["muted"] = "#" + bytes((lo + hi) // 2 for lo, hi in zip(muted, fg, strict=True)).hex()
    # On light panels (e.g. Catppuccin Latte), pastel roles drop below 4.5:1; darken toward fg.
    if _luminance(palette["panel"]) > 0.5:
        for role in ("ok", "warn", "bad", "muted", "loc", "bar", "accent", "key"):
            palette[role] = _ensure_contrast(palette[role], palette["panel"], palette["fg"])
    return palette


def _luminance(hex_color: str) -> float:
    rgb = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _ensure_contrast(color: str, bg: str, toward: str, minimum: float = 4.5) -> str:
    if _contrast(color, bg) >= minimum:
        return color
    src = bytes.fromhex(color[1:])
    dst = bytes.fromhex(toward[1:])
    for step in range(1, 21):
        t = step / 20
        candidate = "#" + bytes(round(a + (b - a) * t) for a, b in zip(src, dst, strict=True)).hex()
        if _contrast(candidate, bg) >= minimum:
            return candidate
    return toward


@functools.lru_cache(maxsize=2048)
def split_name(name: str) -> tuple[str, str]:
    """'🔥🇹🇷 Turkay¹' → ('TR', 'Turkay¹'): the flag becomes a country code (one
    cell, no colour emoji), decoration emoji go; ZWNJ etc. in Persian stay."""
    if marker := settings.TELEGRAM_NODE.search(name):
        name = f"{name[: marker.start()]} · {marker[2][:4]}"
    flag = [c for c in name if 0x1F1E6 <= ord(c) <= 0x1F1FF]
    cc = "".join(chr(ord(c) - 0x1F1E6 + 65) for c in flag[:2])
    keep = "".join(
        c for c in name
        if not (0x1F1E6 <= ord(c) <= 0x1F1FF or ord(c) in (0xFE0E, 0xFE0F, 0x200D)
                or (unicodedata.category(c) == "So" and ord(c) >= 0x2300))
    )  # fmt: skip
    return cc, re.sub(r"\s+", " ", keep).strip(" -–—|·:") or name


def label(name: str) -> str:
    """'🍯🇹🇷 Turkay¹' → 'TR Turkay¹': country code + clean name, for menus and messages."""
    cc, clean = split_name(name)
    return f"{cc} {clean}" if cc else clean


def short_type(rec: dict) -> str:
    t = rec.get("type") or "?"
    return settings.TYPES.get(t, t.lower()[:6])


def hist(rec: dict) -> list[int]:
    return [h.get("delay", 0) for h in rec.get("history") or []][-10:]


def when(entry: dict) -> float:
    """A history entry's time as a Unix timestamp; 0 when unknown."""
    try:
        return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", entry["time"])).timestamp()
    except (KeyError, TypeError, ValueError, OverflowError):
        return 0


def dcol(d: int, fast: str = "ok") -> str | None:
    return None if d <= 0 else fast if d < settings.SLOW else "warn" if d < settings.VERY_SLOW else "bad"


def ms(d: int) -> str:
    return f"{d} ms" if d > 0 else "dead"


def ago(t: float) -> str:
    m = (time.time() - t) / 60
    return "just now" if m < 1 else f"{m:.0f} min ago" if m < 90 else f"{m / 60:.0f} h ago"


def spark(hs: list[int], dead: bool) -> list[Cell]:
    """The last 10 checks, oldest on the left, padded on the left. Bars are
    grey, yellow or red only when slow and stop at ▇ so a gap stays between
    rows; a failed check is a red ×. A row that is dead now is all muted, its
    failures shown as ·."""
    cells = [Cell(" " * (10 - len(hs)))]
    for d in hs:
        if d <= 0:
            cells.append(Cell("·", "muted") if dead else Cell("×", "bad"))
        else:
            level = min(sum(d >= s for s in settings.STEPS), len(settings.BARS) - 2)
            cells.append(Cell(settings.BARS[level], "muted" if dead else dcol(d, fast="bar")))
    return cells


def quota(prov: dict) -> tuple[str, bool] | None:
    """'23.7 GiB · 19 days left' and whether that is low, for a subscription."""
    s = prov.get("subscriptionInfo") or {}
    if not s.get("Total"):
        return None
    left = (s["Total"] - s.get("Upload", 0) - s.get("Download", 0)) / 2**30
    days = (s["Expire"] - time.time()) / 86400 if s.get("Expire") else None
    text = f"{left:.1f} GiB" + (f" · {days:.0f} days left" if days is not None else "")
    return text, left < 5 or (days is not None and days < 3)


@functools.lru_cache(maxsize=4096)
def _unicode_width(text: str) -> int:
    cat, eaw = unicodedata.category, unicodedata.east_asian_width
    return sum(0 if cat(c) in ("Mn", "Me", "Cf") else 2 if eaw(c) in "WF" else 1 for c in text)


def width(text: str) -> int:
    """Terminal cells: wide characters 2, combining marks and ZWNJ & co 0."""
    return len(text) if text.isascii() else _unicode_width(text)


def cut(text: str, cells: int) -> str:
    if cells <= 0:
        return ""
    if width(text) <= cells:
        return text
    while text and width(text) > cells - 1:
        text = text[:-1]
    return text + "…"


@functools.lru_cache(maxsize=2048)
def cost(name: str) -> tuple[str, str]:
    """'تانل¹ – ترکیه (2x ضریب)' → ('تانل¹ – ترکیه', '×2'): the price multiplier
    panels write into names becomes a tag of its own."""
    m = settings.COST_RE.search(name)
    if not m:
        return name, ""
    return re.sub(r"\s+", " ", settings.COST_RE.sub(" ", name, count=1)).strip(
        " -–—"
    ), f"×{m.group(1) or m.group(2)}"


def section(st: client.State, name: str) -> str:
    """mode (MAIN/HAND/AUTO), hand (links, manual, config nodes) or the
    subscription a node comes from."""
    if st.is_group(name):
        return "mode"
    prov = st.rec(name).get("provider-name")
    if prov in st.pool_links:
        return routing.pool_route(st.pool_links[prov])
    return (
        settings.HAND if prov in (None, settings.NODES_PROVIDER) or routing.is_link_provider(prov) else prov
    )


def live_delay(d: int) -> Cell:
    """'dead', '> 2.5 s' (ran into the live timeout: not a measurement) or ms."""
    if d <= 0:
        return Cell("dead".rjust(7), "muted")
    if d >= settings.LIVE_TIMEOUT:
        return Cell(f"> {settings.LIVE_TIMEOUT / 1000:g} s".rjust(7), "warn")
    return Cell(f"{d} ms".rjust(7), dcol(d))


def in_use(st: client.State) -> list[Cell]:
    """The header's first line: the node traffic uses, its delay, the route."""
    chain = st.chain()
    end = chain[-1]
    hs = hist(st.rec(end))
    d = hs[-1] if hs else 0
    delay = live_delay(d)
    cells = [Cell("In use  ", "muted"), Cell(label(end), "strong"), Cell(" · ", "muted"),
             delay._replace(text=delay.text.strip(), role=delay.role if d > 0 else "bad")]  # fmt: skip
    if len(chain) > 2:
        route = dict.fromkeys(pool_label(group) for group in chain[1:-1])
        cells.append(Cell("   via " + " › ".join(route), "muted"))
    return cells


def pool_health(st: client.State, route: str) -> list[Cell]:
    """Reachability and best delay from the latest check of each pool config."""
    members = set(st.rec(route).get("all") or []).intersection(st.nodes)
    if not members:
        return [Cell("empty", "muted")]
    checked = [history[-1] for name in members if (history := hist(st.rec(name)))]
    reachable = [delay for delay in checked if delay > 0]
    if not reachable:
        return [Cell("down", "bad")] if len(checked) == len(members) else [Cell("pending", "muted")]
    delay = min(reachable)
    count = f"{len(reachable)}/{len(members)}"
    if len(count) > 7:
        count = f"{100 * len(reachable) // len(members)}%"
    return [
        Cell(count, "ok" if len(reachable) == len(members) else "warn"),
        Cell(f" {delay} ms", dcol(delay)),
    ]


def mode_ping(st: client.State, route: str) -> list[Cell]:
    """Show the last measured delay of the route this mode currently uses."""
    selected = st.chain(route)[-1]
    if selected in {"COMPATIBLE", "REJECT", "REJECT-DROP"}:
        return [Cell("empty", "muted")]
    history = hist(st.rec(selected))
    if not history:
        return [Cell("pending", "muted")]
    delay = history[-1]
    return [Cell(f"{delay} ms", dcol(delay))] if delay > 0 else [Cell("down", "bad")]


def pool_label(route: str) -> str:
    if route.startswith("Pool Auto · "):
        return route.removeprefix("Pool Auto · ")
    return settings.POOL_LABELS.get(route, route.removeprefix(settings.POOL_PREFIX))
