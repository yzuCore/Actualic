-- oracle.lua: answers a question, using the words the person typed.
local answers = {
  { "It is certain.", "success" },
  { "Ask again after a snack.", "neutral" },
  { "The citrus says no.", "danger" },
  { "Signs point to yes.", "success" },
  { "Unclear. Squeeze harder.", "warning" },
}

command {
  name = "oracle",
  description = "Ask the oracle a yes or no question",
  usage = "oracle <question>",
  run = function(ctx)
    if ctx.text == "" then
      return ctx:reply("Ask a question, like `" .. ctx.prefix .. "oracle will it rain?`")
    end
    local pick = answers[math.random(#answers)]
    ctx:reply_embed {
      title = "🔮 " .. pick[1],
      colour = pick[2],
      fields = { { name = "You asked", value = ctx.text } },
    }
  end,
}
