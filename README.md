<div align="center">

# mihomo-tui

**A fast, zero-framework terminal UI for [Mihomo (Clash Meta)](https://github.com/MetaCubeX/mihomo).**

[![CI](https://github.com/elden-tarnished/mihomo-tui/actions/workflows/ci.yml/badge.svg)](https://github.com/elden-tarnished/mihomo-tui/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Dependencies: PyYAML](https://img.shields.io/badge/deps-PyYAML%20only-informational.svg)](pyproject.toml)

Live latency sparklines · Isolated routing pools · Gemini GeoIP poison checks · Vim navigation · Telegram auto-refresh

<br>

![mihomo-tui main view](assets/main-view.png)

</div>

---

## Why mihomo-tui?

- **Instant & flicker-free** — pure Python rendering directly to raw ANSI with DEC synchronized updates (`?2026h/l`) and per-line diffing (~0.3 ms/frame, zero Textual/curses bloat).
- **Built for real proxy management** — live latency rounds, logarithmic 10-check sparklines, dead-node folding, throughput speed tests (`T`), and starred configs (`b`) protected from pruning.
- **Isolated routing pools** — organize nodes into independent pools (`n`), manage Telegram & HTTP subscription sources inline (`p`), and configure automatic failover order (`f`).
- **Gemini + YouTube GeoIP poison check (`c` / `C`)** — probes nodes in an isolated temporary Mihomo process without touching your active connection, catching both geo-blocks (`✗ IR`) and poisoned Google consumer GeoIP exits (`✗ GB*`).
- **Works everywhere** — runs directly in your terminal (`mihomo-tui`) or as a toggleable floating window (`mihomo-tui --window`), with cross-platform clipboard support and built-in themes.

---

## Installation & Quick Start

**Requirements:** Python 3.11+ and a running [Mihomo](https://github.com/MetaCubeX/mihomo) instance with `external-controller` enabled.

```bash
# Install with uv (recommended)
uv tool install git+https://github.com/elden-tarnished/mihomo-tui

# Or with pipx / pip
pipx install git+https://github.com/elden-tarnished/mihomo-tui
pip install git+https://github.com/elden-tarnished/mihomo-tui
```

```bash
# Launch in your current terminal
mihomo-tui

# Or open/toggle in a dedicated floating window (kitty / foot / alacritty / wezterm)
mihomo-tui --window
```

<details>
<summary>Expected Mihomo <code>config.yaml</code> layout & controller secret</summary>

By default `mihomo-tui` connects to `127.0.0.1:9090` and manages a top-level `select` group named `PROXY` (change either in `config.toml` or via `MIHOMO_API` / `MIHOMO_GROUP`). If your controller uses a `secret`, put it in `~/.local/state/mihomo/api-secret` (`0600`) or set `secret_file` in `config.toml`.

For full pool, local-link, subscription, and failover features, a minimal `config.yaml` looks like:

```yaml
external-controller: 127.0.0.1:9090
secret: "your-api-secret"

proxy-providers:
  manual: { type: file, path: ./providers/nodes.yaml }
  links:  { type: file, path: ./providers/links.txt }

proxy-groups:
  - { name: PROXY, type: select,   proxies: [MAIN, HAND, AUTO], use: [manual, links] }
  - { name: MAIN,  type: fallback, proxies: [HAND, AUTO] }
  - { name: HAND,  type: url-test, use: [manual, links], empty-fallback: REJECT }
  - { name: AUTO,  type: url-test, use: [],              empty-fallback: REJECT }
```

</details>

<details>
<summary>Optional extras (clipboard, Telegram scraping, Arch AUR)</summary>

- **Clipboard** (for `y` copy & `A` batch import): `wl-clipboard` (Wayland), `xclip`/`xsel` (X11), or `pbcopy`/`pbpaste` (macOS). Copy falls back to OSC 52 automatically.
- **Telegram auto-refresh**: install with `uv tool install --with telethon git+https://github.com/elden-tarnished/mihomo-tui` (or `pip install "mihomo-tui[telegram] @ git+https://github.com/elden-tarnished/mihomo-tui"`). If `uv` is on `PATH`, the bundled worker also runs automatically without extra installs.
- **Arch Linux**: see [`contrib/aur/PKGBUILD`](contrib/aur/PKGBUILD).

</details>

---

## Screenshots

### Cross-Pool Search & Inspector
Search across every pool by name, country code, source, star, or Gemini verdict (`/`), jump straight to any pool (`Tab`), or switch immediately (`Enter`).

![Cross-pool search](assets/search.png)

### Inline Pool Sources & Quota Tracking
Press `p` on any pool to inspect linked Telegram channels, HTTP subscriptions (with remaining quota and expiry), refresh status, and live member preview without leaving the dashboard.

![Inline pool sources panel](assets/pool-sources.png)

### Automatic Failover Order
Press `f` to toggle and reorder which pools Mihomo's `MAIN` fallback group tries automatically (`J`/`K` to reorder, `Space` to toggle).

![Fallback order modal](assets/fallback-order.png)

---

## Pulling Configs from Telegram

There are **two ways** to import proxy configs from Telegram channels:

### Option A: Zero-setup batch paste (`A`)
1. Copy one or more Telegram posts containing share links (`vless://`, `vmess://`, `trojan://`, `ss://`, `hy2://`, `tuic://`, etc.) — or HTTP subscription URLs.
2. Select a target pool in `mihomo-tui` and press **`A`**.
3. `mihomo-tui` extracts every URI (ignoring surrounding chat text while carrying forward `Location: 🇩🇪` / `لوکیشن: 🇩🇪` headers), validates each link with your installed Mihomo binary, deduplicates by connection parameters, and appends only working new configs.

### Option B: Linked channels with automatic refresh (`e` / `u`)
Link one or more public (`@channel`) or private (`-100…`) Telegram channels directly to a custom pool so `mihomo-tui` fetches fresh configs automatically.

**One-time setup:**
1. Create a free Telegram API app at [my.telegram.org](https://my.telegram.org) (**API development tools**) to get your `api_id` and `api_hash`.
2. Sign in once from your terminal:
   ```bash
   mihomo-tui telegram-setup
   ```
   Credentials and your Telethon session stay strictly local in `~/.config/telegram-fetch/` (`0600` permissions).
3. *(Optional, for private channels)* List your joined broadcast channels and their `-100…` IDs:
   ```bash
   mihomo-tui telegram-channels
   ```

**Link & refresh inside `mihomo-tui`:**
1. Press **`n`** to create a custom pool (e.g. `Telegram`), then press **`e`**.
2. Fill in the channel (`@username`, `https://t.me/...`, or `-100…`), refresh **Schedule** (`3h`, `6h`, `08:00,20:00`, or `off`), **Posts** to scan (`1–100`), and **Keep** count (`0–100`).
3. Press **`u`** to refresh immediately (or **`p` → `+`** to attach additional channels to the same pool).

**How refresh reconciliation works (nothing important gets lost):**
- Fresh links from the latest posts are parsed by Mihomo and tagged per channel (`· tg-…`).
- **Protected on every refresh:** manually added links, your **starred (`b`)** configs, the currently active node, and the **top `Keep` fastest live** configs from previous runs.
- Dead or stale configs from that channel are pruned automatically; if Mihomo rejects the reload, the previous file is restored atomically.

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

Generate a starter `~/.config/mihomo-tui/config.toml` with `mihomo-tui init`:

```toml
api = "127.0.0.1:9090"
group = "PROXY"
theme = "tokyo-night" # also supports "catppuccin-mocha" and "catppuccin-latte"

# Optional overrides (env vars MIHOMO_API, MIHOMO_CONFIG, MIHOMO_TUI_THEME take precedence)
# config_path = "/etc/mihomo/config.yaml"
# secret_file = "~/.local/state/mihomo/api-secret"
# service = "mihomo.service"
# reload = "api"  # set to "api" for user-owned / macOS Mihomo (no sudo or systemctl)
# terminal = ["kitty", "--class", "mihomo-tui", "--title", "VPN"]
# exclude_filter = "📊|📆|⚠|x5"
# dns_policy_key = "+.ir"
```

---

## Deployment Modes

| Setup | How `mihomo-tui` works |
| :--- | :--- |
| **Remote / API-only** | Point `api` at any Mihomo controller. Browse, switch, ping, inspect info, and run speed tests with zero local config files *(Gemini checks require local config + `mihomo`)*. |
| **User-owned Mihomo** *(macOS / Linux user service)* | Set `reload = "api"` and `config_path` in `config.toml` (or export `MIHOMO_API`). Edits validate with `mihomo -t` and reload via the REST API — no `sudo` needed. |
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
- **Systemd timer** *(unattended Telegram refreshes)*: copy [`contrib/systemd/`](contrib/systemd/) into `~/.config/systemd/user/` and enable `mihomo-tui-telegram.timer`.

```bash
# Run linter & full test suite (unit + 21 property-based invariant tests + Mihomo/tmux integration)
ruff check src tests
python -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
