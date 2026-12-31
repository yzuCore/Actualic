from core import application_emojis as icons
import asyncio
import aiohttp
import discord
from core.command_ui import card, field, safe, SUCCESS, WARNING

DM_TIMEOUT = 5
NO_DM = "Turned off in this server"
ICONS = {
    "Banned": "mod_ban",
    "Kicked": "mod_kick",
    "Timed out": "mod_timeout",
    "Image muted": "mod_timeout",
    "Warned": "mod_warn",
    "Warned and banned": "mod_ban",
    "Warned and timed out": "mod_timeout",
}
UNDONE = {"Timeout removed": ("Your timeout was removed", "You can talk again."),
          "Unbanned": ("You were unbanned", "You can join again with an invite.")}
MEANS = {
    "Warned": "It's on your record there.",
    "Kicked": "You can come back with an invite.",
    "Timed out": "You can't talk there until it ends.",
    "Warned and timed out": "It's on your record, and you can't talk there until it ends.",
}


def dm_embed(ctx, action, reason, *, duration=None, state="completed", hint=True):
    title, means = UNDONE.get(action, (f"You were {action[:1].lower()}{action[1:]}", MEANS.get(action)))
    descriptions = {
        "requested": "A moderator requested this action. It’s still pending.",
        "completed": means if hint else None,
        "unconfirmed": "Actualic couldn’t confirm the result. Ask server staff for an update.",
    }
    embed = card(
        icons.prefix(ICONS.get(action, "reply_success"), title, limit=256) if state == "completed"
        else f"{action} • {state.title()}",
        descriptions[state],
        colour=None if state == "completed" else WARNING,
    )
    embed.set_author(name=(getattr(ctx.guild, "name", None) or str(ctx.guild.id))[:256],
                     icon_url=getattr(getattr(ctx.guild, "icon", None), "url", None))
    field(embed, "Reason", safe(reason or "No reason provided."), inline=False)
    if duration:
        field(embed, "Duration", duration, inline=False)

    return embed


async def deliver(target, embed, *, message=None):
    try:
        if message is not None:
            return await asyncio.wait_for(message.edit(embed=embed), DM_TIMEOUT)
        send = getattr(target, "send", None)
        if send is None:
            return None
        return await asyncio.wait_for(
            send(embed=embed, allowed_mentions=discord.AllowedMentions.none()),
            DM_TIMEOUT,
        )
    except discord.HTTPException, asyncio.TimeoutError, OSError, aiohttp.ClientError:
        return None


def own_words(ctx):
    from community.responses import saved

    name = getattr(getattr(ctx, "command", None), "name", None)
    return saved(getattr(getattr(ctx, "bot", None), "community", None), getattr(ctx.guild, "id", None), name)


def message_for(ctx, target, action, reason, *, duration=None, state="completed"):
    from community.responses import direct_message

    words = own_words(ctx)
    embed = dm_embed(ctx, action, reason, duration=duration, state=state, hint=not words.get("dm"))
    return direct_message(words, embed, target, ctx.guild,
                          action=action, reason=reason, duration=duration, moderator=ctx.author)


async def notify(ctx, target, action, reason, *, duration=None):
    if own_words(ctx).get("dm") == "":
        return NO_DM
    sent = await deliver(target, message_for(ctx, target, action, reason, duration=duration))
    return "Delivered" if sent is not None else "Not delivered • DMs unavailable"


async def perform(
    ctx, target, action, reason, operation, *, removal=False, duration=None
):
    pending = None
    quiet = own_words(ctx).get("dm") == ""
    if removal and not quiet:
        pending = await deliver(
            target, message_for(ctx, target, action, reason, duration=duration, state="requested")
        )
    try:
        await operation()
    except BaseException:
        if pending is not None:
            await deliver(
                target,
                message_for(ctx, target, action, reason, duration=duration, state="unconfirmed"),
                message=pending,
            )
        raise
    if not removal:
        return await notify(ctx, target, action, reason, duration=duration)
    if quiet:
        return NO_DM
    if pending is None:
        return "Not delivered • DMs unavailable"
    updated = await deliver(
        target, message_for(ctx, target, action, reason, duration=duration), message=pending
    )
    return (
        "Delivered"
        if updated is not None
        else "Advance notice delivered • final update unavailable"
    )


def receipt(
    ctx,
    target,
    action,
    reason,
    dm_status,
    *,
    case_id=None,
    duration=None,
    case_status=None,
):
    embed = card(
        action,
        icons.prefix(
            ICONS.get(action, "reply_success"),
            f"{action} {getattr(target,'mention', str(target))}.",
        ),
        ctx=ctx,
        colour=SUCCESS,
    )
    field(embed, "Member ID", f"`{target.id}`")
    field(embed, "Moderator", getattr(ctx.author, "mention", str(ctx.author)))
    if case_id is not None:
        field(embed, "Case", f"#{case_id}")
    if case_status:
        field(embed, "Case recording", case_status, inline=False)
    field(embed, "Reason", safe(reason or "No reason provided."), inline=False)
    if duration:
        field(embed, "Duration", duration, inline=False)
    field(embed, "Member notification", dm_status, inline=False)
    return embed
