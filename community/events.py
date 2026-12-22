import asyncio
import re
import sqlite3
from time import monotonic
from collections import OrderedDict
from datetime import datetime
import discord
from discord.ext import commands
from community.starboard import CLOWNS, install as install_starboard
from core.command_input import TextChannelReference, require_server_owner
from core.command_ui import UsageError, card, field, safe
from core import theme
from core.paths import RUNTIME
from database.cases import find_operation
from moderation.reconciliation import read_intent

JOURNAL = re.compile(r" \[Actualic:([0-9a-f]{32})\]$")


LOG_EVENTS = frozenset({"delete", "edit", "ban", "kick", "mute", "role", "channel", "protection"})


def moderation_source(entry, root):
    reason = entry.reason or ""
    match = JOURNAL.search(reason)
    bot = entry.guild.me
    if not match or not bot or entry.user_id != bot.id:
        return None, reason
    reason = reason[:match.start()]
    member = getattr(entry.target, "id", None)
    if member is None:
        return None, reason
    operation = match[1]
    for suffix in (".intent", ".json"):
        record = read_intent(root / "pending_moderation" / (operation + suffix), entry.guild.id)
        if record and record.get("member") == member:
            return record["case"], reason
    return find_operation(root, entry.guild.id, member, operation), reason

AUDIT_NAMES = {
    "ban": ("ban", "Member banned"),
    "kick": ("kick", "Member kicked"),
    "member_role_update": ("role", "Member roles changed"),
    "role_create": ("role", "Role created"),
    "role_delete": ("role", "Role deleted"),
    "role_update": ("role", "Role updated"),
    "channel_create": ("channel", "Channel created"),
    "channel_delete": ("channel", "Channel deleted"),
    "channel_update": ("channel", "Channel updated"),
}


def identity(obj, fallback=None):
    identifier = getattr(obj, "id", None) or fallback
    name = getattr(obj, "name", None)
    return (safe(name, 160) if name else "Unknown") + (
        f"\n-# ID `{identifier}`" if identifier else ""
    )


