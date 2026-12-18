-- toss.lua: the smallest useful Citrus script.
command {
  name = "toss",
  description = "Toss a coin",
  run = function(ctx)
    local side = math.random(2) == 1 and "Heads" or "Tails"
    ctx:reply_embed { title = "🪙 " .. side, colour = "info" }
  end,
}
