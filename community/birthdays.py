"""Birthdays: members save a day and month (no year) and servers can announce them.

Birthdays are stored under the member's ID, so ?mydata shows them and profile
deletion removes them. Server settings use "guild:<id>". Dates are UTC.
"""

import asyncio
import calendar
import logging
import re
from datetime import date, datetime, timezone
from time import time

import discord
from discord.ext import commands, tasks

from core.application_emojis import prefix
from core.theme import COMMUNITY, NEUTRAL
from core.command_input import RoleReference, TextChannelReference
from core.command_ui import UsageError, card, field
from core.paths import RUNTIME
from database.configuration import Configuration

log = logging.getLogger(__name__)

MONTHS = {name.casefold(): number for number, name in enumerate(calendar.month_name) if name}
MONTHS.update({name.casefold(): number for number, name in enumerate(calendar.month_abbr) if name})
MENTIONS_PER_MESSAGE = 20
REMOVAL_ATTEMPTS = 5
REMOVAL_BATCH = 25


def parse_date(text):
    """'14 March', 'March 14', '14/03' or '14-3' -> (month, day). Day first for numbers."""
    text = text.strip().casefold().replace(",", " ")
    words = re.findall(r"[a-z]+|[0-9]+", text)
    month = day = None
    if len(words) == 2 and words[0].isdigit() and words[1].isdigit():
        day, month = int(words[0]), int(words[1])
    elif len(words) == 2:
        number, name = (words[0], words[1]) if words[0].isdigit() else (words[1], words[0])
        if number.isdigit() and name in MONTHS:
            day, month = int(number), MONTHS[name]
    if not month or not 1 <= month <= 12 or not 1 <= day <= (29 if month == 2 else calendar.monthrange(2001, month)[1]):
        raise UsageError("Use a date like `14 March`, `March 14` or `14/03` (day first). No year needed.")
    return month, day


def is_today(record, today):
    month, day = record["month"], record["day"]
    if (month, day) == (today.month, today.day):
        return True
    # 29 February birthdays are celebrated on 28 February outside leap years.
    return (month, day) == (2, 29) and (today.month, today.day) == (2, 28) and not calendar.isleap(today.year)


def date_text(record):
    return f"{record['day']} {calendar.month_name[record['month']]}"


def guild_key(guild_id):
    return f"guild:{guild_id}"


def notice(title, text, *, icon="starboard_featured", colour=COMMUNITY, footer=None):
    """A short birthday confirmation in the same style as the birthday list."""
    embed = card(prefix(icon, title, limit=256), text, colour=colour)
    if footer:
        embed.set_footer(text=footer)
    return embed


