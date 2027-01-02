import asyncio
import logging
from collections import OrderedDict, deque
from dataclasses import dataclass, field as made
from datetime import datetime, timedelta
from time import monotonic, time

import discord

from core import theme
from core.application_emojis import prefix, replace_leading
from core.command_ui import card, field, safe
from security.protection_rules import gained_permissions
from security.security_reports import SENSITIVE

log = logging.getLogger(__name__)
BOT_LIMIT, PERSON_LIMIT, MESSAGE_LIMIT = 3, 10, 5
MINUTE = 60
HOLD, LONGEST_HOLD = 3, 10
UPDATE_EVERY = 10
QUIET = 30
LONGEST = 600
NAMES = 50
RUNS = 1000
NEW_ACCOUNT = timedelta(days=7)

AUDIT = {
    "ban": ("ban", "Member banned", "Members banned", "mod_ban"),
    "kick": ("kick", "Member kicked", "Members kicked", "mod_kick"),
    "member_role_update": ("role", "Member roles changed", "Member roles changed", "log_member_edit"),
    "role_create": ("role", "Role created", "Roles created", "log_role_add"),
    "role_delete": ("role", "Role deleted", "Roles deleted", "log_role_remove"),
    "role_update": ("role", "Role updated", "Roles updated", "log_role_edit"),
    "channel_create": ("channel", "Channel created", "Channels created", "log_channel_add"),
    "channel_delete": ("channel", "Channel deleted", "Channels deleted", "log_channel_remove"),
    "channel_update": ("channel", "Channel updated", "Channels updated", "log_channel_edit"),
    "guild_update": ("server", "Server updated", "Server updates", "diag_server"),
    "emoji_create": ("server", "Emoji added", "Emojis added", "log_plus"),
    "emoji_update": ("server", "Emoji renamed", "Emojis renamed", "diag_server"),
    "emoji_delete": ("server", "Emoji deleted", "Emojis deleted", "log_minus"),
    "webhook_create": ("server", "Webhook created", "Webhooks created", "log_plus"),
    "webhook_update": ("server", "Webhook updated", "Webhooks updated", "diag_server"),
    "webhook_delete": ("server", "Webhook deleted", "Webhooks deleted", "log_minus"),
    "message_bulk_delete": ("delete", "Messages cleared", "Messages cleared", "log_message_clear"),
}
CHANGES = (
    ("name", "Name"), ("colour", "Colour"), ("position", "Position"), ("hoist", "Displayed separately"),
    ("mentionable", "Mentionable"), ("slowmode_delay", "Slowmode"), ("nsfw", "Age restricted"),
    ("bitrate", "Bitrate"), ("user_limit", "User limit"), ("verification_level", "Verification level"),
    ("explicit_content_filter", "Media filter"), ("vanity_url_code", "Custom invite"),
)
PICTURES = (("icon", "Icon"), ("banner", "Banner"), ("splash", "Invite background"))
WHOLE = ("role", "channel", "emoji", "webhook")
UNITS = {"slowmode_delay": " seconds", "bitrate": " bps"}


@dataclass
class Happening:
    event: str
    label: str
    emoji: str
    name: str
    embed: discord.Embed
    count: int = 1
    who: str = ""
    reason: str = ""
    strong: list = made(default_factory=list)


def person(obj, fallback=None, *, gone=False):
    identifier = getattr(obj, "id", None) or fallback
    name = getattr(obj, "name", None)
    if not identifier:
        return "Unknown"
    return f"<@{identifier}>" + (f" · **{safe(name, 100)}**" if gone and name else "")


def role_list(guild, roles, limit=30):
    roles = list(roles)
    shown = [f"<@&{role.id}>" if guild.get_role(role.id) else f"**{safe(getattr(role, 'name', None) or 'A deleted role', 60)}**"
             for role in roles[:limit]]
    return " ".join(shown) + (f" and {len(roles) - limit} more" if len(roles) > limit else "")


def picture(obj):
    return getattr(getattr(obj, "display_avatar", None), "url", None)


def log_card(emoji, title, lines, *, colour=theme.LOG, avatar=None, footer=None, when=None):
    embed = card(prefix(emoji, title, limit=256), "\n".join(line for line in lines if line), colour=colour)
    if avatar:
        embed.set_thumbnail(url=avatar)
    if footer:
        embed.set_footer(text=footer)
    embed.timestamp = when or discord.utils.utcnow()
    return embed


