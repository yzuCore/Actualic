import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

from community.stats_card import BEFORE, FIRST, SECOND, Card, writable
from core.command_input import MemberReference, TextChannelReference
from core.command_ui import BriefUsageError, OwnedView, UsageError, no_pings
from core.modules import Module
from core.paths import RUNTIME
from database.storage import _connection

PERIODS = {"7": 7, "7d": 7, "week": 7, "30": 30, "30d": 30, "month": 30}
SPAN = {7: "week", 30: "month"}
KEPT = 31
ROWS = 10


def today():
    return int(datetime.now(timezone.utc).timestamp()) // 86400


def label(day, days):
    stamp = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(days=day)
    if day == today():
        return "Today"
    return f"{stamp:%a}" if days == 7 else f"{stamp.day} {stamp:%b}"


def labels(days, last=None):
    last = today() if last is None else last
    return [label(day, days) for day in range(last - days + 1, last + 1)]


@dataclass
class Count:
    by_day: dict
    since: int | None

    def values(self, days, last=None):
        last = today() if last is None else last
        return [self.by_day.get(day, 0) for day in range(last - days + 1, last + 1)]

    def total(self, days, last=None):
        return sum(self.values(days, last))

    def change(self, days):
        yesterday = today() - 1
        if self.since is None or self.since > yesterday - days * 2 + 1:
            return None
        before = self.total(days, yesterday - days)
        return (self.total(days, yesterday) - before) / before if before else None


def exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def xp_count(db, guild, member=None):
    if not exists(db, "activity_daily"):
        return Count({}, None)
    since = db.execute("SELECT min(day) FROM activity_daily WHERE guild=?", (guild,)).fetchone()[0]
    who, args = ("", (guild,)) if member is None else (" AND member=?", (guild, member))
    return Count(dict(db.execute(f"SELECT day,sum(xp) FROM activity_daily WHERE guild=?{who} GROUP BY day", args)), since)


def hourly_count(db, guild, kind, channel=None):
    if not exists(db, "community_insights"):
        return Count({}, None)
    since = db.execute("SELECT min(hour)/24+1 FROM community_insights WHERE guild=?", (guild,)).fetchone()[0]
    where, args = ("", (guild, kind)) if channel is None else (" AND channel=?", (guild, kind, channel))
    return Count(dict(db.execute(f"SELECT hour/24,sum(count) FROM community_insights WHERE guild=? AND kind=?{where} GROUP BY hour/24", args)), since)


def active_members(db, guild, days, last=None):
    last = today() if last is None else last
    if not exists(db, "activity_daily"):
        return 0
    return db.execute("SELECT count(DISTINCT member) FROM activity_daily WHERE guild=? AND day BETWEEN ? AND ?",
                      (guild, last - days + 1, last)).fetchone()[0]


def read_server(root, guild):
    with _connection(root) as db:
        counts = {kind: hourly_count(db, guild, kind) for kind in ("messages", "joins", "leaves", "voice_minutes")}
        members = {days: active_members(db, guild, days) for days in SPAN}
        return counts | {"xp": xp_count(db, guild), "members": members}


def read_member(root, guild, member):
    with _connection(root) as db:
        total = db.execute("SELECT xp FROM activity WHERE guild=? AND member=?", (guild, member)).fetchone() if exists(db, "activity") else None
        rank = 1 + db.execute("SELECT count(*) FROM activity WHERE guild=? AND (xp>? OR (xp=? AND member<?))",
                              (guild, total[0], total[0], member)).fetchone()[0] if total else None
        return xp_count(db, guild, member), total[0] if total else 0, rank


def read_channels(root, guild, channels):
    with _connection(root) as db:
        return [hourly_count(db, guild, "messages", channel) for channel in channels], hourly_count(db, guild, "messages")


