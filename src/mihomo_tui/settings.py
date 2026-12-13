"""Resolve paths, config.toml settings, environment overrides and picker defaults."""

from __future__ import annotations

import contextlib
import os
import re
import tomllib
from pathlib import Path

HOME = Path.home()
XDG_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
XDG_STATE = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state")
APP_CONFIG = Path(os.environ.get("MIHOMO_TUI_CONFIG") or XDG_CONFIG / "mihomo-tui/config.toml")


def _load_app_config(path: Path) -> dict:
    with contextlib.suppress(OSError, ValueError):
        data = tomllib.loads(path.read_text())
        if isinstance(data, dict):
            return data
    return {}


_CFG = _load_app_config(APP_CONFIG)


def _cfg_str(env: str, key: str, default: str) -> str:
    return os.environ.get(env) or str(_CFG.get(key) or default)


def _cfg_path(env: str, key: str, default: str | Path) -> Path:
    raw = os.environ.get(env) or _CFG.get(key)
    return Path(os.path.expanduser(str(raw))) if raw else Path(default)


# API-reload mode (no sudo/systemctl): enabled by MIHOMO_API env var or `reload = "api"` in config.toml.
TEST_INSTANCE = bool(os.environ.get("MIHOMO_API")) or str(_CFG.get("reload") or "").lower() == "api"
API = _cfg_str("MIHOMO_API", "api", "127.0.0.1:9090")
GROUP = _cfg_str("MIHOMO_GROUP", "group", "PROXY")
SERVICE = _cfg_str("MIHOMO_SERVICE", "service", "mihomo.service")
_DEFAULT_SECRET = (
    XDG_STATE / "mihomo-tui/api-secret"
    if (XDG_STATE / "mihomo-tui/api-secret").exists()
    else XDG_STATE / "mihomo/api-secret"
)
SECRET_FILE = _cfg_path("MIHOMO_SECRET_FILE", "secret_file", _DEFAULT_SECRET)
CONF = _cfg_path("MIHOMO_CONFIG", "config_path", "/etc/mihomo/config.yaml")
LINKS = _cfg_path("MIHOMO_LINKS", "links_path", CONF.parent / "providers/links.txt")
NODES = _cfg_path("MIHOMO_NODES", "nodes_path", CONF.parent / "providers/nodes.yaml")
ADMIN = _cfg_path("MIHOMO_ADMIN_HELPER", "admin_helper", "/usr/local/libexec/mihomo-tui-admin")
ADMIN_FILES = {
    "config": Path("/etc/mihomo/config.yaml"),
    "links": Path("/etc/mihomo/providers/links.txt"),
    "nodes": Path("/etc/mihomo/providers/nodes.yaml"),
}
LINKS_PROVIDER, NODES_PROVIDER = "links", "manual"
POOL_PREFIX = "Pool · "
POOL_PROVIDER_RE = re.compile(r"pool-links-[a-f0-9]{16}")
POOL_FILE_RE = re.compile(r"(pool-links-[a-f0-9]{16})(?:-[a-f0-9]{32})?\.txt")
SUB_GROUPS = ("AUTO", GROUP)  # groups a new subscription is added to
EXCLUDE_FILTER = _cfg_str("MIHOMO_EXCLUDE_FILTER", "exclude_filter", "📊|📆|⚠|x5")
DNS_POLICY_KEY = _cfg_str("MIHOMO_DNS_POLICY_KEY", "dns_policy_key", "+.ir")
TEST_URL = _cfg_str("MIHOMO_TEST_URL", "test_url", "https://www.gstatic.com/generate_204")
# Exit IP and speed test endpoints (overridable in config.toml or env).
TRACE_URL = _cfg_str("MIHOMO_TRACE_URL", "trace_url", "https://www.cloudflare.com/cdn-cgi/trace")
SPEED_BYTES = 2_000_000
SPEED_URL = _cfg_str(
    "MIHOMO_SPEED_URL", "speed_url", f"https://speed.cloudflare.com/__down?bytes={SPEED_BYTES}"
)
DEFAULT_PROXY_PORT = 7890
MIN_PROXY_PORT, MAX_PROXY_PORT = 1024, 65535
THEME_NAME = os.environ.get("MIHOMO_TUI_THEME") or str(_CFG.get("theme") or "")
THEME = _cfg_path("MIHOMO_TUI_THEME_FILE", "theme_file", XDG_CONFIG / "rofi/theme-colors.rasi")
THEME_MODE = HOME / ".local/state/theme/rofi.rasi"
TERMINAL_CMD: list[str] | None = (
    [str(part) for part in _CFG["terminal"]]
    if isinstance(_CFG.get("terminal"), list) and _CFG["terminal"]
    else None
)
HERE = Path(__file__).resolve().parent.parent
RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"

# Keybinds often omit SUDO_ASKPASS; use a sibling askpass helper when present.
if not TEST_INSTANCE and not os.environ.get("SUDO_ASKPASS") and (HERE / "sudo-askpass").exists():
    os.environ["SUDO_ASKPASS"] = str(HERE / "sudo-askpass")