def shown(attribute, value):
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if value is None or attribute == "user_limit" and not value:
        return "None"
    if attribute == "slowmode_delay" and not value:
        return "Off"
    return safe(str(value), 100) + UNITS.get(attribute, "")


def changes(before, after, *, whole):
    for attribute, label in CHANGES:
        if not (hasattr(before, attribute) or hasattr(after, attribute)):
            continue
        old, new = getattr(before, attribute, None), getattr(after, attribute, None)
        if whole:
            value = old if new is None else new
            if attribute not in ("name", "position", "bitrate") and value and getattr(value, "value", True):
                yield f"**{label}** {shown(attribute, value)}"
        elif old != new:
            yield f"**{label}** {shown(attribute, old)} → {shown(attribute, new)}"
    for attribute, label in () if whole else PICTURES:
        if getattr(before, attribute, None) != getattr(after, attribute, None):
            yield f"**{label}** {'changed' if getattr(after, attribute, None) else 'removed'}"


def channel_kind(channel, changed):
    kind = getattr(changed, "type", None) or getattr(channel, "type", None)
    kind = kind if isinstance(kind, discord.ChannelType) else None
    name = {"text": "Text channel", "voice": "Voice channel", "category": "Category", "news": "Announcement channel",
            "stage_voice": "Stage", "forum": "Forum", "media": "Media channel"}.get(kind.name if kind else "")
    category = getattr(channel, "category_id", None)
    return name and name + (f" in <#{category}>" if type(category) is int else "")


def audit_card(entry, origin=None, reason=None):
    action, before, after, target = entry.action.name, entry.before, entry.after, entry.target
    timeout = action == "member_update" and hasattr(after, "timed_out_until")
    if timeout:
        until = after.timed_out_until
        event, emoji = "mute", "mod_timeout"
        title, label = ("Timeout removed", "Timeouts removed") if until is None else ("Member timed out", "Members timed out")
    elif action in AUDIT:
        event, title, label, emoji = AUDIT[action]
    else:
        return None
    guild, kind = entry.guild, action.split("_")[0]
    target_id = getattr(target, "id", None)
    find = {"role": guild.get_role, "channel": guild.get_channel, "message": guild.get_channel,
            **dict.fromkeys(("guild", "emoji", "webhook"), lambda _: None)}.get(kind, guild.get_member)
    if target_id and not getattr(target, "name", None):
        target = find(target_id) or target
    gone = action.endswith("_delete") and kind != "message"
    name = getattr(target, "name", None) or getattr(before if gone else after, "name", None) or "Unknown"
    actor_id = (origin or {}).get("moderator_id") or entry.user_id
    actor = guild.get_member(actor_id) if actor_id != entry.user_id or not entry.user else entry.user
    count = 1
    about = None
    if kind in ("role", "channel"):
        name = ("#" if kind == "channel" else "") + name
        subject = f"**{safe(name, 160)}**"
        if target_id and not gone:
            subject = name = f"<{'@&' if kind == 'role' else '#'}{target_id}>"
        if kind == "channel" and not action.endswith("_update"):
            about = channel_kind(target, before if gone else after)
    elif event == "server":
        subject = f"**{safe(name, 160)}**"
        place = getattr(getattr(after, "channel", None) or getattr(before, "channel", None), "id", None)
        about = f"In <#{place}>" if kind == "webhook" and place else None
    elif kind == "message":
        count = getattr(getattr(entry, "extra", None), "count", 1)
        name = f"<#{target_id}>"
        subject = f"**{count}** message{'' if count == 1 else 's'} in {name}"
    else:
        removed = event in ("ban", "kick")
        subject = person(target, target_id, gone=removed)
        if not removed and target_id:
            name = f"<@{target_id}>"
        elif isinstance(joined := getattr(target, "joined_at", None), datetime):
            about = f"Joined {discord.utils.format_dt(joined, 'R')}"
    who = person(actor, actor_id)
    if actor_id != entry.user_id:
        who += " using Actualic"
    embed = log_card(
        emoji, title, (subject, about), when=entry.created_at,
        colour=theme.ERROR if event in ("ban", "kick") or gone else theme.SUCCESS if action.endswith("_create") else theme.LOG,
        avatar=picture(target) if kind not in (*WHOLE, "guild", "message") else None)
    field(embed, prefix("log_by", "Done by"), who)
    if timeout:
        old = getattr(before, "timed_out_until", None)
        if isinstance(old, datetime):
            field(embed, "Was until", discord.utils.format_dt(old, "f"))
        if isinstance(until, datetime):
            field(embed, "Until", discord.utils.format_dt(until, "f"))
            if until > entry.created_at:
                field(embed, "Length", str(until - entry.created_at).split(".")[0])
    for heading, mark, diff in (("Roles added", "log_plus", after), ("Roles removed", "log_minus", before)):
        roles = getattr(diff, "roles", ())
        if roles:
            field(embed, prefix(mark, heading), role_list(guild, roles), inline=False)
    whole = kind in WHOLE and not action.endswith("_update")
    different = list(changes(before, after, whole=whole))
    if different:
        field(embed, "Details" if whole else "Changes", "\n".join(different), inline=False)
    old, new = getattr(before, "permissions", None), getattr(after, "permissions", None)
    if isinstance(old, discord.Permissions) and isinstance(new, discord.Permissions):
        for heading, mark, bits in (("Permissions granted", "log_plus", new.value & ~old.value),
                                    ("Permissions removed", "log_minus", old.value & ~new.value)):
            if bits:
                field(embed, prefix(mark, heading),
                      ", ".join(k.replace("_", " ") for k, on in discord.Permissions(bits) if on), inline=False)
    strong = gained_permissions(entry) if kind == "role" or action == "member_role_update" else []
    if strong and action == "role_create":
        field(embed, replace_leading("⚠️ Strong permissions"), ", ".join(strong), inline=False)
    reason = entry.reason if reason is None else reason
    if reason == "No reason provided.":
        reason = ""
    if reason:
        field(embed, prefix("log_note", "Reason"), safe(reason, 500), inline=False)
    return Happening(event, label, emoji, name, embed, count=count, who=who, reason=reason or "", strong=strong)