def audit_card(entry, origin=None, reason=None):
    action = entry.action.name
    before, after = entry.before, entry.after
    if action == "member_update" and hasattr(after, "timed_out_until"):
        until = after.timed_out_until
        category, title = "mute", (
            "Timeout removed" if until is None else "Member timed out"
        )
    elif action in AUDIT_NAMES:
        category, title = AUDIT_NAMES[action]
    else:
        return None
    embed = card(
        title,
        colour=(
            theme.ERROR
            if category in ("ban", "kick") or action.endswith("_delete")
            else theme.COMMUNITY
        ),
    )
    embed.timestamp = entry.created_at
    actor = entry.user or (
        entry.guild.get_member(entry.user_id) if entry.user_id else None
    )
    target = entry.target
    target_id = getattr(target, "id", None)
    if target_id and not getattr(target, "name", None):
        resolver = (
            entry.guild.get_role
            if action.startswith("role_")
            else (
                entry.guild.get_channel
                if action.startswith("channel_")
                else entry.guild.get_member
            )
        )
        target = resolver(target_id) or target
    actor_id = (origin or {}).get("moderator_id") or entry.user_id
    if actor_id != entry.user_id:
        actor = entry.guild.get_member(actor_id)
    field(embed, "Performed by", identity(actor, actor_id))
    field(
        embed,
        "Affected "
        + (
            "role"
            if action.startswith("role_")
            else "channel" if category == "channel" else "member"
        ),
        identity(target, target_id),
    )
    if category == "mute":
        for label, diff in (("Previous timeout", before), ("New timeout", after)):
            when = getattr(diff, "timed_out_until", None)
            field(
                embed,
                label,
                (
                    discord.utils.format_dt(when, "F")
                    if isinstance(when, datetime)
                    else "None"
                ),
                inline=False,
            )
        if isinstance(until, datetime) and until > entry.created_at:
            field(
                embed,
                "Time remaining at action",
                str(until - entry.created_at).split(".")[0],
                inline=False,
            )
    for label, diff in (("Roles removed", before), ("Roles added", after)):
        roles = getattr(diff, "roles", ())
        if roles:
            field(
                embed,
                label,
                ", ".join(
                    safe(getattr(role, "name", None) or f"Role ID {role.id}", 100)
                    for role in roles
                ),
                inline=False,
            )
    changes = []
    for attr, label in (
        ("name", "Name"),
        ("colour", "Colour"),
        ("position", "Position"),
        ("hoist", "Displayed separately"),
        ("mentionable", "Mentionable"),
        ("slowmode_delay", "Slowmode (seconds)"),
        ("nsfw", "Age restricted"),
        ("bitrate", "Bitrate"),
        ("user_limit", "User limit"),
    ):
        if hasattr(before, attr) or hasattr(after, attr):
            old, new = getattr(before, attr, None), getattr(after, attr, None)
            if old != new:
                changes.append(
                    f"**{label}**  {safe(str(old), 100)} → {safe(str(new), 100)}"
                )
    if changes:
        field(embed, "Changes", "\n".join(changes), inline=False)
    old = getattr(before, "permissions", None)
    new = getattr(after, "permissions", None)
    if isinstance(old, discord.Permissions) and isinstance(new, discord.Permissions):
        for label, bits in (
            ("Permissions granted", new.value & ~old.value),
            ("Permissions removed", old.value & ~new.value),
        ):
            if bits:
                field(
                    embed,
                    label,
                    ", ".join(
                        k.replace("_", " ") for k, on in discord.Permissions(bits) if on
                    ),
                    inline=False,
                )
    reason = entry.reason if reason is None else reason
    if reason and reason != "No reason provided.":
        field(embed, "Reason", safe(reason, 500), inline=False)
    embed.remove_footer()
    return category, embed


