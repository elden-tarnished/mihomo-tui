"""Fast, zero-framework terminal UI for Mihomo (Clash Meta).

`mihomo-tui` runs `app.main`, opening the live TUI directly in the current
terminal or in a dedicated floating window (`--window`). `ui` drives the
terminal loop, `menu` handles keys and dialogs, and `renderer` draws each frame.
`worker` serializes service operations and publishes snapshots back to the UI.

`client` talks to Mihomo's local REST API. Feature modules share `storage` and
`locking` for config edits. `admin` optionally delegates edits on root/service
configs to a separately installed copy of `helper`, verified by SHA-256 hash.
"""

__version__ = "0.1.0"
