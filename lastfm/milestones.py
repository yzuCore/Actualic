"""Opt-in listening milestones, announced in a channel the server chooses."""

import asyncio
import json
import logging
from time import time

import aiohttp
import discord
from discord.ext import commands, tasks

from core.application_emojis import icon
from core.command_ui import UsageError, card, field, safe
from database.storage import _connection
from lastfm.lastfm_client import LastFmError
from lastfm.music_profiles import number

log = logging.getLogger(__name__)

ARTIST_MARKS = (1000, 2500, 5000, 10000, 25000, 50000, 100000)
TOTAL_MARKS = (10000, 25000, 50000, 100000, 250000, 500000, 1000000)
TOTAL = ""  # Artist key for lifetime scrobbles.
TOP_ARTISTS = 100
PER_SWEEP = 150
CONCURRENCY = 2
DELIVERY_ATTEMPTS = 4
DELIVERY_BATCH = 100
SHOWN = 3  # Milestones in one announcement.


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS fm_milestone_guilds (
        guild INTEGER PRIMARY KEY, channel INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS fm_milestone_members (
        member TEXT NOT NULL, guild INTEGER NOT NULL, since INTEGER NOT NULL,
        PRIMARY KEY(member, guild)) WITHOUT ROWID""")
    # Only the highest mark reached per artist; no play counts or history are kept.
    db.execute("""CREATE TABLE IF NOT EXISTS fm_milestone_marks (
        member TEXT NOT NULL, artist TEXT NOT NULL, mark INTEGER NOT NULL,
        PRIMARY KEY(member, artist)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS fm_milestone_seen (
        member TEXT PRIMARY KEY, checked INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS fm_milestone_backoff (
        member TEXT PRIMARY KEY, failures INTEGER NOT NULL, retry_at INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS fm_milestone_outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT, guild INTEGER NOT NULL, member TEXT NOT NULL,
        channel INTEGER NOT NULL, marks TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
        retry_at INTEGER NOT NULL, UNIQUE(guild,member))""")
    db.execute("CREATE INDEX IF NOT EXISTS fm_milestone_outbox_due ON fm_milestone_outbox(retry_at)")


def _run(root, work):
    with _connection(root) as db:
        prepare(db)
        return work(db)


def set_channel(root, guild, channel):
    def work(db):
        db.execute("DELETE FROM fm_milestone_outbox WHERE guild=? AND channel IS NOT ?", (guild, channel))
        if channel is None:
            db.execute("DELETE FROM fm_milestone_guilds WHERE guild=?", (guild,))
        else:
            db.execute("""INSERT INTO fm_milestone_guilds VALUES (?,?)
                ON CONFLICT(guild) DO UPDATE SET channel=excluded.channel""", (guild, channel))
    _run(root, work)


def set_member(root, member, guild, on):
    def work(db):
        if on:
            db.execute("INSERT OR IGNORE INTO fm_milestone_members VALUES (?,?,?)", (str(member), guild, int(time())))
        else:
            db.execute("DELETE FROM fm_milestone_members WHERE member=? AND guild=?", (str(member), guild))
            db.execute("DELETE FROM fm_milestone_outbox WHERE member=? AND guild=?", (str(member), guild))
            if not db.execute("SELECT 1 FROM fm_milestone_members WHERE member=?", (str(member),)).fetchone():
                db.execute("DELETE FROM fm_milestone_marks WHERE member=?", (str(member),))
                db.execute("DELETE FROM fm_milestone_seen WHERE member=?", (str(member),))
                db.execute("DELETE FROM fm_milestone_backoff WHERE member=?", (str(member),))
    _run(root, work)


def status(root, member, guild):
    def work(db):
        channel = db.execute("SELECT channel FROM fm_milestone_guilds WHERE guild=?", (guild,)).fetchone()
        joined = db.execute("SELECT 1 FROM fm_milestone_members WHERE member=? AND guild=?",
                            (str(member), guild)).fetchone()
        return (channel[0] if channel else None), bool(joined)
    return _run(root, work)


def due(root, limit=PER_SWEEP):
    """Members opted in somewhere with a channel set, least recently checked first."""
    def work(db):
        return [row[0] for row in db.execute("""
            SELECT m.member FROM fm_milestone_members m
            JOIN fm_milestone_guilds g ON g.guild=m.guild
            LEFT JOIN fm_milestone_seen s ON s.member=m.member
            LEFT JOIN fm_milestone_backoff b ON b.member=m.member
            WHERE coalesce(b.retry_at,0)<=?
            GROUP BY m.member ORDER BY COALESCE(MAX(s.checked), 0), m.member LIMIT ?""", (int(time()), limit))]
    return _run(root, work)


def back_off(root, member):
    def work(db):
        if not db.execute("SELECT 1 FROM fm_milestone_members WHERE member=?", (member,)).fetchone():
            return
        row = db.execute("SELECT failures FROM fm_milestone_backoff WHERE member=?", (member,)).fetchone()
        failures = min(6, row[0] + 1) if row else 1
        db.execute("""INSERT INTO fm_milestone_backoff VALUES (?,?,?) ON CONFLICT(member)
            DO UPDATE SET failures=excluded.failures,retry_at=excluded.retry_at""",
                   (member, failures, int(time()) + 1800 * 2 ** failures))
    _run(root, work)


def pending(root, member=None):
    def work(db):
        return db.execute("""SELECT o.id,o.guild,o.member,o.channel,o.marks,o.attempts
            FROM fm_milestone_outbox o
            JOIN fm_milestone_members m ON m.member=o.member AND m.guild=o.guild
            JOIN fm_milestone_guilds g ON g.guild=o.guild AND g.channel=o.channel
            WHERE o.retry_at<=? AND (? IS NULL OR o.member=?)
            ORDER BY o.retry_at,o.id LIMIT ?""", (int(time()), member, member, DELIVERY_BATCH)).fetchall()
    return _run(root, work)


def settle(root, job, attempts, *, delivered):
    if delivered or attempts + 1 >= DELIVERY_ATTEMPTS:
        _run(root, lambda db: db.execute("DELETE FROM fm_milestone_outbox WHERE id=?", (job,)))
        if not delivered:
            log.warning("Milestone alert %s reached its retry limit.", job)
    else:
        _run(root, lambda db: db.execute("""UPDATE fm_milestone_outbox SET attempts=?,retry_at=?
            WHERE id=?""", (attempts + 1, int(time()) + 1800 * 2 ** attempts, job)))


def reached(value, marks):
    return max((mark for mark in marks if value >= mark), default=0)


def record(root, member, current):
    """Store the marks just reached. Returns the new ones, or [] on a member's first check."""
    member = str(member)

    def work(db):
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM fm_milestone_members WHERE member=?", (member,)).fetchone():
            return []  # Opted out while the request was running.
        first = not db.execute("SELECT 1 FROM fm_milestone_seen WHERE member=?", (str(member),)).fetchone()
        stored = dict(db.execute("SELECT artist, mark FROM fm_milestone_marks WHERE member=?", (str(member),)))
        new = []
        for key, (name, mark) in current.items():
            if mark and mark > stored.get(key, 0):
                db.execute("""INSERT INTO fm_milestone_marks VALUES (?,?,?)
                    ON CONFLICT(member, artist) DO UPDATE SET mark=excluded.mark""", (str(member), key, mark))
                new.append((name, mark))
        db.execute("""INSERT INTO fm_milestone_seen VALUES (?,?)
            ON CONFLICT(member) DO UPDATE SET checked=excluded.checked""", (str(member), int(time())))
        db.execute("DELETE FROM fm_milestone_backoff WHERE member=?", (member,))
        if first or not new:
            return []
        for guild, channel in db.execute("""SELECT g.guild,g.channel FROM fm_milestone_members m
                JOIN fm_milestone_guilds g ON g.guild=m.guild WHERE m.member=?""", (member,)).fetchall():
            old = db.execute("SELECT marks FROM fm_milestone_outbox WHERE guild=? AND member=?",
                             (guild, member)).fetchone()
            merged = dict(json.loads(old[0])) if old else {}
            for name, mark in new:
                merged[name] = max(mark, merged.get(name, 0))
            summary = sorted(merged.items(), key=lambda item: -item[1])[:SHOWN]
            db.execute("""INSERT INTO fm_milestone_outbox(guild,member,channel,marks,retry_at)
                VALUES (?,?,?,?,?) ON CONFLICT(guild,member) DO UPDATE SET marks=excluded.marks""",
                       (guild, member, channel, json.dumps(summary), int(time())))
        return new
    return _run(root, work)


def marks_from(top, profile):
    current = {}
    rows = (top or {}).get("topartists", {}).get("artist", [])
    for row in rows if isinstance(rows, list) else []:
        name, plays = row.get("name"), number(row.get("playcount"))
        if name and plays:
            current[name.casefold()[:200]] = (name, reached(plays, ARTIST_MARKS))
    total = number((profile or {}).get("user", {}).get("playcount"))
    if total:
        current[TOTAL] = (None, reached(total, TOTAL_MARKS))
    return current


def describe(name, mark):
    return f"**{mark:,}** scrobbles" if name is None else f"**{mark:,}** plays of **{safe(name, 100)}**"


def guild_data(root, guild):
    def work(db):
        db.execute("DELETE FROM fm_milestone_guilds WHERE guild=?", (guild,))
        db.execute("DELETE FROM fm_milestone_members WHERE guild=?", (guild,))
        # Marks belong to members, not servers: drop them once no server they joined remains.
        db.execute("DELETE FROM fm_milestone_outbox WHERE guild=?", (guild,))
        for table in ("fm_milestone_marks", "fm_milestone_seen", "fm_milestone_backoff"):
            db.execute(f"DELETE FROM {table} WHERE member NOT IN (SELECT member FROM fm_milestone_members)")
    _run(root, work)


class ListeningMilestones(commands.Cog):
    def __init__(self, bot, service, root):
        self.bot, self.service, self.root = bot, service, root
        self.gate = asyncio.Semaphore(CONCURRENCY)

    async def cog_load(self):
        self.sweep.start()

    async def cog_unload(self):
        self.sweep.cancel()

    @commands.group(name="milestonealerts", aliases=["fmmilestones"], invoke_without_command=True)
    @commands.guild_only()
    async def milestonealerts(self, ctx):
        """Opt in to announcements when you pass listening milestones in this server."""
        channel_id, joined = await asyncio.to_thread(status, self.root, ctx.author.id, ctx.guild.id)
        channel = ctx.guild.get_channel(channel_id or 0)
        p = ctx.clean_prefix
        embed = card("Listening milestones",
                     "Actualic can announce when you pass milestones such as 1,000 plays of an artist "
                     "or 10,000 scrobbles. It's off until you opt in, and only the milestones reached are kept.")
        field(embed, "You", f"Opted in. Use `{p}milestonealerts off` to stop." if joined
              else f"Not opted in. Use `{p}milestonealerts on`.", inline=False)
        field(embed, "This server", f"Announced in {channel.mention}." if channel
              else f"No channel yet. Someone with Manage Server can use `{p}milestonealerts channel #channel`.",
              inline=False)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @milestonealerts.command(name="on")
    @commands.guild_only()
    async def turn_on(self, ctx):
        """Announce your milestones in this server."""
        self.service.account(ctx.author.id)
        await asyncio.to_thread(set_member, self.root, ctx.author.id, ctx.guild.id, True)
        channel_id, _ = await asyncio.to_thread(status, self.root, ctx.author.id, ctx.guild.id)
        await ctx.send("You're opted in. Milestones you've already passed won't be announced, only new ones."
                       + ("" if channel_id else " This server hasn't chosen a channel yet, so nothing is posted until it does."))

    @milestonealerts.command(name="off")
    @commands.guild_only()
    async def turn_off(self, ctx):
        """Stop announcing your milestones in this server."""
        await asyncio.to_thread(set_member, self.root, ctx.author.id, ctx.guild.id, False)
        await ctx.send("Your milestones won't be announced here any more.")

    @milestonealerts.command(name="channel")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def channel(self, ctx, channel: discord.TextChannel = None):
        """Choose where milestones are announced, or leave it out to turn announcements off."""
        if channel is None:
            await asyncio.to_thread(set_channel, self.root, ctx.guild.id, None)
            await ctx.send("Milestone announcements are off in this server. Members' opt-ins are kept.")
            return
        perms = channel.permissions_for(ctx.guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            raise UsageError(f"Actualic needs View Channel, Send Messages and Embed Links in {channel.mention}.")
        await asyncio.to_thread(set_channel, self.root, ctx.guild.id, channel.id)
        await ctx.send(f"Milestones from members who opt in will be announced in {channel.mention}. "
                       f"Members opt in with `{ctx.clean_prefix}milestonealerts on`.")

    @tasks.loop(minutes=30)
    async def sweep(self):
        await self.deliver_pending()
        members = await asyncio.to_thread(due, self.root)
        await asyncio.gather(*(self.check(member) for member in members))

    @sweep.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

    async def check(self, member):
        async with self.gate:
            try:
                username = self.service.account(int(member))
                epoch = self.service.generation(int(member))
                top, profile = await asyncio.gather(
                    self.service.request("user.getTopArtists", user=username, period="overall", limit=TOP_ARTISTS),
                    self.service.request("user.getInfo", user=username))
                # A relink or unlink while waiting means this data belongs to another account.
                self.service.require_generation(int(member), epoch)
            except (LastFmError, aiohttp.ClientError, TimeoutError):
                await asyncio.to_thread(back_off, self.root, member)
                return
            new = await asyncio.to_thread(record, self.root, member, marks_from(top, profile))
            if new:
                await self.deliver_pending(member)

    async def deliver_pending(self, member=None):
        for job, guild_id, member_id, channel_id, marks, attempts in await asyncio.to_thread(pending, self.root, member):
            guild = self.bot.get_guild(guild_id)
            member = guild.get_member(int(member_id)) if guild else None
            channel = guild.get_channel(channel_id) if guild else None
            delivered = False
            # Consent and destination can change while an earlier alert is being delivered.
            configured, joined = await asyncio.to_thread(status, self.root, member_id, guild_id)
            if configured == channel_id and joined and member and isinstance(channel, discord.TextChannel):
                perms = channel.permissions_for(guild.me)
                if perms.send_messages and perms.embed_links:
                    mark = icon("lastfm_scrobble")
                    new = json.loads(marks)
                    embed = card(f"{mark} Listening milestone" if mark else "Listening milestone",
                                 f"{member.mention} just passed " + ", ".join(describe(*item) for item in new) + ".")
                    try:
                        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                        delivered = True
                    except discord.HTTPException:
                        log.warning("Milestone announcement failed. It will be retried within the delivery limit.")
            await asyncio.to_thread(settle, self.root, job, attempts, delivered=delivered)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        await asyncio.to_thread(guild_data, self.root, guild.id)
