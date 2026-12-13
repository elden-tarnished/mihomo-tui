-- Optional Hyprland Lua config snippet (Hyprland 0.56+ Lua config).
-- For standard hyprland.conf, see contrib/hyprland.conf instead.

hl.bind('SUPER, X', 'exec, mihomo-tui --window')
hl.bind('SUPER ALT, X', 'exec, mihomo-tui --off')

hl.window_rule({
  name = 'mihomo-tui',
  rounding = 0,
  match = { class = '^(mihomo-tui)$' },
  float = true,
  center = true,
  size = { 1300, 640 },
})