def busiest_hour(root, guild, channel, days):
    with _connection(root) as db:
        row = db.execute("""SELECT hour%24,sum(count) AS total FROM community_insights WHERE guild=? AND kind='messages' AND channel=?
                            AND hour>=? GROUP BY hour%24 ORDER BY total DESC,hour%24 LIMIT 1""",
                         (guild, channel, (today() - days + 1) * 24)).fetchone()
        return row[0] if row else None


def read_board(root, guild, kind, days):
    first = today() - days + 1
    with _connection(root) as db:
        if kind == "members":
            return db.execute("SELECT member,sum(xp) AS total FROM activity_daily WHERE guild=? AND day>=? GROUP BY member "
                              "ORDER BY total DESC,member LIMIT 200", (guild, first)).fetchall() if exists(db, "activity_daily") else []
        return db.execute("SELECT channel,sum(count) AS total FROM community_insights WHERE guild=? AND kind='messages' AND hour>=? "
                          "GROUP BY channel ORDER BY total DESC,channel LIMIT 200", (guild, first * 24)).fetchall() \
            if exists(db, "community_insights") else []


def voice(minutes):
    return f"{minutes / 60:,.0f}h" if minutes >= 60 else f"{minutes}m"


def plural(number, word):
    return f"{number:,} {word}{'' if number == 1 else 's'}"


def member_name(member):
    return writable(member.display_name, member.name)


def channel_name(channel):
    return "#" + (writable(channel.name) or "channel")


class StatsView(OwnedView):
    def __init__(self, ctx, cog, make, days):
        super().__init__(ctx)
        self.cog, self.make, self.days = cog, make, days
        self.mark()

    def mark(self):
        for days, button in ((7, self.week), (30, self.month)):
            button.disabled = days == self.days

    async def show(self, interaction, days):
        await interaction.response.defer()
        try:
            picture = await self.cog.picture(self.make, days)
        except UsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        self.days = days
        self.mark()
        await interaction.edit_original_response(attachments=[picture], view=self)

    @discord.ui.button(label="7 days")
    async def week(self, interaction, button):
        await self.show(interaction, 7)

    @discord.ui.button(label="30 days")
    async def month(self, interaction, button):
        await self.show(interaction, 30)


