-- Optional Hyprland bindings and floating window rule for mihomo-tui.
-- Adjust `main_mod` and window size to taste.

bind(main_mod .. ' + X', exec('mihomo-tui --window'), { description = 'VPN picker' })
bind(main_mod .. ' + ALT + X', exec('mihomo-tui --off'), { description = 'Stop VPN' })

hl.window_rule({
  name = 'mihomo-tui',
  rounding = 0,
  match = { class = '^(mihomo-tui)$' },
  float = true,
  center = true,
  size = { 1300, 640 },
})