def install(bot):
    svc = bot.community
    boards = (install_starboard(bot), install_starboard(bot, CLOWNS))

    async def retract(*args, **kwargs):
        for board in boards:
            await board(*args, **kwargs)

    events = LOG_EVENTS

    @bot.command(
        help="Show event logging or set a private staff channel and the events to log."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def eventlog(ctx, channel: TextChannelReference = None, *selected: str):
        require_server_owner(ctx.guild, ctx.author)
        saved = svc.config(ctx.guild.id).get("eventlog", {})
        if channel is None:
            destination = ctx.guild.get_channel(saved.get("channel") or 0)
            if destination is None:
                await ctx.send(f"No log channel set. Use `{ctx.clean_prefix}eventlog #staff-log`.")
                return
            state = "On" if svc.enabled(ctx.guild.id, "logging") else "Off"
            logged = ", ".join(saved.get("events", [])) or "none selected"
            await ctx.send(f"Event logging · {state}\nChannel · {destination.mention}\nEvents · {logged}")
            return
        selected = tuple(dict.fromkeys(value.casefold() for value in selected)) or sorted(events)
        actor = await ctx.guild.fetch_member(ctx.author.id)
        require_server_owner(ctx.guild, actor)
        if (
            channel.guild != ctx.guild
            or channel.permissions_for(ctx.guild.default_role).view_channel
            or not channel.permissions_for(actor).view_channel
            or set(selected) - events
        ):
            raise UsageError("Choose a channel only staff can see, then the events to log, such as `edit delete`.")
        permissions = channel.permissions_for(ctx.guild.me)
        missing = [name for name in ("view_channel", "send_messages", "embed_links") if not getattr(permissions, name)]
        if missing:
            raise commands.BotMissingPermissions(missing)
        await asyncio.to_thread(
            svc.change,
            ctx.guild.id,
            eventlog=dict(channel=channel.id, events=list(selected)),
        )
        await ctx.send(f"✅ Saved. Use `{ctx.clean_prefix}modules logging on` to turn on logging.")

    async def log(guild, event, summary):
        if not guild or not svc.enabled(guild.id, "logging"):
            return
        cfg = svc.config(guild.id).get("eventlog", {})
        if event not in cfg.get("events", []):
            return
        channel = guild.get_channel(cfg["channel"])
        if not channel or channel.permissions_for(guild.default_role).view_channel:
            return
        await channel.send(
            embed=(
                summary
                if isinstance(summary, discord.Embed)
                else card(
                    "Server log · " + event.title(), summary, colour=theme.COMMUNITY
                )
            ),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def deleted(payload):
        await retract(
            bot.get_guild(payload.guild_id),
            message_ids={payload.message_id},
            deleted_posts={payload.message_id},
        )
        sticky = getattr(bot, "sticky_service", None)
        if sticky and payload.message_id in sticky.removed:
            return  # Actualic moved its own sticky message.
        guild = bot.get_guild(payload.guild_id)
        if guild and payload.channel_id != svc.config(guild.id).get("eventlog", {}).get(
            "channel"
        ):
            await message_log(
                guild,
                payload,
                "delete",
                getattr(getattr(payload, "cached_message", None), "author", None),
            )

    async def message_log(guild, payload, event, author, author_id=None):
        embed = card(
            "Message edited" if event == "edit" else "Message deleted",
            colour=theme.COMMUNITY,
        )
        field(
            embed,
            "Channel",
            identity(guild.get_channel(payload.channel_id), payload.channel_id),
        )
        field(embed, "Author", identity(author, author_id))
        field(embed, "Message ID", f"`{payload.message_id}`", inline=False)
        await log(guild, event, embed)

    # Reserve before sending: concurrent gateway updates share the same limit.
    recent_edits = OrderedDict()

    async def edited(payload):
        guild = bot.get_guild(payload.guild_id)
        if not guild or not svc.enabled(guild.id, "logging"):
            return
        cfg = svc.config(guild.id).get("eventlog", {})
        data = payload.data
        if (
            "edit" not in cfg.get("events", ())
            or payload.channel_id == cfg.get("channel")
            or "content" not in data
            or not data.get("edited_timestamp")
        ):
            return
        before = payload.cached_message
        author = data.get("author") or {}
        if before is not None:
            if (
                before.author.bot
                or before.webhook_id
                or before.content == data["content"]
            ):
                return
        elif not author.get("id") or author.get("bot") or data.get("webhook_id"):
            return

        now = monotonic()
        window = {
            mid: t for mid, t in recent_edits.get(guild.id, {}).items() if now - t < 10
        }
        if payload.message_id in window or len(window) >= 5:
            return
        window[payload.message_id] = now
        recent_edits[guild.id] = window
        recent_edits.move_to_end(guild.id)
        if len(recent_edits) > 4096:
            recent_edits.popitem(last=False)
        uid = author.get("id")
        member = before.author if before else guild.get_member(int(uid))
        await message_log(guild, payload, "edit", member, uid)

    async def audit(entry):
        if svc.enabled(entry.guild.id, "logging"):
            origin, reason = None, entry.reason
            match = JOURNAL.search(reason or "")
            if match and entry.user_id == getattr(bot.user, "id", None):
                reason = reason[:match.start()]
                try:
                    origin, reason = await asyncio.to_thread(moderation_source, entry, RUNTIME)
                except (sqlite3.Error, OSError, RuntimeError, ValueError):
                    pass
            elif match:
                from core.application_emojis import MAPPINGS
                if str(entry.user_id) in MAPPINGS:
                    reason = reason[:match.start()]
            report = audit_card(entry, origin, reason)
            if report:
                await log(entry.guild, *report)

    bot.community_log = log
    bot.add_listener(deleted, "on_raw_message_delete")
    bot.add_listener(edited, "on_raw_message_edit")
    bot.add_listener(audit, "on_audit_log_entry_create")
