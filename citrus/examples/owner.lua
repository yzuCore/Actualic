-- owner.lua: shows who owns the server.
command {
  name = "owner",
  description = "See who owns this server",
  run = function(ctx)
    local owner = ctx.server.owner
    if not owner or owner.mention == "" then
      ctx:reply("This bot can't see who owns the server yet. It needs a newer version of Actualic.")
      return
    end
    ctx:reply_embed {
      description = "👑 **" .. ctx.server.name .. "** is owned by " .. owner.mention,
      colour = "community",
    }
  end,
}