SUDO = [] if TEST_INSTANCE else ["sudo", "-A"] if os.environ.get("SUDO_ASKPASS") else ["sudo"]

LINK_RE = re.compile(
    r"^(ss|ssr|vmess|vless|trojan|hysteria|hysteria2|hy2|hysteria2\+realm|hy2\+realm|tuic|anytls"
    r"|mierus|socks|socks5|socks5h)://.+"
)
URI_RE = re.compile(r"(?<![\w+.-])[a-z][a-z0-9+.-]*://[^\s<>\x00-\x1f]+", re.I)
FLAG_RE = re.compile(r"[\U0001F1E6-\U0001F1FF]{2}")
IMPORT_BYTES = 2 * 1024 * 1024
IMPORT_LIMIT = 500
LIBRARY = (
    CONF.parent
    if TEST_INSTANCE
    else Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state") / "mihomo"
) / "pick-groups.json"
_DEFAULT_LIBRARY = LIBRARY
_DEFAULT_STARS = LIBRARY.with_name("pick-stars.json")
STARS = _DEFAULT_STARS
TELEGRAM_SOURCES = LIBRARY.with_name("pick-telegram.json")
TELEGRAM_TIMER = "mihomo-tui-telegram.timer"
TELEGRAM_NODE = re.compile(r" · tg-([a-f0-9]{16})-([a-f0-9]{12})$")
GEMINI_URL = os.environ.get("MIHOMO_GEMINI_URL", "https://gemini.google.com/")
GEMINI_YT_URL = os.environ.get("MIHOMO_GEMINI_YT_URL", "https://www.youtube.com/premium")
GEMINI_CACHE = LIBRARY.with_name("pick-gemini.json")
GEMINI_TIMEOUT = float(os.environ.get("MIHOMO_GEMINI_TIMEOUT") or 8)
GEMINI_WORKERS = max(1, min(16, int(os.environ.get("MIHOMO_GEMINI_WORKERS") or 8)))
GEMINI_MAX_AGE = 1800  # 30 minutes
GEMINI_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
GEMINI_SOCS_COOKIE = "SOCS=CAESHAgBEhJnd3NfMjAyMzA4MTAtMF9SQzIaAmVuIAEaBgiAo_CmBg"
# Absent from Google's Gemini web allowlist (plus CN, which is Workspace-only).
GEMINI_BLOCKED_CC2 = frozenset({"AF", "BV", "BY", "CN", "CU", "IR", "KP", "RU", "SY"})
GEMINI_BLOCKED_CC3 = frozenset({"AFG", "BLR", "BVT", "CHN", "CUB", "IRN", "PRK", "RUS", "SYR"})
GEMINI_CC3_TO_CC2 = {
    "AFG": "AF",
    "BLR": "BY",
    "BVT": "BV",
    "CHN": "CN",
    "CUB": "CU",
    "IRN": "IR",
    "PRK": "KP",
    "RUS": "RU",
    "SYR": "SY",
}
GEMINI_UNSUPPORTED_RE = re.compile(
    r"gemini\s+(?:isn['’]t|is\s+not)\s+currently\s+supported\s+in\s+your\s+(?:country|location)",
    re.I,
)
GEMINI_CC2_RE = re.compile(r'"vXmutd"\s*:\s*"%\.@\.\\"([A-Z]{2})\\"')
GEMINI_CC3_RE = re.compile(r',2,1,200,"([A-Z]{3})"')
GEMINI_YT_GL_RE = re.compile(r'"INNERTUBE_CONTEXT_GL"\s*:\s*"([A-Z]{2})"')
GEMINI_YT_CC_RE = re.compile(r'"countryCode"\s*:\s*"([A-Z]{2})"')
# Official YouTube Premium locations (support.google.com/youtube/answer/6307365),
# excluding countries already in GEMINI_BLOCKED_CC2. If signed-out Gemini reports
# one of these countries yet YouTube Premium says "not available in your country"
# with no countryCode, Google's consumer GeoIP has poisoned the exit IP.
GEMINI_YT_PREMIUM_CC2 = frozenset({
    "AE", "AR", "AS", "AT", "AU", "AW", "AZ", "BA", "BD", "BE", "BG", "BH", "BM", "BO", "BR", "CA", "CH",
    "CL", "CO", "CR", "CY", "CZ", "DE", "DK", "DO", "DZ", "EC", "EE", "EG", "ES", "FI", "FR", "GB", "GE",
    "GF", "GH", "GP", "GR", "GT", "GU", "HK", "HN", "HR", "HU", "ID", "IE", "IL", "IN", "IQ", "IS", "IT",
    "JM", "JO", "JP", "KE", "KH", "KR", "KW", "KY", "KZ", "LA", "LB", "LI", "LK", "LT", "LU", "LV", "LY",
    "MA", "MK", "MP", "MT", "MX", "MY", "NG", "NI", "NL", "NO", "NP", "NZ", "OM", "PA", "PE", "PF", "PG",
    "PH", "PK", "PL", "PR", "PT", "PY", "QA", "RE", "RO", "RS", "SA", "SE", "SG", "SI", "SK", "SN", "SV",
    "TC", "TH", "TN", "TR", "TW", "TZ", "UA", "UG", "US", "UY", "VE", "VI", "VN", "YE", "ZA", "ZW",
})  # fmt: skip
SUB_RE = re.compile(r"^https?://[^/\s]+/\S+$")