def message_card(guild, payload, event, author, author_id=None):
    edited = event == "edit"
    name = f"<#{payload.channel_id}>"
    emoji = "log_message_edit" if edited else "log_message_remove"
    known = author is not None or author_id
    lines = [f"In <#{payload.channel_id}>"]
    files = getattr(getattr(payload, "cached_message", None), "attachments", None)
    if isinstance(files, (list, tuple)) and files:
        lines.append(f"Had {len(files)} file{'' if len(files) == 1 else 's'} attached")
    if edited:
        lines.append(f"[Go to the message](https://discord.com/channels/{guild.id}/{payload.channel_id}/{payload.message_id})")
    embed = log_card(emoji, "Message edited" if edited else "Message deleted", lines, avatar=picture(author),
                     colour=theme.WARNING if edited else theme.ERROR)
    field(embed, prefix("log_by", "Written by"), person(author, author_id) if known else "Too old for Actualic to know")
    field(embed, "Sent", discord.utils.format_dt(discord.utils.snowflake_time(payload.message_id), "R"))
    return Happening(event, "Messages edited" if edited else "Messages deleted", emoji, name, embed)


def member_card(member, joined, added_by=None):
    kind = "Bot" if member.bot else "Member"
    lines = [person(member, gone=not joined)]
    if joined:
        lines.append(f"Account made {discord.utils.format_dt(member.created_at, 'R')}")
        if discord.utils.utcnow() - member.created_at < NEW_ACCOUNT:
            lines.append(replace_leading("⚠️ **This account is new**"))
    elif member.joined_at:
        lines.append(f"Joined {discord.utils.format_dt(member.joined_at, 'R')}")
    if member.guild.member_count:
        lines.append(f"-# {member.guild.member_count:,} members now")
    emoji = "log_member_join" if joined else "log_member_leave"
    embed = log_card(emoji, f"{kind} {'joined' if joined else 'left'}", lines, avatar=picture(member),
                     colour=theme.SUCCESS if joined else theme.ERROR)
    if joined and added_by:
        field(embed, prefix("log_by", "Added by"), f"<@{added_by}>")
    roles = [role for role in reversed(member.roles) if not role.is_default()]
    if roles and not joined:
        field(embed, "Roles they had", role_list(member.guild, roles, 15), inline=False)
    if joined and member.bot:
        powers = [flag.replace("_", " ") for flag in SENSITIVE if getattr(member.guild_permissions, flag, False)]
        if powers:
            field(embed, replace_leading("⚠️ Strong permissions"), ", ".join(powers), inline=False)
    return Happening("join" if joined else "leave", "Members joined" if joined else "Members left", emoji,
                     f"<@{member.id}>" if joined else member.name, embed)


@dataclass
class Tally:
    emoji: str
    count: int = 0
    names: dict = made(default_factory=dict)


