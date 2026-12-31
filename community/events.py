import asyncio
import re
import sqlite3
from time import monotonic
from collections import OrderedDict
import discord
from discord.ext import commands
from community.log_cards import BOT_LIMIT, MESSAGE_LIMIT, PERSON_LIMIT, Happening, LogDesk, audit_card, log_card, member_card, message_card
from community.starboard import CLOWNS, install as install_starboard
from core.command_input import TextChannelReference, require_server_owner
from core.command_ui import UsageError, card
from core import theme
from core.paths import RUNTIME
from database.cases import find_operation
from moderation.reconciliation import read_intent

ADDED_WAIT = 0.25
JOURNAL = re.compile(r" \[Actualic:([0-9a-f]{32})\]$")


LOG_EVENTS = frozenset({"delete", "edit", "ban", "kick", "mute", "role", "channel", "protection", "join", "leave"})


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
            raise UsageError("Choose a channel only staff can see, then what to log: " + ", ".join(f"`{name}`" for name in sorted(events)) + ".")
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

    def destination(guild, event=None):
        if not guild or not svc.enabled(guild.id, "logging"):
            return None
        cfg = svc.config(guild.id).get("eventlog", {})
        if event is not None and event not in cfg.get("events", []):
            return None
        channel = guild.get_channel(cfg.get("channel") or 0)
        if not channel or channel.permissions_for(guild.default_role).view_channel:
            return None
        return channel

    async def post(guild, embed, earlier=None):
        channel = destination(guild)
        if channel is None:
            return None
        if earlier is not None and earlier.channel.id == channel.id:
            try:
                return await earlier.edit(embed=embed)
            except discord.NotFound:
                pass
        return await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    desk = LogDesk(post)

    async def log(guild, event, summary):
        if destination(guild, event) is None:
            return
        if event == "protection":
            embed = log_card("security_panic", summary, ["The details are with your protection alerts."], colour=theme.SECURITY)
            await desk.add(guild, ("protection",), Happening(event, summary, "security_panic", "", embed),
                           title="Lots of protection alerts", limit=MESSAGE_LIMIT)
            return
        await post(guild, card("Server log · " + event.title(), summary, colour=theme.LOG))

    async def deleted(payload):
        await retract(
            bot.get_guild(payload.guild_id),
            message_ids={payload.message_id},
            deleted_posts={payload.message_id},
        )
        sticky = getattr(bot, "sticky_service", None)
        if sticky and payload.message_id in sticky.removed:
            return
        guild = bot.get_guild(payload.guild_id)
        if guild and payload.channel_id != svc.config(guild.id).get("eventlog", {}).get(
            "channel"
        ):
            if destination(guild, "delete"):
                author = getattr(getattr(payload, "cached_message", None), "author", None)
                await desk.add(guild, ("deleted",), message_card(guild, payload, "delete", author),
                               title="Lots of messages deleted", limit=MESSAGE_LIMIT)

    async def joined(member):
        await came_or_went(member, True)

    async def left(member):
        if member.id != bot.user.id:
            await came_or_went(member, False)

    added = OrderedDict()

    async def who_added(member):
        for _ in range(12):
            if (member.guild.id, member.id) in added:
                break
            await asyncio.sleep(ADDED_WAIT)
        return added.pop((member.guild.id, member.id), None)

    async def came_or_went(member, joining):
        if destination(member.guild, "join" if joining else "leave"):
            adder = await who_added(member) if joining and member.bot else None
            await desk.add(member.guild, ("join" if joining else "leave",), member_card(member, joining, adder),
                           title=f"Lots of people {'joined' if joining else 'left'}", limit=MESSAGE_LIMIT)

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
        if destination(guild, "edit"):
            await post(guild, message_card(guild, payload, "edit", member, uid).embed)

    async def audit(entry):
        if svc.enabled(entry.guild.id, "logging"):
            if entry.action.name == "bot_add":
                added[entry.guild.id, getattr(entry.target, "id", None)] = entry.user_id
                if len(added) > 256:
                    added.popitem(last=False)
                return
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
            if report and destination(entry.guild, report.event):
                actor = (origin or {}).get("moderator_id") or entry.user_id
                machine = getattr(entry.user, "bot", False)
                await desk.add(entry.guild, ("audit", actor), report, hold=machine,
                               limit=BOT_LIMIT if machine else PERSON_LIMIT)

    bot.community_log = log
    bot.add_listener(joined, "on_member_join")
    bot.add_listener(left, "on_member_remove")
    bot.add_listener(deleted, "on_raw_message_delete")
    bot.add_listener(edited, "on_raw_message_edit")
    bot.add_listener(audit, "on_audit_log_entry_create")