GROUP_TYPES = {"Selector", "URLTest", "Fallback", "LoadBalance", "Relay"}
TYPES = {
    "Shadowsocks": "ss", "ShadowsocksR": "ssr", "Vmess": "vmess", "Vless": "vless", "Trojan": "trojan",
    "Hysteria": "hy", "Hysteria2": "hy2", "Tuic": "tuic", "WireGuard": "wg", "Ssh": "ssh",
    "Socks5": "socks", "Http": "http", "AnyTLS": "anytls", "Mieru": "mieru", "Snell": "snell",
    "Direct": "direct", "Reject": "reject",
    "Fallback": "fallback", "URLTest": "url-test", "LoadBalance": "load-balance", "Selector": "select",
    "Relay": "relay",
}  # fmt: skip

# Sparkline: the last 10 checks, ~logarithmic steps (▁ < 60 ms … █ ≥ 500 ms),
# so most of the height goes where delays live; linear 75 ms steps drew every
# 60–150 ms node as a flat line while one spike filled the cell.
BARS = "▁▂▃▄▅▆▇█"
STEPS = (60, 90, 130, 180, 250, 350, 500)
# Slow = yellow, very slow = red, for the delay and the bars alike. ~300 ms is
# normal for Iran → Europe relays, so colour starts above that.
SLOW, VERY_SLOW = 400, 800
# The live menu: a round tests every node at once, then waits LIVE_EVERY s
# (after it ends, so rounds never overlap). A node that hasn't answered in
# LIVE_TIMEOUT ms counts as dead: dead nodes are what makes a round long.
# Each result also lands in mihomo's history, so while the menu is open the
# bars show the last ~minute instead of the last 15-min checks.
LIVE_EVERY = float(os.environ.get("MIHOMO_PICK_LIVE_EVERY") or 5)  # the tests make it short
LIVE_TIMEOUT = int(os.environ.get("MIHOMO_PICK_LIVE_TIMEOUT") or 2500)
WINDOW_CLASS = "mihomo-tui"  # hyprland.lua floats and sizes it

# Colour roles → variables of rofi's theme-colors.rasi, read at run time so
# every menu shares one palette; the values below only apply when it's missing.
ROLE_VARS = {
    "ok": "green", "warn": "yellow", "bad": "red", "muted": "muted", "loc": "cyan", "bar": "muted-hi",
    "accent": "accent", "panel": "panel", "line": "line", "fg": "fg",
    "panel_alt": "panel-alt", "key": "yellow",
}  # fmt: skip
THEMES: dict[str, dict[str, str]] = {
    "tokyo-night": {
        "green": "#9ece6a", "yellow": "#e0af68", "red": "#f7768e",
        "muted": "#565f89", "cyan": "#7dcfff", "muted-hi": "#737aa2",
        "accent": "#7aa2f7", "panel": "#292e42", "line": "#3b4261", "fg": "#c0caf5",
        "panel-alt": "#1f2335",
    },
    "catppuccin-mocha": {
        "green": "#a6e3a1", "yellow": "#f9e2af", "red": "#f38ba8",
        "muted": "#7f849c", "cyan": "#89dceb", "muted-hi": "#9399b2",
        "accent": "#cba6f7", "panel": "#313244", "line": "#6c7086", "fg": "#cdd6f4",
        "panel-alt": "#181825",
    },
    "catppuccin-latte": {
        "green": "#40a02b", "yellow": "#df8e1d", "red": "#d20f39",
        "muted": "#8c8fa1", "cyan": "#04a5e5", "muted-hi": "#7c7f93",
        "accent": "#8839ef", "panel": "#ccd0da", "line": "#9ca0b0", "fg": "#4c4f69",
        "panel-alt": "#e6e9ef",
    },
}  # fmt: skip
FALLBACK = THEMES["tokyo-night"]

POOL_LABELS = {"MAIN": "Failover", "HAND": "Local", "AUTO": "Subscriptions"}
BUILTIN_POOLS = ("HAND", "AUTO")
AUTO_ROW = "+/auto"
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
HAND = "hand"  # section of the links/manual providers and config nodes
FOLD_AT = 3  # a subscription's dead nodes fold into one row from this many
COST_RE = re.compile(r"\(\s*(?:x\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*x)(?![\w.])[^)]*\)", re.I)
