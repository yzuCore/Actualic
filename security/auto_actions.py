import asyncio
import logging
import sqlite3
from datetime import timedelta

import discord
from discord.ext import commands

from core.paths import RUNTIME
from core.permissions import has_permission
from database.data_manager import abandon_intent, confirm_intent, prepare_intent
from security.action_notices import post

log = logging.getLogger(__name__)

ACTIONS = ("alert", "timeout", "kick", "ban", "quarantine")
LABELS = {
    "alert": "Alert staff only",
    "timeout": "Time out",
    "kick": "Kick",
    "ban": "Ban",
    "quarantine": "Quarantine",
    "softban": "Softban (ban, delete 5 minutes of messages, unban)",
}
PERMISSIONS = {
    "timeout": "moderate_members",
    "kick": "kick_members",
    "ban": "ban_members",
    "softban": "ban_members",
    "quarantine": "manage_roles",
    "imute": "manage_roles",
}
PUNISHED = {"Timed out", "Kicked", "Banned", "Quarantined", "Image muted"}
TIMEOUT_DEFAULT = 86400
TIMEOUT_MAX = 28 * 86400


def choose(action, allowed=ACTIONS):
    action = (action or "").strip().casefold().replace("none", "alert").replace("off", "alert")
    if action not in allowed:
        raise commands.BadArgument("Choose " + ", ".join(f"`{a}`" for a in allowed) + ".")
    return action


def missing_permission(guild, action):
    name = PERMISSIONS.get(action)
    if name and not getattr(guild.me.guild_permissions, name, False):
        return name.replace("_", " ").title()
    return None


def protected(guild, member, bot, *, owner_rule=False):
    if member.bot:
        return "is a bot"
    if member.id == guild.owner_id:
        return "owns the server"
    if has_permission(member, "administrator") and not owner_rule:
        return "is an administrator"
    if member.top_role >= guild.me.top_role:
        return "has a role at or above Actualic's"
    protection = getattr(bot, "protection", None)
    if protection is not None and not owner_rule and protection.exempt(guild, member.id, member):
        return "is exempt from protection"
    return None


class SettingChanged(Exception):
    pass


async def journaled(guild, member, action, reason, counters, perform, *, still_authorized=None):
    intent = await asyncio.to_thread(
        prepare_intent, RUNTIME, guild_id=guild.id, member=member.id, moderator=guild.me.id,
        severity="medium" if action != "mute" else "low", action=action, reason=reason, counters=counters,
    )
    if still_authorized is not None and not still_authorized():
        await asyncio.to_thread(abandon_intent, intent)
        raise SettingChanged
    try:
        await perform(f"{reason} [Actualic:{intent.stem}]")
    except (discord.Forbidden, discord.NotFound):
        await asyncio.to_thread(abandon_intent, intent)
        raise
    await asyncio.to_thread(confirm_intent, intent)


async def punish(bot, guild, member_id, action, reason, *, seconds=TIMEOUT_DEFAULT, source="automatic",
                 still_authorized=None, channel=None, label=None, owner_rule=False):
    if action == "alert":
        return "Alert only"
    missing = missing_permission(guild, action)
    if missing:
        return f"Not applied: Actualic needs {missing}"
    try:
        member = await guild.fetch_member(member_id)
    except discord.NotFound:
        return "Not applied: the member already left"
    except discord.HTTPException:
        return "Not applied: Discord didn't return the member"
    why = protected(guild, member, bot, owner_rule=owner_rule)
    if why:
        return f"Not applied: the member {why}"
    if still_authorized is not None and not still_authorized():
        return "Not applied: the setting changed"
    reason = reason[:400]

    async def tell(done, room_id=None):
        if label and channel is not None:
            await post(channel, member.id, done, label, room_id=room_id, name=getattr(member, "display_name", None),
                       staff=bot.protection.staff_channel(guild))

    try:
        if action == "timeout":
            seconds = max(60, min(int(seconds), TIMEOUT_MAX))
            if member.is_timed_out():
                return "Already timed out"
            until = discord.utils.utcnow() + timedelta(seconds=seconds)
            await journaled(guild, member, "mute", reason, ("mutes",),
                            lambda audit: member.timeout(until, reason=audit), still_authorized=still_authorized)
            await tell("timeout")
            return "Timed out"
        if action == "imute":
            timers = bot.get_cog("TimedRoles")
            if timers is None:
                return "Not applied: image mutes aren't working right now"
            outcome = await timers.mute_flagged(guild, member, reason, seconds, still_authorized=still_authorized)
            if outcome == "Image muted":
                await tell("imute")
            return outcome
        if action == "kick":
            await journaled(guild, member, "kick", reason, ("kicks",),
                            lambda audit: guild.kick(member, reason=audit), still_authorized=still_authorized)
            await tell("kick")
            return "Kicked"
        if action == "ban":
            await journaled(guild, member, "ban", reason, ("bans",),
                            lambda audit: guild.ban(member, reason=audit, delete_message_seconds=300),
                            still_authorized=still_authorized)
            await tell("ban")
            return "Banned"
        if action == "quarantine":
            result = await bot.protection.quarantine.apply(
                guild, member.id, reason, automatic=source, still_authorized=still_authorized,
                **({"owner_rule": True} if owner_rule else {}))
            record = bot.protection.quarantine.active(guild.id, member.id) or {}
            if record.get("status") != "active":
                return f"Quarantine needs review: {result}"
            await tell("quarantine", record.get("room_id"))
            return "Quarantined"
    except SettingChanged:
        return "Not applied: the setting changed"
    except discord.Forbidden:
        return "Not applied: Discord refused (check Actualic's role position)"
    except (discord.HTTPException, OSError, sqlite3.Error, RuntimeError, commands.CommandError, TimeoutError) as error:
        log.warning("Automatic %s from %s needs review (%s).", action, source, type(error).__name__)
        return "Needs review: the action didn't finish"
    return "Alert only"
