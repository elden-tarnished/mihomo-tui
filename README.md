<div align="center">

# mihomo-tui

**A fast, zero-framework terminal UI for [Mihomo (Clash Meta)](https://github.com/MetaCubeX/mihomo).**

[![CI](https://github.com/elden-tarnished/mihomo-tui/actions/workflows/ci.yml/badge.svg)](https://github.com/elden-tarnished/mihomo-tui/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Dependencies: PyYAML](https://img.shields.io/badge/deps-PyYAML%20only-informational.svg)](pyproject.toml)

Live latency sparklines · Isolated routing pools · Gemini GeoIP poison checks · Vim navigation · Telegram auto-refresh

<br>

![mihomo-tui main view in Tokyo Night](assets/main-view.png)

</div>

---

## Why mihomo-tui?

- **Instant & flicker-free** — pure Python rendering directly to raw ANSI with DEC synchronized updates (`?2026h/l`) and per-line diffing (~0.3 ms/frame, zero Textual/curses bloat).
- **Built for real proxy management** — live latency rounds, logarithmic 10-check sparklines, dead-node folding, throughput speed tests (`T`), and starred configs (`b`) protected from pruning.
- **Isolated routing pools** — organize nodes into independent pools (`n`), manage Telegram & HTTP subscription sources inline (`p`), and configure automatic failover order (`f`).
- **Gemini + YouTube GeoIP poison check (`c` / `C`)** — probes nodes in an isolated temporary Mihomo process without touching your active connection, catching both geo-blocks (`✗ IR`) and poisoned Google consumer GeoIP exits (`✗ GB*`).
- **Works everywhere** — runs directly in your terminal (`mihomo-tui`) or as a toggleable floating window (`mihomo-tui --window`), with built-in dark & WCAG-checked light themes and cross-platform clipboard support.

---

## Screenshots

### Cross-Pool Search & Inspector *(Catppuccin Mocha)*
Search across every pool by name, country code, source, star, or Gemini verdict (`/`), jump straight to any pool (`Tab`), or switch immediately (`Enter`).

![Cross-pool search in Catppuccin Mocha](assets/search.png)

### Inline Pool Sources & Quota Tracking *(Tokyo Night)*
Press `p` on any pool to inspect linked Telegram channels, HTTP subscriptions (with remaining quota and expiry), refresh status, and live member preview without leaving the dashboard.

![Inline pool sources panel](assets/pool-sources.png)

### Light Mode & Modal Dialogs *(Catppuccin Latte)*
Switch themes cleanly — light panels automatically enforce WCAG ≥ 4.5:1 text contrast across every status color.

![Fallback order modal in Catppuccin Latte](assets/light-modal.png)

---

## Installation

**Requirements:** Python 3.11+ and a running [Mihomo](https://github.com/MetaCubeX/mihomo) instance with `external-controller` enabled.

```bash
# Recommended: install with uv
uv tool install git+https://github.com/elden-tarnished/mihomo-tui

# Or with pipx
pipx install git+https://github.com/elden-tarnished/mihomo-tui

# Or with pip
pip install git+https://github.com/elden-tarnished/mihomo-tui
```

<details>
<summary>Optional extras (clipboard, Telegram scraping, Arch AUR)</summary>

- **Clipboard** (for `y` copy & `A` batch import): `wl-clipboard` (Wayland), `xclip`/`xsel` (X11), or `pbcopy`/`pbpaste` (macOS). Copy falls back to OSC 52 automatically.
- **Telegram auto-refresh**: install with `uv tool install "git+https://github.com/elden-tarnished/mihomo-tui[telegram]"` (or have `uv` available for the `telethon` worker).
- **Arch Linux**: see [`contrib/aur/PKGBUILD`](contrib/aur/PKGBUILD).

</details>

---

## Quick Start

```bash
# Launch directly in your current terminal
mihomo-tui

# Generate a starter config at ~/.config/mihomo-tui/config.toml
mihomo-tui init

# Open or toggle in a dedicated floating terminal window (kitty / foot / alacritty / wezterm)
mihomo-tui --window
```

---

## Keybindings

Press **`?`** anywhere inside the app for interactive, searchable help, or **`:`** for the command palette.

| Navigation | | Configs & Checks | |
| :--- | :--- | :--- | :--- |
| `j` / `k`, `↑` / `↓` | Move cursor | `r` / `t` | Re-test all / ping highlighted |
| `g` / `G`, `Ctrl+d/u` | Top / bottom / half-page | `T` | 2 MB live speed test |
| `h` / `l`, `Tab` | Switch Pools / Configs pane | `c` / `C` | Check Gemini / filter Gemini-ok |
| `Enter` | Activate route or toggle fold | `b` / `*` | Star config / starred-only view |
| `/` | Search across all pools | `v` / `V` | Mark / Vim visual range |
| `z` | Undo last route switch | `y` / `d` / `D` | Copy / delete / keep only marked |
| `Esc` / `q` | Clear filter or quit | `i` / `I` / `o` | Node details / VPN info / sort |

| Pools & Sources | | VPN & System | |
| :--- | :--- | :--- | :--- |
| `[` / `]` | Previous / next pool | `m` | Switch TUN ↔ local proxy port |
| `p` / `n` | Pool sources & actions / new pool | `6` | Toggle IPv6 through VPN |
| `u` / `U` | Refresh pool / update all subs | `F` | Switch to automatic Failover |
| `a` / `A` | Add share link / batch import | `X` | Stop Mihomo service |
| `s` / `S` | Add / remove subscription | `:` / `?` | Command palette / Help |
| `e` / `f` / `Space` | Telegram source / failover order / enable-disable pool | | |

---

## Configuration

Run `mihomo-tui init` to create `~/.config/mihomo-tui/config.toml`:

```toml
api = "127.0.0.1:9090"
group = "PROXY"
theme = "tokyo-night" # "tokyo-night", "catppuccin-mocha", or "catppuccin-latte"

# Optional overrides (env vars MIHOMO_API, MIHOMO_CONFIG, MIHOMO_TUI_THEME take precedence)
# config_path = "/etc/mihomo/config.yaml"
# secret_file = "~/.local/state/mihomo/api-secret"
# service = "mihomo.service"
# terminal = ["kitty", "--class", "mihomo-tui", "--title", "VPN"]
# exclude_filter = "📊|📆|⚠|x5"
# dns_policy_key = "+.ir"
```

---

## Deployment Modes

| Setup | How `mihomo-tui` works |
| :--- | :--- |
| **Remote / API-only** | Point `api` at any Mihomo controller. Browse, switch, ping, speed-test, and run Gemini checks with zero local config files. |
| **User-owned Mihomo** *(macOS / Linux user service)* | Set `MIHOMO_API` and `config_path` to your writable config. Edits validate with `mihomo -t` and reload via the REST API — no `sudo` needed. |
| **Linux system service (`mihomo.service`)** | Run `mihomo-tui install-admin` once for passwordless, least-privilege edits on `0600 mihomo:mihomo` configs (see below). |

<details>
<summary>How the optional Linux admin helper works</summary>

When `mihomo.service` owns `/etc/mihomo/config.yaml` (`0600`), running `mihomo-tui install-admin` builds an immutable, root-owned `python3 -I` zipapp at `/usr/local/libexec/mihomo-tui-admin` and installs `/etc/sudoers.d/mihomo-tui` allowing only:

1. `sudo -n -u mihomo /usr/local/libexec/mihomo-tui-admin --admin` — runs as `mihomo` (never `root`), verifies pre/post SHA-256 hashes of bounded config edits, validates with `mihomo -t`, prunes old backups, and replaces the file atomically.
2. `sudo -n /usr/bin/systemctl restart mihomo.service`

</details>

---

## Desktop Integration & Development

- **Hyprland**: copy [`contrib/hyprland.lua`](contrib/hyprland.lua) for `Super+X` toggle and floating window rules.
- **Systemd timer** *(scheduled Telegram refreshes)*: copy [`contrib/systemd/`](contrib/systemd/) into `~/.config/systemd/user/` and enable `mihomo-tui-telegram.timer`.

```bash
# Run linter & full test suite (unit + 21 property-based invariant tests + Mihomo/tmux integration)
ruff check src tests
python -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