def some(names, count):
    listed = [safe(name, 40) for name in list(names)[:10]]
    more = count - len(listed)
    return ", ".join(listed) + (f" and {more} more" if more > 0 else "")


class Run:
    def __init__(self, guild, title, limit):
        self.guild, self.title, self.limit = guild, title, limit
        self.sent = deque()
        self.held = []
        self.task = self.message = None
        self.tallies = {}
        self.strong = {}
        self.reasons = set()
        self.who = self.event = ""
        self.changed = False
        self.began = self.last = 0.0
        self.first = self.latest = 0

    def busy(self):
        while self.sent and monotonic() - self.sent[0] > MINUTE:
            self.sent.popleft()
        return len(self.sent) + len(self.held) > self.limit

    def count(self, item):
        if not self.tallies:
            self.began, self.first = monotonic(), int(time())
        tally = self.tallies.setdefault(item.label, Tally(item.emoji))
        tally.count += item.count
        if len(tally.names) < NAMES:
            tally.names[item.name] = None
        if item.strong and len(self.strong) < NAMES:
            self.strong[item.name] = None
        if len(self.reasons) < 2:
            self.reasons.add(item.reason)
        self.who = item.who or self.who
        self.changed, self.last, self.latest = True, monotonic(), int(time())

    def embed(self):
        span = f"<t:{self.first}:T>" + (f" to <t:{self.latest}:T>" if self.latest > self.first else "")
        bad = any(word in label for label in self.tallies for word in ("deleted", "banned", "kicked"))
        embed = log_card("log_busy", self.title, [span], colour=theme.ERROR if bad else theme.LOG)
        if self.who:
            field(embed, prefix("log_by", "Done by"), self.who)
        for label, tally in self.tallies.items():
            total = max(len(tally.names), tally.count) if len(tally.names) >= NAMES else len(tally.names)
            field(embed, prefix(tally.emoji, f"{label} × {tally.count:,}"), some(tally.names, total))
        if self.strong:
            field(embed, replace_leading("⚠️ Strong permissions went to"), some(self.strong, len(self.strong)))
        if len(self.reasons) == 1 and (reason := next(iter(self.reasons))):
            field(embed, prefix("log_note", "Reason"), safe(reason, 300))
        return embed


class LogDesk:
    def __init__(self, post):
        self.post = post
        self.runs = OrderedDict()

    async def add(self, guild, key, item, *, title="Lots of changes at once", limit=PERSON_LIMIT, hold=False):
        key = (guild.id, *key)
        run = self.runs.get(key)
        if run is None:
            self.tidy()
            if len(self.runs) >= RUNS:
                await self.send(guild, item.embed, item.event)
                return
            run = self.runs[key] = Run(guild, title, limit)
        run.guild, run.event = guild, item.event
        if run.tallies:
            run.count(item)
            return
        run.held.append(item)
        if hold:
            run.last = monotonic()
            if run.task is None:
                run.began = run.last
                run.task = asyncio.create_task(self.settle(key, run))
        else:
            await self.release(key, run)

    def tidy(self):
        if len(self.runs) < RUNS // 2:
            return
        for key, run in list(self.runs.items()):
            if run.task is None and not run.held and not run.tallies and (not run.sent or monotonic() - run.sent[-1] > MINUTE):
                del self.runs[key]

    async def settle(self, key, run):
        while (wait := min(run.last + HOLD, run.began + LONGEST_HOLD) - monotonic()) > 0:
            await asyncio.sleep(wait)
        run.task = None
        await self.release(key, run)

    async def release(self, key, run):
        if run.busy():
            for item in run.held:
                run.count(item)
            run.held = []
            run.task = asyncio.create_task(self.follow(key, run))
            return
        ready, run.held = run.held, []
        run.sent.extend([monotonic()] * len(ready))
        for item in ready:
            await self.send(run.guild, item.embed, item.event)

    async def follow(self, key, run):
        while True:
            if run.changed:
                run.changed = False
                run.message = await self.send(run.guild, run.embed(), run.event, run.message) or run.message
            await asyncio.sleep(UPDATE_EVERY)
            now = monotonic()
            if not run.changed and (now - run.last > QUIET or now - run.began > LONGEST):
                break
            if now - run.began > LONGEST:
                await self.send(run.guild, run.embed(), run.event, run.message)
                break
        if self.runs.get(key) is run:
            del self.runs[key]

    async def send(self, guild, embed, event, earlier=None):
        try:
            return await self.post(guild, embed, earlier, event)
        except discord.HTTPException:
            log.warning("A server log message couldn't be sent.")
            return None
