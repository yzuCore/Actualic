-- tally.lua: a server-wide counter, saved between runs. Resetting it needs Manage Server.
command {
  name = "tally",
  description = "Add to the server's tally",
  usage = "tally [amount]",
  run = function(ctx)
    local amount = math.tointeger(tonumber(ctx.args[1] or "1"))
    if not amount or amount < 1 or amount > 100 then
      return ctx:reply_embed { title = "Choose a whole number from 1 to 100", colour = "warning" }
    end
    local total = ctx.store:increment("total", amount)
    ctx:reply_embed {
      title = "🍊 Tally: " .. total,
      description = ctx.author.display_name .. " added " .. amount .. ".",
      colour = "community",
    }
  end,
}

command {
  name = "tallyreset",
  description = "Set the server's tally back to zero",
  permission = "manage_guild",
  run = function(ctx)
    ctx.store:delete("total")
    ctx:reply_embed { title = "Tally reset", colour = "success" }
  end,
}
