<div align="center">

# mihomo-tui

**A fast terminal UI for [Mihomo (Clash Meta)](https://github.com/MetaCubeX/mihomo) — built for managing large sets of short-lived proxies, Telegram channels, and geo-restricted exits.**

[![CI](https://github.com/elden-tarnished/mihomo-tui/actions/workflows/ci.yml/badge.svg)](https://github.com/elden-tarnished/mihomo-tui/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Dependencies: PyYAML](https://img.shields.io/badge/deps-PyYAML%20only-informational.svg)](pyproject.toml)

<br>

![mihomo-tui main view (demo data)](assets/main-view.png)

<sub>Main dashboard (demo data) showing pools, live logarithmic latency sparklines, starred configs, dead-node folding, and Gemini region checks.</sub>

</div>

---

## What it does

- **Direct ANSI rendering** — pure Python (`PyYAML` only) using DEC synchronized updates (`?2026h/l`) and per-line diffing, so redraws stay tear-free in Kitty, Foot, Alacritty, WezTerm, or tmux.
- **Live health & throughput** — continuous background latency rounds, 10-check logarithmic sparklines (values under 60 ms sit at `▁`, so fast stable nodes draw a low line while spikes jump out), automatic dead-node folding, and a 2 MB live speed test (`T`).
- **Isolated routing pools** — group configs into independent pools (`n`), manage Telegram and HTTP subscription sources inline (`p`), star favorites (`b`) so they survive refreshes and pruning, and set automatic failover priority (`f`).
- **Gemini & Google GeoIP checks (`c` to check, `C` to filter)** — probes alive nodes in an isolated temporary Mihomo process without switching your active route. Cross-checks signed-out `gemini.google.com` against `youtube.com/premium` to catch both direct geo-blocks (`✗ IR`) and poisoned consumer GeoIP exits (`✗ GB*`, where a server physically in one country is classified by Google into a blocked region).
- **Linux & macOS** — runs in your current terminal (`mihomo-tui`) or in a dedicated window (`mihomo-tui --window`; toggling an existing window closed relies on `/proc` on Linux).

---

## Installation

**Requirements:**
- Linux or macOS, Python 3.11+
- Running [Mihomo](https://github.com/MetaCubeX/mihomo) instance with `external-controller` enabled
- `mihomo` binary on `PATH` (required for batch link validation, Gemini checks, and `mihomo -t` config validation)

```bash
# Recommended: uv (avoids system-Python PEP 668 errors on Arch/Debian)
uv tool install git+https://github.com/elden-tarnished/mihomo-tui

# Or pipx
pipx install git+https://github.com/elden-tarnished/mihomo-tui

# Or inside your own virtual environment
pip install git+https://github.com/elden-tarnished/mihomo-tui
```

<details>
<summary>Optional extras (clipboard, Telegram scraping, desktop notifications, Arch PKGBUILD)</summary>

- **Clipboard** (`y` copy & `A` batch import): `wl-clipboard` (Wayland), `xclip`/`xsel` (X11), or `pbcopy`/`pbpaste` (macOS). Copying falls back to OSC 52 on a TTY.
- **Telegram auto-refresh**:
  - `uv tool install --with telethon git+https://github.com/elden-tarnished/mihomo-tui`
  - `pipx inject mihomo-tui telethon`
  - `pip install "mihomo-tui[telegram] @ git+https://github.com/elden-tarnished/mihomo-tui"`
  - Note: if `uv` is installed, the bundled Telegram worker runs via `uv run --script` and downloads `telethon==1.46.0` on first run.
- **Desktop notifications**: optional `notify-send` (`libnotify`) for background power/selection feedback.
- **Arch Linux**: a starter [`contrib/aur/PKGBUILD`](contrib/aur/PKGBUILD) template is included (not published to the AUR yet).

</details>

---

## Setup

### 1. Mihomo `config.yaml` layout

If you only want to **browse, switch, and ping** nodes, point `group` in `config.toml` at any existing `select` group in your Mihomo config.

For **full editing** (routing pools, local links, subscriptions, failover order, and Telegram refresh), `mihomo-tui` expects these exact group and provider names (`PROXY`, `MAIN`, `HAND`, `AUTO`, `manual`, `links`) written in multi-line block style with one-line `proxies: [...]` / `use: [...]` lists:

```yaml
mixed-port: 7890
external-controller: 127.0.0.1:9090
secret: "your-api-secret"

proxy-providers:
  manual:
    type: file
    path: ./providers/nodes.yaml
  links:
    type: file
    path: ./providers/links.txt

proxy-groups:
  - name: PROXY
    type: select
    proxies: [MAIN, HAND, AUTO]
    use: [manual, links]
  - name: MAIN
    type: fallback
    proxies: [HAND, AUTO]
  - name: HAND
    type: url-test
    use: [manual, links]
    empty-fallback: REJECT
  - name: AUTO
    type: url-test
    proxies: [REJECT]
    use: []
    empty-fallback: REJECT

rules:
  - MATCH,PROXY
```

If your controller uses a `secret`, write it (plaintext, no quotes) to `~/.local/state/mihomo/api-secret` (`chmod 600`) or set `secret_file` in `config.toml`.

### 2. Configure & launch

```bash
# Write a starter ~/.config/mihomo-tui/config.toml
mihomo-tui init

# Open in your current terminal
mihomo-tui

# Or open in a floating terminal window (kitty / foot / alacritty / wezterm)
mihomo-tui --window
```

Example `~/.config/mihomo-tui/config.toml`:

```toml
api = "127.0.0.1:9090"
group = "PROXY"
theme = "tokyo-night" # "tokyo-night", "catppuccin-mocha", or "catppuccin-latte"

# Paths (defaults shown)
# config_path = "/etc/mihomo/config.yaml"
# links_path = "/etc/mihomo/providers/links.txt"
# nodes_path = "/etc/mihomo/providers/nodes.yaml"
# secret_file = "~/.local/state/mihomo/api-secret"
# service = "mihomo.service"
# reload = "api" # use REST API reload instead of systemctl (omit for systemd mode)

# Optional UI & probe overrides
# terminal = ["kitty", "--class", "mihomo-tui", "--title", "VPN"]
# theme_file = "~/.config/rofi/theme-colors.rasi"
# exclude_filter = "📊|📆|⚠|x5"
# dns_policy_key = "+.ir"
# test_url = "https://www.gstatic.com/generate_204"
# trace_url = "https://www.cloudflare.com/cdn-cgi/trace"
# speed_url = "https://speed.cloudflare.com/__down?bytes=2000000"
```

<details>
<summary>Environment variables & theme fallback behavior</summary>

Environment variables take precedence over `config.toml`:
`MIHOMO_TUI_CONFIG`, `MIHOMO_API`, `MIHOMO_GROUP`, `MIHOMO_CONFIG`, `MIHOMO_LINKS`, `MIHOMO_NODES`, `MIHOMO_SECRET_FILE`, `MIHOMO_SERVICE`, `MIHOMO_ADMIN_HELPER`, `MIHOMO_TUI_THEME`, `MIHOMO_TUI_THEME_FILE`, `MIHOMO_EXCLUDE_FILTER`, `MIHOMO_DNS_POLICY_KEY`, `MIHOMO_TEST_URL`, `MIHOMO_TRACE_URL`, `MIHOMO_SPEED_URL`.

- **Note on `MIHOMO_API`:** setting `MIHOMO_API` in the environment enables test/isolated mode, which both switches reloads to the REST API *and* stores picker state files (`pick-stars.json`, `pick-telegram.json`, etc.) alongside `config_path` (default `/etc/mihomo/`). For normal use, set `api` and `reload = "api"` in `config.toml` instead.
- **Note on `theme`:** when `theme` is unset, `mihomo-tui` checks `~/.config/rofi/theme-colors.rasi` and `~/.local/state/theme/rofi.rasi` if present, then falls back to `tokyo-night`. Set `theme = "tokyo-night"` (or another built-in theme) in `config.toml` to ignore `.rasi` files.

</details>

---

## Screenshots

### Cross-Pool Search & Inspector
Search across every pool by name, country code, source, star, or Gemini verdict (`/`), jump straight to a pool (`Tab`), or switch immediately (`Enter`).

![Cross-pool search (demo data)](assets/search.png)

### Inline Pool Sources & Quota Tracking
Press `p` on any pool to inspect linked Telegram channels, HTTP subscriptions (with remaining quota and expiry), refresh status, and live member preview.

![Inline pool sources panel (demo data)](assets/pool-sources.png)

### Automatic Failover Order
Press `f` to toggle (`Space`) and reorder (`J`/`K`) which pools `MAIN` tries in order.

![Fallback order modal (demo data)](assets/fallback-order.png)

**`GEM` column legend:** `✓ DE` = passed (Google sees `DE`) · `✗ GB*` = GeoIP poisoned (YouTube Premium unavailable despite `GB` exit) · `✗ IR` = geo-blocked · `sorry` = Google CAPTCHA · `403`/code = HTTP block · `?` / `err` = unknown or timeout.

---

## Keybindings

Press **`?`** inside the app for searchable help, or **`:`** for the command palette.

### Navigation
| Key | Action | Key | Action |
| :--- | :--- | :--- | :--- |
| `j` / `k`, `↑` / `↓` | Move cursor | `h` / `l`, `Tab` | Switch Pools / Configs pane |
| `g` / `G` | First / last item | `Ctrl+d` / `Ctrl+u` | Half-page down / up |
| `Enter` | Activate route or toggle fold | `/` | Search across all pools |
| `z` | Undo last route switch | `:` / `?` | Command palette / Help |
| `Esc` | Clear search, filter, or marks (or quit) | `q` | Quit |

### Configs & Checks
| Key | Action | Key | Action |
| :--- | :--- | :--- | :--- |
| `r` / `t` | Re-test all / ping highlighted | `T` | 2 MB live speed test |
| `c` / `C` | Check Gemini / filter Gemini-ok | `i` / `I` | Node details / VPN info & exit IP |
| `b` / `*` | Star config / starred-only view | `o` | Cycle sort (ping / reliability / CC / name) |
| `v` / `V` | Toggle mark / Vim visual range | `y` / `d` / `D` | Copy / delete / keep only marked |

### Pools, Sources & VPN
| Key | Action | Key | Action |
| :--- | :--- | :--- | :--- |
| `[` / `]` | Previous / next pool | `p` / `n` | Pool sources & actions / new pool |
| `u` / `U` | Refresh pool / update all subs | `e` | Link or edit pool Telegram channel |
| `f` / `F` | Edit failover order / switch to Failover | `Space` | Enable or disable highlighted pool |
| `a` / `A` | Add share link / batch clipboard import | `s` / `S` | Add / remove HTTP subscription |
| `m` / `6` | Switch TUN ↔ proxy port / toggle IPv6 | `X` | Stop Mihomo service |

---

## Pulling Configs from Telegram

There are **two ways** to import configs from Telegram channels:

### Option A: Zero-setup batch paste (`A`)
1. Copy one or more Telegram posts containing share links (`vless://`, `vmess://`, `trojan://`, `ss://`, `hy2://`, `tuic://`, etc.) or HTTP subscription URLs.
2. Select a target pool in `mihomo-tui` and press **`A`**.
3. `mihomo-tui` extracts every URI (carrying forward `Location: 🇩🇪` / `لوکیشن: 🇩🇪` headers), validates each link with your installed `mihomo` binary, deduplicates by connection parameters, and appends only valid new configs.

### Option B: Linked channels with automatic refresh (`e` / `u`)
Link public (`@channel`) or private (`-100…`) Telegram channels to a custom pool so `mihomo-tui` fetches fresh configs on demand or on a schedule.

**One-time setup:**
1. Create a Telegram API app at [my.telegram.org](https://my.telegram.org) (**API development tools**) to get your `api_id` and `api_hash`.
2. Sign in once from your terminal:
   ```bash
   mihomo-tui telegram-setup
   ```
   Credentials and your Telethon session are saved locally under `~/.config/telegram-fetch/` (`0600` permissions).
3. *(Optional, for private channels)* List your broadcast channels and `-100…` IDs:
   ```bash
   mihomo-tui telegram-channels
   ```

**Link & refresh inside `mihomo-tui`:**
1. Press **`n`** to create a custom pool, then press **`e`**.
2. Enter the channel (`@username`, `https://t.me/...`, or `-100…`), **Schedule** (`30m`, `3h`, `6h`, `08:00,20:00`, or `off`), **Posts** (`1–100`), and **Keep** (`0–100`).
3. Press **`u`** to refresh now (or **`p` → `+`** to add more channels to the same pool).

**How refresh reconciliation works:**
- Fresh links are parsed by Mihomo and tagged per channel (`· tg-…`).
- **Kept on every refresh:** manually added links, **starred (`b`)** configs, the currently active node, and the **top `Keep` fastest live** configs from previous runs.
- Dead or stale scraped configs from that channel are pruned; if Mihomo rejects the reload, the previous links file is restored atomically.

---

## Deployment Modes

| Setup | How `mihomo-tui` behaves |
| :--- | :--- |
| **Remote / API-only** | Point `api` at any controller. Browse, switch, and ping nodes without local files. *(Speed tests and exit IP measure traffic through local TUN / `127.0.0.1:<port>`, and Gemini checks / config edits require local config + `mihomo`.)* |
| **User-owned Mihomo** *(macOS / Linux user service)* | Set `reload = "api"` and `config_path` in `config.toml`. Edits validate with `mihomo -t` and reload over the REST API — no `sudo` needed. |
| **Linux system service (`mihomo.service`)** | Edits prompt via `sudo` by default. For passwordless edits without granting root write access, optionally run `mihomo-tui install-admin` (requires the standard `/etc/mihomo/{config.yaml,providers/links.txt,providers/nodes.yaml}` paths and a `mihomo` service user). |

<details>
<summary>How the optional Linux admin helper works</summary>

`mihomo-tui install-admin` packages the edit modules into a root-owned, non-user-writable (`0755`) `python3 -I` zipapp at `/usr/local/libexec/mihomo-tui-admin` and installs `/etc/sudoers.d/mihomo-tui` allowing your account only:

1. `sudo -n -u mihomo /usr/local/libexec/mihomo-tui-admin --admin` — runs as `mihomo` (never `root`), verifies pre/post SHA-256 hashes of bounded config edits, validates with `mihomo -t`, keeps only the last 5 backups, and replaces the file atomically.
2. `sudo -n /usr/bin/systemctl restart mihomo.service`

</details>

---

## Privacy

- **Gemini checks (`c`)** send HTTP requests to `gemini.google.com` and `youtube.com/premium` through each tested node using a temporary local Mihomo process.
- **Telegram refresh (`e` / `u`)** uses your own Telegram account via Telethon (`~/.config/telegram-fetch/`); credentials never leave your machine.

---

## Desktop Integration

- **Hyprland**: see [`contrib/hyprland.conf`](contrib/hyprland.conf) (standard config) or [`contrib/hyprland.lua`](contrib/hyprland.lua) (Lua config).
- **Systemd user timer** *(unattended Telegram refreshes)*:
  1. Copy [`contrib/systemd/`](contrib/systemd/) into `~/.config/systemd/user/`.
  2. If `mihomo-tui` is installed outside `~/.local/bin/` (e.g. `/usr/bin/mihomo-tui`), adjust `ExecStart` in `mihomo-tui-telegram.service`.
  3. Enable it:
     ```bash
     systemctl --user daemon-reload
     systemctl --user enable --now mihomo-tui-telegram.timer
     ```
  4. In system-service mode, install `mihomo-tui install-admin` first (background timers cannot answer a `sudo` prompt).

---

## Troubleshooting & Uninstall

- **`no group 'PROXY' in the running config`**: set `group = "YourGroup"` in `config.toml` or align your `config.yaml` with the layout under [Setup](#1-mihomo-configyaml-layout).
- **`config edit: group 'PROXY' not found`**: ensure `proxy-groups` entries are multi-line (`- name: PROXY` followed by separate `proxies: [...]` / `use: [...]` lines), not inline `{ ... }` mappings.
- **Gemini checks all fail while TUN is on**: the probe's temporary Mihomo routes through the active TUN node; switch to a working node or Proxy mode (`m`) before probing.

**Uninstall:**
```bash
uv tool uninstall mihomo-tui   # or pipx/pip uninstall
# If you enabled the systemd timer:
systemctl --user disable --now mihomo-tui-telegram.timer
rm -f ~/.config/systemd/user/mihomo-tui-telegram.{service,timer}
# If you ran `mihomo-tui install-admin`:
sudo rm -f /usr/local/libexec/mihomo-tui-admin /etc/sudoers.d/mihomo-tui
```

---

## Development

```bash
git clone https://github.com/elden-tarnished/mihomo-tui
cd mihomo-tui
uv venv && uv pip install -e ".[dev]"

uv run --no-sync ruff check src tests
uv run --no-sync python -m unittest discover -s tests -v
```

Unit and property-based tests run anywhere; the end-to-end integration tests automatically skip when `mihomo` or `tmux` is absent.

---

## License

[MIT](LICENSE)
