-- streak.lua: a daily check-in streak for each person, kept in their own storage.
-- Personal storage is deleted when someone uses ?forgetprofile.
local DAY = 24 * 60 * 60

command {
  name = "streak",
  description = "Check in for today and grow your streak",
  run = function(ctx)
    local today = os.time() // DAY
    local last = ctx.user_store:get("day")
    local streak = ctx.user_store:get("streak") or 0
    if last == today then
      return ctx:reply_embed { title = "Already checked in today", description = "Streak: " .. streak .. " 🔥",
                               colour = "neutral" }
    end
    streak = (last == today - 1) and streak + 1 or 1
    ctx.user_store:set("day", today)
    ctx.user_store:set("streak", streak)
    ctx:reply_embed {
      title = streak > 1 and ("🔥 " .. streak .. " days in a row") or "🍊 Streak started",
      description = "Come back tomorrow to keep it going.",
      colour = "success",
      footer = "Best kept up with a daily habit",
    }
  end,
}