class Stats(commands.Cog):
    def __init__(self, bot, root=RUNTIME):
        self.bot, self.root = bot, root
        self.slots = asyncio.Semaphore(2)

    def counting(self, guild):
        settings = self.bot.community
        return settings.enabled(guild.id, "levels"), settings.config(guild.id).get("insights") is True

    def need(self, ctx, *, xp=False, insights=False):
        levels, hourly = self.counting(ctx.guild)
        if xp and not levels:
            raise UsageError(f"This uses XP, and Levels is off in this server. An administrator can turn it on with `{ctx.clean_prefix}modules levels on`.")
        if insights and not hourly:
            raise UsageError(f"Messages aren't being counted in this server. The server owner can turn that on with `{ctx.clean_prefix}insights on`.")

    async def picture(self, make, days):
        async with self.slots:
            card, words = await make(days)
            return discord.File(await asyncio.to_thread(card), "stats.png", description=words[:1000])

    async def show(self, ctx, make, days):
        async with ctx.typing():
            picture = await self.picture(make, days)
        view = StatsView(ctx, self, make, days)
        view.message = await ctx.send(file=picture, view=view, allowed_mentions=discord.AllowedMentions.none())

    async def face(self, asset):
        if asset is None:
            return None
        try:
            async with asyncio.timeout(5):
                return await asset.replace(size=256, static_format="png").read()
        except (discord.HTTPException, TimeoutError, ValueError, OSError):
            return None

    def split(self, ctx, words):
        rest, _, last = words.strip().rpartition(" ")
        if last.casefold() in PERIODS:
            return rest.strip(), PERIODS[last.casefold()]
        if last.isdecimal() and len(last) < 5:
            raise UsageError("Choose 7 or 30 days.")
        return words.strip(), 7

    @commands.group(invoke_without_command=True)
    @commands.guild_only()
    @commands.cooldown(3, 20, commands.BucketType.user)
    async def stats(self, ctx, *, days: str = ""):
        await self.server_card(ctx, days)

    @stats.command()
    @commands.guild_only()
    @commands.cooldown(3, 20, commands.BucketType.user)
    async def server(self, ctx, *, days: str = ""):
        await self.server_card(ctx, days)

    async def server_card(self, ctx, words):
        rest, days = self.split(ctx, words)
        if rest:
            raise UsageError("Choose server, member, channel, compare or leaderboard.")
        levels, hourly = self.counting(ctx.guild)
        if not levels and not hourly:
            raise UsageError(f"Nothing is being counted in this server yet. `{ctx.clean_prefix}modules levels on` counts XP, and the server owner "
                             f"can count messages, joins and voice time with `{ctx.clean_prefix}insights on`.")
        face = await self.face(ctx.guild.icon)

        async def make(days):
            data = await asyncio.to_thread(read_server, self.root, ctx.guild.id)
            tiles = []
            if hourly:
                joins, leaves = data["joins"].total(days), data["leaves"].total(days)
                tiles += [("Messages", f"{data['messages'].total(days):,}", data["messages"].change(days), ""),
                          ("In voice", voice(data["voice_minutes"].total(days)), data["voice_minutes"].change(days), ""),
                          ("Joined", f"{joins:,}", None, f"{leaves:,} left")]
            if levels:
                tiles += [("XP earned", f"{data['xp'].total(days):,}", data["xp"].change(days), ""),
                          ("Active members", f"{data['members'][days]:,}", None, f"of {ctx.guild.member_count or 0:,}")]
            chart, title = (data["messages"], "Messages a day") if hourly else (data["xp"], "XP earned a day")
            values = chart.values(days)
            name = writable(ctx.guild.name, "This server")

            def draw():
                card = Card(name, f"Last {days} days", face)
                card.tiles(tiles, SPAN[days])
                card.columns(f"{title} · UTC", values, labels(days))
                return card.png()
            return draw, f"{name}, last {days} days. " + ", ".join(f"{what}: {value}" for what, value, *_ in tiles)
        await self.show(ctx, make, days)

    @stats.command()
    @commands.guild_only()
    @commands.cooldown(3, 20, commands.BucketType.user)
    async def member(self, ctx, *, member: str = ""):
        words, days = self.split(ctx, member)
        self.need(ctx, xp=True)
        target = await MemberReference().convert(ctx, words) if words else ctx.author
        if target.bot:
            raise BriefUsageError("Bots don't earn XP.")
        face = await self.face(target.display_avatar)

        async def make(days):
            count, total, rank = await asyncio.to_thread(read_member, self.root, ctx.guild.id, target.id)
            values = count.values(days)
            best = max(values)
            tiles = [("XP earned", f"{sum(values):,}", count.change(days), ""),
                     ("Active days", f"{sum(map(bool, values))}", None, f"of {days}"),
                     ("Best day", f"{best:,} XP" if best else "None yet", None, labels(days)[values.index(best)] if best else ""),
                     ("Level", f"{total // 100:,}", None, f"#{rank:,} in the server" if rank else "Not ranked yet")]
            name = member_name(target)

            def draw():
                card = Card(name, f"{writable(ctx.guild.name, 'This server')} · Last {days} days", face)
                card.tiles(tiles, SPAN[days])
                card.columns("XP earned a day · UTC", values, labels(days))
                return card.png()
            return draw, f"{name}, last {days} days. " + ", ".join(f"{what}: {value}" for what, value, *_ in tiles)
        await self.show(ctx, make, days)

    def visible(self, ctx, channel):
        if channel.guild.id != ctx.guild.id or not channel.permissions_for(ctx.author).view_channel:
            raise BriefUsageError("Choose a channel in this server that you can see.")

    @stats.command()
    @commands.guild_only()
    @commands.cooldown(3, 20, commands.BucketType.user)
    async def channel(self, ctx, *, channel: str = ""):
        words, days = self.split(ctx, channel)
        self.need(ctx, insights=True)
        target = await TextChannelReference().convert(ctx, words) if words else ctx.channel
        if not isinstance(target, discord.TextChannel):
            raise UsageError("Choose a text channel, such as `#general`.")
        face = await self.face(ctx.guild.icon)

        async def make(days):
            self.visible(ctx, target)
            (count,), everything = await asyncio.to_thread(read_channels, self.root, ctx.guild.id, [target.id])
            values, overall = count.values(days), everything.total(days)
            if not any(values):
                raise BriefUsageError(f"No messages counted in {target.mention} in the last {days} days. Only channels everyone can see are counted.")
            hour, best = await asyncio.to_thread(busiest_hour, self.root, ctx.guild.id, target.id, days), max(values)
            tiles = [("Messages", f"{sum(values):,}", count.change(days), ""),
                     ("Share of the server", f"{sum(values) / overall:.0%}" if overall else "0%", None, f"of {plural(overall, 'message')}"),
                     ("Best day", f"{best:,}", None, labels(days)[values.index(best)]),
                     ("Busiest hour", f"{hour:02}:00" if hour is not None else "None yet", None, "UTC")]
            name = channel_name(target)

            def draw():
                card = Card(name, f"{writable(ctx.guild.name, 'This server')} · Last {days} days", face)
                card.tiles(tiles, SPAN[days])
                card.columns("Messages a day · UTC", values, labels(days))
                return card.png()
            return draw, f"{name}, last {days} days. " + ", ".join(f"{what}: {value}" for what, value, *_ in tiles)
        await self.show(ctx, make, days)

    @stats.command()
    @commands.guild_only()
    @commands.cooldown(3, 20, commands.BucketType.user)
    async def compare(self, ctx, *, who: str = ""):
        words, days = self.split(ctx, who)
        if not words:
            await self.compare_periods(ctx, days)
            return
        named = words.split()
        if len(named) > 2:
            raise UsageError("Mention two members or two channels, such as `@Ann @Ben`.")
        found = []
        for word in named:
            try:
                found.append(await MemberReference().convert(ctx, word))
            except commands.BadArgument:
                try:
                    found.append(await TextChannelReference().convert(ctx, word))
                except commands.BadArgument:
                    raise UsageError("Mention two members or two channels, such as `@Ann @Ben`.") from None
        people = [not isinstance(item, discord.TextChannel) for item in found]
        if len(found) == 1:
            found.append(ctx.author if people[0] else ctx.channel)
            people.append(people[0])
        if people[0] != people[1]:
            raise UsageError("Compare two members or two channels, not one of each.")
        if found[0].id == found[1].id:
            raise UsageError("Choose two different ones to compare.")
        if any(getattr(item, "bot", False) for item in found):
            raise BriefUsageError("Bots don't earn XP.")
        if not people[0] and not isinstance(found[1], discord.TextChannel):
            raise UsageError("Mention two text channels, such as `#general #music`.")
        self.need(ctx, xp=people[0], insights=not people[0])
        face = await self.face(ctx.guild.icon)

        async def make(days):
            if people[0]:
                counts = [(await asyncio.to_thread(read_member, self.root, ctx.guild.id, item.id))[0] for item in found]
                names, unit = [member_name(item) for item in found], "XP"
            else:
                for item in found:
                    self.visible(ctx, item)
                counts, _ = await asyncio.to_thread(read_channels, self.root, ctx.guild.id, [item.id for item in found])
                names, unit = [channel_name(item) for item in found], "messages"
            series = [count.values(days) for count in counts]
            sides = [(colour, name, f"{sum(values):,} {unit}", f"{plural(sum(map(bool, values)), 'active day')} · best day {max(values):,}")
                     for colour, name, values in zip((FIRST, SECOND), names, series)]
            return self.comparison(ctx, f"{names[0]} and {names[1]}", f"Last {days} days", sides, series,
                                   f"{'XP earned' if people[0] else 'Messages'} a day · UTC", labels(days), face)
        await self.show(ctx, make, days)

    def comparison(self, ctx, title, subtitle, sides, series, chart, days, face):
        def draw():
            card = Card(title, subtitle, face)
            card.sides(sides)
            card.lines(chart, [(side[0], values) for side, values in zip(sides, series)], days)
            return card.png()
        return draw, f"{title}. " + ", ".join(f"{name}: {value}" for _, name, value, _ in sides)

    async def compare_periods(self, ctx, days):
        levels, hourly = self.counting(ctx.guild)
        if not levels and not hourly:
            self.need(ctx, xp=True)
        face = await self.face(ctx.guild.icon)

        async def make(days):
            data = await asyncio.to_thread(read_server, self.root, ctx.guild.id)
            if hourly and (not levels or days * 2 < KEPT):
                count, unit, chart = data["messages"], "messages", "Messages a day · UTC"
            else:
                count, unit, chart = data["xp"], "XP", "XP earned a day · UTC"
            yesterday = today() - 1
            series = [count.values(days, last) for last in (yesterday, yesterday - days)]
            if not any(series[1]):
                raise BriefUsageError(f"There's nothing from the {SPAN[days]} before to compare with yet.")

            def note(last):
                if not hourly or days * 2 >= KEPT:
                    return f"{plural(sum(map(bool, count.values(days, last))), 'active day')}"
                return f"{data['joins'].total(days, last):,} joined · {voice(data['voice_minutes'].total(days, last))} in voice"
            sides = [(colour, name, f"{sum(values):,} {unit}", note(last)) for colour, name, values, last in
                     ((FIRST, f"Last {days} full days", series[0], yesterday), (BEFORE, f"The {days} days before", series[1], yesterday - days))]
            return self.comparison(ctx, writable(ctx.guild.name, "This server"), f"This {SPAN[days]} and the one before", sides, series, chart,
                                   labels(days, yesterday), face)
        await self.show(ctx, make, days)

    @stats.command()
    @commands.guild_only()
    @commands.cooldown(3, 20, commands.BucketType.user)
    async def leaderboard(self, ctx, *, what: str = ""):
        words, days = self.split(ctx, what)
        kind = {"": "members", "member": "members", "members": "members", "xp": "members", "channel": "channels", "channels": "channels",
                "messages": "channels"}.get(words.casefold())
        if kind is None:
            raise UsageError("Choose members or channels.")
        self.need(ctx, xp=kind == "members", insights=kind == "channels")
        face = await self.face(ctx.guild.icon)

        async def make(days):
            rows = []
            for number, amount in await asyncio.to_thread(read_board, self.root, ctx.guild.id, kind, days):
                if kind == "members":
                    found = ctx.guild.get_member(number)
                else:
                    found = ctx.guild.get_channel(number)
                    found = found if found and found.permissions_for(ctx.author).view_channel else None
                if found:
                    rows.append((member_name(found) if kind == "members" else channel_name(found), amount))
                if len(rows) == ROWS:
                    break
            if not rows:
                raise BriefUsageError(f"Nothing counted in the last {days} days yet.")
            title = "Most active members" if kind == "members" else "Busiest channels"

            def draw():
                unit = "XP earned" if kind == "members" else "Messages"
                card = Card(title, f"{writable(ctx.guild.name, 'This server')} · {unit}, last {days} days", face)
                card.rows(rows)
                return card.png()
            return draw, no_pings(f"{title}, last {days} days. " + ", ".join(f"{name}: {amount:,}" for name, amount in rows))
        await self.show(ctx, make, days)


MODULE = Module(
    name="stats", title="Stats", summary="Activity pictures for a server, member or channel", configurable=False,
    cogs=(lambda ctx: Stats(ctx.bot, ctx.runtime),), files=("community/server_stats.py", "community/stats_card.py"), optional=True,
)