class Birthdays(commands.Cog, name="Birthdays"):
    def __init__(self, bot, root=RUNTIME):
        self.bot = bot
        self.store = Configuration(root / "birthdays.json")

    @commands.Cog.listener()
    async def on_ready(self):
        if not self.daily.is_running():
            self.daily.start()

    async def cog_unload(self):
        self.daily.cancel()

    def settings(self, guild_id):
        return self.store.data.get(guild_key(guild_id)) or {}

    async def can_manage(self, ctx):
        member = await ctx.guild.fetch_member(ctx.author.id)
        if ctx.guild.owner_id != member.id and not member.guild_permissions.manage_guild:
            raise commands.MissingPermissions(["manage_guild"])
        return member


    @tasks.loop(minutes=10)
    async def daily(self):
        today = datetime.now(timezone.utc).date()
        stamp = today.isoformat()
        for key, cfg in list(self.store.data.items()):
            if not key.startswith("guild:"):
                continue
            guild = self.bot.get_guild(int(key.split(":", 1)[1]))
            if guild is None:
                continue
            try:
                if cfg.get("done") == stamp:
                    await self.remove_due_roles(guild, dict(cfg.get("pending_removals", {})))
                    continue
                await self.celebrate(guild, cfg, today)
                await asyncio.to_thread(self.store.patch, key, {"done": stamp})
            except Exception:  # noqa: BLE001 - one server must not stop the others
                log.exception("Birthday run failed in guild %s", guild.id)

    async def remove_due_roles(self, guild, pending):
        now = int(time())
        due = [(item, value) for item, value in pending.items()
               if value["attempts"] < REMOVAL_ATTEMPTS and value["retry_at"] <= now]
        for item, value in due[:REMOVAL_BATCH]:
            member_id, role_id = map(int, item.split(":"))
            role = guild.get_role(role_id)
            member = guild.get_member(member_id)
            retry = bool(role and not member and not getattr(guild, "chunked", True))
            if role and member and role in member.roles:
                retry = not (guild.me.guild_permissions.manage_roles and role < guild.me.top_role)
                if not retry:
                    try:
                        await member.remove_roles(role, reason="Birthday is over")
                    except discord.HTTPException:
                        retry = True
            if retry:
                attempts = value["attempts"] + 1
                pending[item] = {"attempts": attempts, "retry_at": now + 600 * 2 ** (attempts - 1)}
                if attempts == REMOVAL_ATTEMPTS:
                    log.warning("Birthday role %s still needs removing from member %s in guild %s.",
                                role_id, member_id, guild.id)
            else:
                pending.pop(item)
            await asyncio.to_thread(self.store.patch, guild_key(guild.id), {"pending_removals": dict(pending)})

    async def celebrate(self, guild, cfg, today):
        from community.auto_role import role_problem

        me = guild.me
        key = guild_key(guild.id)
        stamp = today.isoformat()
        pending = dict(cfg.get("pending_removals", {}))
        holders = list(cfg.get("holders", []))
        holder_role = cfg.get("holder_role") or cfg.get("role")
        if cfg.get("holder_day") != stamp:
            if holder_role:
                for member_id in holders:
                    pending.setdefault(f"{member_id}:{holder_role}", {"attempts": 0, "retry_at": 0})
            await asyncio.to_thread(self.store.patch, key, {
                "pending_removals": dict(pending), "holders": [], "holder_role": None, "holder_day": stamp,
            })
            holders = []
            holder_role = None
        await self.remove_due_roles(guild, pending)

        role = guild.get_role(cfg.get("role") or 0)
        can_role = role and me.guild_permissions.manage_roles and role_problem(guild, None, role) is None
        celebrating = [
            member for member in guild.members
            if not member.bot and (record := self.store.data.get(str(member.id))) and is_today(record, today)
        ]
        if can_role and holder_role in (None, role.id):
            for member in celebrating:
                if role in member.roles or f"{member.id}:{role.id}" in pending:
                    continue
                if member.id not in holders:
                    holders.append(member.id)
                    # Track the grant before contacting Discord, even if the outcome is uncertain.
                    await asyncio.to_thread(self.store.patch, key, {"holders": list(holders), "holder_role": role.id})
                try:
                    await member.add_roles(role, reason="Birthday")
                except (discord.Forbidden, discord.NotFound):
                    holders.remove(member.id)
                    await asyncio.to_thread(self.store.patch, key, {"holders": list(holders)})
                except discord.HTTPException:
                    log.warning("Birthday role grant could not be confirmed in guild %s.", guild.id)
        channel = guild.get_channel(cfg.get("channel") or 0)
        if not celebrating or channel is None or not channel.permissions_for(me).send_messages:
            return
        for start in range(0, len(celebrating), MENTIONS_PER_MESSAGE):
            group = celebrating[start:start + MENTIONS_PER_MESSAGE]
            names = ", ".join(member.mention for member in group)
            try:
                await channel.send(prefix("starboard_featured", f"Happy birthday {names}!"),
                                   allowed_mentions=discord.AllowedMentions(users=group, roles=False, everyone=False))
            except discord.HTTPException:
                return


    @commands.group(name="birthday", aliases=["bday", "birthdays"], invoke_without_command=True,
                    case_insensitive=True, help="Save your birthday (day and month only) and see upcoming ones.")
    @commands.guild_only()
    async def birthday(self, ctx):
        mine = self.store.data.get(str(ctx.author.id))
        today = datetime.now(timezone.utc).date()

        def days_until(record):
            for year in (today.year, today.year + 1):
                day = record["day"]
                if (record["month"], day) == (2, 29) and not calendar.isleap(year):
                    day = 28
                upcoming = date(year, record["month"], day)
                if upcoming >= today:
                    return (upcoming - today).days
            return 366

        upcoming = sorted(
            ((days_until(record), member) for member in ctx.guild.members
             if not member.bot and (record := self.store.data.get(str(member.id)))),
            key=lambda pair: pair[0],
        )[:10]
        today_members = [member.mention for days, member in upcoming if days == 0]
        description = "**Today** · " + ", ".join(today_members) if today_members else None
        embed = card(prefix("starboard_featured", "Birthdays", limit=256), description, colour=COMMUNITY)
        dates = [f"**{date_text(self.store.data[str(member.id)])}** · {member.mention}"
                 for days, member in upcoming if days]
        if dates:
            field(embed, "Coming up", "\n".join(dates), inline=False)
        elif not today_members:
            embed.description = "No birthdays have been shared here yet."
        field(embed, "Your birthday", (
            f"**{date_text(mine)}** · `{ctx.clean_prefix}birthday remove` to hide it."
            if mine else f"`{ctx.clean_prefix}birthday set 14 March` · Day and month only."
        ), inline=False)
        cfg = self.settings(ctx.guild.id)
        channel = ctx.guild.get_channel(cfg.get("channel") or 0)
        role = ctx.guild.get_role(cfg.get("role") or 0)
        if channel or role or ctx.author.guild_permissions.manage_guild:
            settings = f"Announcements in {channel.mention}" if channel else "Announcements off"
            if role:
                settings += f" · {role.mention}"
            if not channel and ctx.author.guild_permissions.manage_guild:
                settings += f" · `{ctx.clean_prefix}birthday channel #channel`"
            field(embed, "Server settings", settings, inline=False)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @birthday.command(name="set", help="Save your birthday, day and month only. Example: ?birthday set 14 March")
    async def set_birthday(self, ctx, *, date: str):
        month, day = parse_date(date)
        await asyncio.to_thread(self.store.put, str(ctx.author.id), {"month": month, "day": day})
        await ctx.send(embed=notice(
            "Birthday saved", f"## {date_text({'month': month, 'day': day})}\n"
            "-# Shown in every server you share with Actualic that has birthdays on.",
            footer=f"{ctx.clean_prefix}birthday remove deletes it"))

    @birthday.command(name="remove", aliases=["clear", "delete"], help="Delete your saved birthday.")
    async def remove_birthday(self, ctx):
        await asyncio.to_thread(self.store.remove, str(ctx.author.id))
        await ctx.send(embed=notice("Birthday deleted", "It no longer shows in any server.", icon="reply_success",
                                    colour=NEUTRAL))

    @birthday.command(name="channel", help="Manage Server: where birthdays are announced. Use off to stop.")
    @commands.guild_only()
    async def set_channel(self, ctx, *, channel: str):
        await self.can_manage(ctx)
        if channel.casefold() == "off":
            await asyncio.to_thread(self.store.patch, guild_key(ctx.guild.id), {"channel": None})
            await ctx.send(embed=notice("Birthday announcements off", "Saved birthdays still show in "
                                        f"`{ctx.clean_prefix}birthday`.", colour=NEUTRAL))
            return
        target = await TextChannelReference().convert(ctx, channel)
        if not target.permissions_for(ctx.guild.me).send_messages:
            raise UsageError(f"Actualic needs Send Messages in {target.mention}.")
        await asyncio.to_thread(self.store.patch, guild_key(ctx.guild.id), {"channel": target.id})
        await ctx.send(embed=notice("Birthday announcements on", f"Birthdays are announced in {target.mention}.",
                                    footer=f"{ctx.clean_prefix}birthday channel off stops them"))

    @birthday.command(name="role", help="Manage Server: a role given for the day. Use off to stop.")
    @commands.guild_only()
    async def set_role(self, ctx, *, role: str):
        member = await self.can_manage(ctx)
        if role.casefold() == "off":
            await asyncio.to_thread(self.store.patch, guild_key(ctx.guild.id), {"role": None})
            await ctx.send(embed=notice("Birthday role off", "Members won't get a role on their birthday.",
                                        colour=NEUTRAL))
            return
        from community.auto_role import role_problem

        target = await RoleReference().convert(ctx, role)
        me = ctx.guild.me
        problem = role_problem(ctx.guild, member, target)
        if problem:
            raise UsageError(problem.replace("given to everyone who joins", "given out automatically"))
        if not me.guild_permissions.manage_roles:
            raise UsageError("Actualic needs Manage Roles to give the birthday role.")
        await asyncio.to_thread(self.store.patch, guild_key(ctx.guild.id), {"role": target.id})
        await ctx.send(embed=notice("Birthday role set", f"Members get {target.mention} for the day.",
                                    footer=f"{ctx.clean_prefix}birthday role off stops it"),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        await asyncio.to_thread(self.store.remove, guild_key(guild.id))
