import asyncio
from collections import namedtuple
from datetime import datetime
import logging
import re
import time

import discord
from discord.ext import commands, tasks

from core import theme
from core.command_input import duration_seconds
from core.command_ui import BriefUsageError, card, safe
from database.storage import _connection

log = logging.getLogger(__name__)
LONGEST = 365 * 86_400
MAX_REMINDERS = 25
MAX_EVENTS = 25
MAX_ANSWERS = 1000
TRIES = 5
MISSED = 86_400
UNIT = r"(?:seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|wks?|w)\b"
DELAY = re.compile(rf"((?:[0-9]+\s*{UNIT}\s*)+)(.*)", re.I | re.S)
MOMENT = re.compile(r"(<t:([0-9]{1,12})(?::\w)?>|[0-9]{4}-\S+)\s*(.*)", re.S)
Event = namedtuple("Event", "message guild channel host title starts places")


class PollView(discord.ui.View):
    def __init__(self, ctx, question, options, *, duration=600, record=None):
        super().__init__(timeout=None)
        self.ctx, self.question, self.options = ctx, question, options
        self.record = record
        self.votes = dict((record or {}).get("votes", {}))
        self.message = None
        self.closed = False
        self.guard = asyncio.Lock()
        self.deadline = (record or {}).get("deadline", int(time.time()) + duration)
        for index in range(len(options)):
            button = discord.ui.Button(
                label=str(index + 1), style=discord.ButtonStyle.primary,
                custom_id=f"actualic:poll:vote:{index}",
            )

            async def vote(interaction, choice=index):
                if interaction.user.bot:
                    await interaction.response.send_message("Bots cannot vote.", ephemeral=True)
                    return
                async with self.guard:
                    if self.closed or time.time() >= self.deadline:
                        await interaction.response.send_message("This poll has closed.", ephemeral=True)
                        return
                    voter = str(interaction.user.id) if self.record is not None else interaction.user.id
                    if voter not in self.votes and len(self.votes) >= 5000:
                        await interaction.response.send_message("This poll has reached 5,000 voters.", ephemeral=True)
                        return
                    if self.record is not None:
                        await interaction.response.defer()
                    votes = dict(self.votes)
                    votes[voter] = choice
                    await self.persist(votes=votes)
                    self.votes = votes
                    if self.record is not None:
                        await interaction.edit_original_response(embed=self.embed(), view=self)
                    else:
                        await interaction.response.edit_message(embed=self.embed(), view=self)

            button.callback = vote
            self.add_item(button)
        close = discord.ui.Button(
            label="Close poll", style=discord.ButtonStyle.secondary,
            custom_id="actualic:poll:close",
        )
        close.callback = self.close_poll
        self.add_item(close)

    async def persist(self, *, votes):
        if self.record is None:
            return
        updated = dict(self.record, votes=votes)
        await asyncio.to_thread(self.ctx.poll_state.put, self.record["message"], updated)
        self.record = updated

    def embed(self):
        voters = len(self.votes)
        end = "Voting closed" if self.closed else f"Closes <t:{self.deadline}:R>"
        lines = [f"-# {end} · {voters:,} voter{'s' if voters != 1 else ''}"]
        for i, option in enumerate(self.options):
            count = sum(v == i for v in self.votes.values())
            fraction = count / voters if voters else 0
            filled = round(fraction * 8)
            bar = "▰" * filled + "▱" * (8 - filled)
            lines.append(f"`{i+1}` **{safe(option, 150)}**\n`{bar}`  {count:,} · {fraction:.0%}")
        return card(safe(self.question, 256), "\n\n".join(lines),
                    colour=theme.NEUTRAL if self.closed else theme.COMMUNITY)

    def disable(self):
        self.closed = True
        for child in self.children:
            child.disabled = True

    async def close_poll(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("Only the poll creator can close it.", ephemeral=True)
            return
        async with self.guard:
            if self.record is not None:
                await interaction.response.defer()
                if self.message is None:
                    self.message = interaction.message
                await self.finish()
            else:
                self.disable()
                await interaction.response.edit_message(embed=self.embed(), view=self)
                self.stop()

    async def finish(self):
        self.disable()
        if self.message is not None:
            try:
                await self.message.edit(embed=self.embed(), view=self)
            except discord.NotFound:
                pass
        if self.record is not None:
            await asyncio.to_thread(self.ctx.poll_state.remove, self.record["message"])
            self.ctx.poll_views.pop(self.record["message"], None)
        self.stop()

    async def on_timeout(self):
        async with self.guard:
            try:
                await self.finish()
            except discord.HTTPException:
                if self.record is None:
                    self.stop()


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS reminders (
        id INTEGER PRIMARY KEY, owner INTEGER, guild INTEGER, channel INTEGER, text TEXT, due INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS events (
        message INTEGER PRIMARY KEY, guild INTEGER, channel INTEGER, host INTEGER, title TEXT, starts INTEGER, places INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS event_answers (
        event INTEGER, member INTEGER, answer TEXT, at REAL, PRIMARY KEY(event, member)) WITHOUT ROWID""")


def run(root, sql, values=()):
    with _connection(root) as db:
        prepare(db)
        return db.execute(sql, values).fetchall()


def remove_event(root, message):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM events WHERE message=?", (message,))
        db.execute("DELETE FROM event_answers WHERE event=?", (message,))


def forget_member(db, member):
    prepare(db)
    db.execute("DELETE FROM reminders WHERE owner=?", (member,))
    db.execute("DELETE FROM event_answers WHERE member=?", (member,))
    db.execute("UPDATE events SET host=0 WHERE host=?", (member,))


def forget_guild(root, guild):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM reminders WHERE guild=?", (guild,))
        db.execute("DELETE FROM event_answers WHERE event IN (SELECT message FROM events WHERE guild=?)", (guild,))
        db.execute("DELETE FROM events WHERE guild=?", (guild,))


def member_plans(db, member):
    prepare(db)
    return {
        "reminders": [{"guild_id": guild, "text": text, "due": due} for guild, text, due in db.execute(
            "SELECT guild, text, due FROM reminders WHERE owner=? ORDER BY due", (member,))],
        "event_answers": [{"guild_id": guild, "event": title, "answer": answer} for guild, title, answer in db.execute(
            """SELECT guild, title, answer FROM event_answers JOIN events ON message=event WHERE member=? ORDER BY starts""",
            (member,))],
    }


def only(members):
    return discord.AllowedMentions(everyone=False, roles=False, replied_user=False, users=[discord.Object(who) for who in members])


def when_and_text(written):
    written = re.sub(r"^(?:me\s+)?(?:(?:in|at|on)\s+)?", "", written.strip(), flags=re.I)
    due = None
    if found := DELAY.fullmatch(written):
        seconds = duration_seconds(found[1], maximum=LONGEST)
        due, text = (int(time.time()) + seconds if seconds else None), found[2]
    elif found := MOMENT.fullmatch(written):
        text = found[3]
        try:
            moment = datetime.fromisoformat(found[1]) if not found[2] else None
            due = int(found[2] or (moment.timestamp() if moment.tzinfo else 0))
        except (ValueError, OverflowError):
            pass
    if due is None or not 30 <= due - time.time() <= LONGEST:
        raise BriefUsageError("Start with a time from 1 minute to 1 year, such as `20m`, `2h` or `3d`. "
                              "A time copied from Discord, such as `<t:1798761600>`, works too.")
    return due, re.sub(r"^(?:to|that)\s+", "", text.strip(), flags=re.I)


def seats(event, answers):
    going = [member for member, answer, _ in sorted(answers, key=lambda row: row[2]) if answer == "going"]
    return (going[:event.places], going[event.places:]) if event.places else (going, [])


def names(members, most=15):
    more = f" and {len(members) - most} more" if len(members) > most else ""
    return ", ".join(f"<@{member}>" for member in members[:most]) + more


def event_card(event, answers, *, ended=None):
    going, waiting = seats(event, answers)
    others = {kind: [member for member, answer, _ in answers if answer == kind] for kind in ("maybe", "no")}
    lines = [ended or f"<t:{event.starts}:F> · <t:{event.starts}:R>"]
    lines.append(f"\n✅ **Going {len(going)}{f'/{event.places}' if event.places else ''}**  {names(going)}")
    if waiting:
        lines.append(f"⏳ **Waiting {len(waiting)}**  {names(waiting)}")
    if others["maybe"]:
        lines.append(f"🤔 **Maybe {len(others['maybe'])}**  {names(others['maybe'])}")
    if others["no"]:
        lines.append(f"❌ **Can't {len(others['no'])}**")
    if event.host:
        lines.append(f"\n-# Hosted by <@{event.host}>")
    return card(f"📅 {safe(event.title, 200)}", "\n".join(lines), colour=theme.NEUTRAL if ended else theme.COMMUNITY)


class EventView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Going", style=discord.ButtonStyle.success, custom_id="actualic:event:going")
    async def going(self, interaction, button):
        await self.cog.answer(interaction, "going")

    @discord.ui.button(label="Maybe", style=discord.ButtonStyle.secondary, custom_id="actualic:event:maybe")
    async def maybe(self, interaction, button):
        await self.cog.answer(interaction, "maybe")

    @discord.ui.button(label="Can't", style=discord.ButtonStyle.secondary, custom_id="actualic:event:no")
    async def cannot(self, interaction, button):
        await self.cog.answer(interaction, "no")


class Plans(commands.Cog):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.events, self.locks, self.tries, self.later = {}, {}, {}, {}

    async def cog_load(self):
        rows = await self.run("SELECT * FROM events")
        self.events = {row[0]: Event(*row) for row in rows}
        self.bot.add_view(EventView(self))
        self.sweep.start()

    async def cog_unload(self):
        self.sweep.cancel()

    async def run(self, sql, values=()):
        return await asyncio.to_thread(run, self.root, sql, values)

    def answers(self, event):
        return self.run("SELECT member, answer, at FROM event_answers WHERE event=?", (event,))

    @tasks.loop(seconds=5)
    async def sweep(self):
        if not self.bot.is_ready():
            return
        now = int(time.time())
        try:
            due = await self.run(
                "SELECT id, owner, channel, text, due FROM reminders WHERE due<=? ORDER BY due LIMIT 50", (now,))
        except OSError:
            log.warning("Reminders couldn't be read. They will be tried again.")
            due = []
        jobs = [(f"r{row[0]}", self.remind_now, row) for row in due]
        jobs += [(f"e{event.message}", self.begin, event) for event in list(self.events.values()) if event.starts <= now]
        for key, send, item in jobs:
            if self.later.get(key, 0) > now:
                continue
            try:
                await send(item, self.tries.get(key, 0) + 1 >= TRIES)
            except (discord.HTTPException, OSError):
                self.tries[key] = self.tries.get(key, 0) + 1
                self.later[key] = now + 30 * 2 ** self.tries[key]
            else:
                self.tries.pop(key, None)
                self.later.pop(key, None)

    async def remind_now(self, row, last_try):
        number, owner, channel_id, text, due = row
        embed = card("⏰ Reminder", safe(text, 1500), colour=theme.INFORMATION)
        if time.time() - due > 300:
            embed.description += f"\n-# This was due <t:{due}:R>, but Actualic was offline."
        try:
            if not await self.remind_in(channel_id, owner, embed):
                user = self.bot.get_user(owner) or await self.bot.fetch_user(owner)
                await user.send(embed=embed)
        except (discord.Forbidden, discord.NotFound):
            pass
        except discord.HTTPException:
            if not last_try:
                raise
        await self.run("DELETE FROM reminders WHERE id=?", (number,))

    async def remind_in(self, channel_id, owner, embed):
        channel = self.bot.get_channel(channel_id)
        guild = getattr(channel, "guild", None)
        if guild is None:
            return False
        try:
            member = guild.get_member(owner) or await guild.fetch_member(owner)
            if not channel.permissions_for(member).view_channel:
                return False
            await channel.send(f"<@{owner}>", embed=embed,
                               allowed_mentions=only([owner]))
        except (discord.Forbidden, discord.NotFound):
            return False
        return True

    async def begin(self, event, last_try):
        async with self.locks.setdefault(event.message, asyncio.Lock()):
            answers = await self.answers(event.message)
            going, _ = seats(event, answers)
            channel = self.bot.get_channel(event.channel)
            if channel is not None:
                message = channel.get_partial_message(event.message)
                try:
                    if going and time.time() - event.starts < MISSED:
                        for start in range(0, len(going), 80):
                            people = going[start:start + 80]
                            await channel.send(
                                " ".join(f"<@{member}>" for member in people),
                                embed=card(None, f"📅 [{safe(event.title, 200)}]({message.jump_url}) is starting now.",
                                           colour=theme.COMMUNITY),
                                allowed_mentions=only(people))
                    await message.edit(embed=event_card(event, answers, ended=f"Started <t:{event.starts}:f>"), view=None)
                except (discord.Forbidden, discord.NotFound):
                    pass
                except discord.HTTPException:
                    if not last_try:
                        raise
            await self.forget_event(event.message)

    async def forget_event(self, message):
        await asyncio.to_thread(remove_event, self.root, message)
        self.events.pop(message, None)
        self.locks.pop(message, None)

    async def answer(self, interaction, kind):
        key, member = interaction.message.id, interaction.user.id
        event = self.events.get(key)
        if event is None or event.starts <= time.time():
            await interaction.response.send_message("This event has already started or been cancelled.", ephemeral=True)
            return
        async with self.locks.setdefault(key, asyncio.Lock()):
            before = await self.answers(key)
            mine = next((answer for who, answer, _ in before if who == member), None)
            if mine is None and len(before) >= MAX_ANSWERS:
                await interaction.response.send_message("This event is full.", ephemeral=True)
                return
            if mine == kind:
                await self.run("DELETE FROM event_answers WHERE event=? AND member=?", (key, member))
            else:
                await self.run("INSERT OR REPLACE INTO event_answers VALUES (?,?,?,?)", (key, member, kind, time.time()))
            after = await self.answers(key)
            await interaction.response.edit_message(embed=event_card(event, after))
        _, waited = seats(event, before)
        promoted = [who for who in seats(event, after)[0] if who in waited and who != member]
        if promoted:
            await self.tell_promoted(interaction.channel, event, promoted[0])

    async def tell_promoted(self, channel, event, member):
        news = card(None, f"📅 A place opened up, so you're going to **{safe(event.title, 200)}**.", colour=theme.COMMUNITY)
        try:
            await channel.send(f"<@{member}>", embed=news,
                               allowed_mentions=only([member]))
        except discord.HTTPException:
            log.info("Someone who got a place at an event couldn't be told.")

    @commands.group(name="remind", aliases=["remindme", "reminder", "reminders"], invoke_without_command=True)
    @commands.cooldown(5, 30, commands.BucketType.user)
    async def remind(self, ctx, when: str = "", *, text: str = ""):
        """Get a reminder later. Example: .remind 2h take the pizza out. List them with .remind list."""
        if not when:
            await self.list_reminders(ctx)
            return
        due, text = when_and_text(f"{when} {text}")
        if not text:
            raise BriefUsageError(f"Add what to remind you about, such as `{ctx.clean_prefix}remind 2h take the pizza out`.")
        if len(text) > 1000:
            raise BriefUsageError("Keep a reminder to 1,000 characters.")
        if len(await self.mine(ctx)) >= MAX_REMINDERS:
            raise BriefUsageError(f"You already have {MAX_REMINDERS} reminders. Remove one first.")
        await self.run("INSERT INTO reminders (owner, guild, channel, text, due) VALUES (?,?,?,?,?)",
                       (ctx.author.id, ctx.guild.id if ctx.guild else 0, ctx.channel.id, text, due))
        await ctx.send(embed=card(None, f"⏰ I'll remind you <t:{due}:R>.\n-# <t:{due}:F>", colour=theme.INFORMATION))

    def mine(self, ctx):
        return self.run("SELECT id, text, due FROM reminders WHERE owner=? AND guild=? ORDER BY due, id",
                        (ctx.author.id, ctx.guild.id if ctx.guild else 0))

    @remind.command(name="list")
    async def list_reminders(self, ctx):
        """Show the reminders you set here."""
        rows = await self.mine(ctx)
        lines = [f"**{number}.** {safe(' '.join(text.split()), 100)}\n-# <t:{due}:R>" for number, (_, text, due) in enumerate(rows, 1)]
        await ctx.send(embed=card("⏰ Your reminders", "\n".join(lines) or
                                  f"None yet. Try `{ctx.clean_prefix}remind 2h take the pizza out`.", colour=theme.INFORMATION))

    @remind.command(name="remove", aliases=["cancel", "delete"])
    async def remove_reminder(self, ctx, number: int):
        """Remove a reminder by its number in the list."""
        rows = await self.mine(ctx)
        if not 1 <= number <= len(rows):
            raise BriefUsageError(f"Use a number from `{ctx.clean_prefix}remind list`.")
        await self.run("DELETE FROM reminders WHERE id=? AND owner=?", (rows[number - 1][0], ctx.author.id))
        await ctx.send(embed=card(None, "Reminder removed.", colour=theme.SUCCESS))

    @commands.group(name="event", aliases=["events"], invoke_without_command=True)
    @commands.guild_only()
    async def event(self, ctx):
        """Plan something with your server. People press Going, Maybe or Can't."""
        await self.list_events(ctx)

    @event.command(name="create", aliases=["new", "start"])
    @commands.guild_only()
    @commands.has_permissions(manage_events=True)
    @commands.bot_has_permissions(send_messages=True, embed_links=True)
    @commands.cooldown(3, 60, commands.BucketType.guild)
    async def create_event(self, ctx, when: str, *, name: str):
        """Post an event. A number after | limits the places. Example: .event create 2d Movie night | 10"""
        starts, title = when_and_text(f"{when} {name}")
        title, _, places = (part.strip() for part in title.rpartition("|")) if "|" in title else (title, "", "")
        if places and not (places.isascii() and places.isdecimal() and 1 <= int(places) <= 500):
            raise BriefUsageError("Put the number of places after the |, from 1 to 500.")
        if not title or len(title) > 150:
            raise BriefUsageError("Give the event a name of up to 150 characters.")
        if sum(item.guild == ctx.guild.id for item in self.events.values()) >= MAX_EVENTS:
            raise BriefUsageError(f"This server already has {MAX_EVENTS} events.")
        event = Event(0, ctx.guild.id, ctx.channel.id, ctx.author.id, title, starts, int(places or 0))
        message = await ctx.send(embed=event_card(event, []))
        event = event._replace(message=message.id, channel=message.channel.id)
        try:
            await self.run("INSERT INTO events VALUES (?,?,?,?,?,?,?)", tuple(event))
            self.events[message.id] = event
            await message.edit(view=EventView(self))
        except (OSError, discord.HTTPException):
            await self.forget_event(message.id)
            raise BriefUsageError("The event couldn't be saved. Try again in a minute.") from None

    @event.command(name="list")
    @commands.guild_only()
    async def list_events(self, ctx):
        """Show what's coming up."""
        def visible(event):
            channel = ctx.guild.get_channel_or_thread(event.channel)
            return channel is not None and channel.permissions_for(ctx.author).view_channel

        coming = sorted((event for event in self.events.values() if event.guild == ctx.guild.id and visible(event)),
                        key=lambda event: event.starts)
        lines = [f"[{safe(event.title, 100)}](https://discord.com/channels/{event.guild}/{event.channel}/{event.message})\n"
                 f"-# <t:{event.starts}:F> · <t:{event.starts}:R>" for event in coming[:10]]
        await ctx.send(embed=card("📅 Coming up", "\n".join(lines) or
                                  f"Nothing planned. Staff can use `{ctx.clean_prefix}event create 2d Movie night`.",
                                  colour=theme.COMMUNITY))

    @event.command(name="cancel", aliases=["delete", "remove"])
    @commands.guild_only()
    @commands.has_permissions(manage_events=True)
    async def cancel_event(self, ctx, event: str):
        """Cancel an event, using its message link or ID."""
        numbers = re.findall(r"[0-9]{15,20}", event)
        found = self.events.get(int(numbers[-1])) if numbers else None
        if found is None or found.guild != ctx.guild.id:
            raise BriefUsageError("Use the event's message link or ID.")
        async with self.locks.setdefault(found.message, asyncio.Lock()):
            answers = await self.answers(found.message)
            await self.forget_event(found.message)
        channel = ctx.guild.get_channel_or_thread(found.channel)
        try:
            await channel.get_partial_message(found.message).edit(embed=event_card(found, answers, ended="Cancelled"), view=None)
        except (discord.HTTPException, AttributeError):
            pass
        await ctx.send(embed=card(None, f"**{safe(found.title, 200)}** is cancelled.", colour=theme.SUCCESS))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        if payload.message_id in self.events:
            await self.forget_event(payload.message_id)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.events = {key: event for key, event in self.events.items() if event.guild != guild.id}
