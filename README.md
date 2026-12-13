# mihomo-tui

A fast, zero-framework terminal UI for [Mihomo (Clash Meta)](https://github.com/MetaCubeX/mihomo) written in Python with only `PyYAML` as a runtime dependency.

Built for speed, Vim-first navigation, and censorship-resilient proxy management.

## Features

- **Zero-framework synchronized TUI** — renders directly to raw terminal ANSI using DEC Mode 2026 synchronized updates with per-line diffing (~0.3 ms/frame, no flicker, no Textual/curses bloat).
- **Live latency & sparklines** — continuous background latency rounds with logarithmic 10-check sparklines, automatic dead-node folding, and live throughput speed tests (`T`).
- **Isolated routing pools** — create independent pools (`n`), switch/inspect sources inline (`p`), set failover priority (`f`), archive/restore pools (`Space`), or clear pools while keeping starred configs.
- **Starred configs (`b`) & Vim visual marking (`v` / `V`)** — pin favorite nodes to the top, protect them from pruning/refreshes, and yank (`y`), delete (`d`), or keep-only-marked (`D`) in bulk.
- **Two-stage Gemini + YouTube GeoIP poison check (`c` / `C`)** — probes candidate nodes through an isolated temporary Mihomo process without touching your active connection, cross-checking `gemini.google.com` against `youtube.com/premium` to catch poisoned consumer GeoIP exits.
- **Batch clipboard import (`A`) & subscriptions (`s` / `S` / `U`)** — validates raw share links (`vless`, `vmess`, `trojan`, `ss`, `hy2`, `tuic`, etc.) through the installed Mihomo core, deduplicates by connection parameters, preserves YAML comments, and isolates subscription caches per pool.
- **Scheduled Telegram channel refresh (`e`)** — optional `telethon` worker pulls fresh share links from channels on interval or clock schedules while retaining starred and fastest live configs.
- **Traffic mode (`m`) & IPv6 (`6`)** — switch between system-wide TUN and local HTTP/SOCKS5 proxy port with rollback-safe `mihomo -t` validation.
- **Least-privilege Linux admin helper (`mihomo-tui install-admin`)** — optional root-owned `python3 -I` zipapp that executes config edits as the `mihomo` service account (not `root`) with SHA-256 pre/post hash verification, avoiding repeated `sudo` prompts.
- **Built-in themes** — `tokyo-night`, `catppuccin-mocha`, and WCAG-adjusted `catppuccin-latte` (plus optional `.rasi` palette file support).

## Requirements

- Python 3.11+
- Running [Mihomo](https://github.com/MetaCubeX/mihomo) instance with `external-controller` enabled
- Optional: `wl-clipboard` (Wayland) / `xclip` / `xsel` / `pbcopy` for clipboard import & copy (falls back to OSC 52 on copy)
- Optional: `telethon` (or `uv`) for Telegram channel scraping

## Installation

### With `uv` (recommended)

```bash
uv tool install git+https://github.com/elden-tarnished/mihomo-tui
```

### With `pipx` or `pip`

```bash
pipx install git+https://github.com/elden-tarnished/mihomo-tui
# or
pip install git+https://github.com/elden-tarnished/mihomo-tui
```

### From a local clone

```bash
git clone https://github.com/elden-tarnished/mihomo-tui
cd mihomo-tui
uv tool install -e .
```

## Quick start

```bash
# Open in your current terminal
mihomo-tui

# Write a starter ~/.config/mihomo-tui/config.toml
mihomo-tui init

# Open or toggle in a dedicated floating terminal window (kitty/foot/alacritty/wezterm)
mihomo-tui --window
```

### Configuration (`~/.config/mihomo-tui/config.toml`)

```toml
api = "127.0.0.1:9090"
group = "PROXY"
theme = "tokyo-night" # or "catppuccin-mocha", "catppuccin-latte"

# config_path = "/etc/mihomo/config.yaml"
# secret_file = "~/.local/state/mihomo/api-secret"
# service = "mihomo.service"
# terminal = ["kitty", "--class", "mihomo-tui", "--title", "VPN"]
```

Environment variables (`MIHOMO_API`, `MIHOMO_GROUP`, `MIHOMO_CONFIG`, `MIHOMO_SECRET_FILE`, `MIHOMO_TUI_THEME`, `MIHOMO_TUI_CONFIG`) override `config.toml`.

### Passwordless system-service edits (Linux / systemd)

If your `mihomo.service` runs under a dedicated `mihomo` user with `0600` files in `/etc/mihomo/`, run:

```bash
mihomo-tui install-admin
```

This bundles an immutable, root-owned `python3 -I` zipapp at `/usr/local/libexec/mihomo-tui-admin` and installs `/etc/sudoers.d/mihomo-tui` granting your account only:
1. `sudo -n -u mihomo /usr/local/libexec/mihomo-tui-admin --admin` (validates bounded edits + SHA-256 digests + `mihomo -t`)
2. `sudo -n /usr/bin/systemctl restart mihomo.service`

If Mihomo runs as your own user, no helper or `sudo` is needed — set `MIHOMO_API` / `config_path` and edits reload directly through the REST API.

## Keybindings

Press `?` inside the app for interactive, searchable help, or `:` for the command palette.

| Key | Action | Key | Action |
|-----|--------|-----|--------|
| `j` / `k`, `↑` / `↓` | Move cursor | `h` / `l`, `Tab` | Switch Pools / Configs pane |
| `Enter` | Use config / pool or toggle fold | `/` | Search across all pools |
| `b` | Star / unstar config | `*` | Toggle starred-only view |
| `v` / `V` | Toggle mark / visual range | `y` / `d` / `D` | Copy / delete / keep marked |
| `r` / `t` / `T` | Re-test all / ping one / speed test | `c` / `C` | Check Gemini / filter Gemini-ok |
| `i` / `I` | Node details / VPN info & exit IP | `o` / `z` | Cycle sort / undo route switch |
| `[` / `]` | Previous / next pool | `p` / `n` / `f` | Pool sources / new pool / failover order |
| `u` / `U` | Refresh pool / update all subs | `a` / `A` / `s` / `S` | Add link / batch import / add or remove sub |
| `e` | Link or edit Telegram channel | `m` / `6` / `X` | Traffic mode / IPv6 / stop VPN |

## Desktop integration

- **Hyprland**: see [`contrib/hyprland.lua`](contrib/hyprland.lua) for `Super+X` toggle and floating window rules.
- **Systemd user timer** (for scheduled Telegram refreshes): install [`contrib/systemd/`](contrib/systemd/) into `~/.config/systemd/user/`.
- **Arch Linux**: see [`contrib/aur/PKGBUILD`](contrib/aur/PKGBUILD).

## Development & tests

```bash
ruff check src tests
python -m unittest discover -s tests -v
```

Includes unit tests, 21 randomized property-based invariant tests (`tests/test_mihomo_properties.py`), and end-to-end integration tests against an isolated Mihomo + tmux harness (`tests/test_mihomo_tui.py`).

## License

[MIT](LICENSE)
