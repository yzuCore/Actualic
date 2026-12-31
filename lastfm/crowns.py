import asyncio
import time

import discord
from discord.ext import commands

from core import theme
from core.application_emojis import icon, prefix
from core.command_ui import UsageError, card, safe, send_pages
from database.storage import _connection

DEFAULT_MINIMUM = 30
HISTORY_KEPT = 1000
KINDS = {"artist": "Artist", "album": "Album", "track": "Track"}


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS fm_crown_guilds(
        guild INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
        minimum INTEGER NOT NULL DEFAULT 30)""")
    db.execute("""CREATE TABLE IF NOT EXISTS fm_crowns(
        guild INTEGER NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL,
        holder TEXT NOT NULL, plays INTEGER NOT NULL, since INTEGER NOT NULL,
        PRIMARY KEY(guild, kind, key))""")
    db.execute("CREATE INDEX IF NOT EXISTS fm_crowns_holder ON fm_crowns(guild, holder)")
    db.execute("""CREATE TABLE IF NOT EXISTS fm_crown_history(
        id INTEGER PRIMARY KEY, guild INTEGER NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
        name TEXT NOT NULL, holder TEXT NOT NULL, previous TEXT, plays INTEGER NOT NULL,
        at INTEGER NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS fm_crown_history_guild ON fm_crown_history(guild, at)")


def _run(root, work):
    with _connection(root) as db:
        prepare(db)
        return work(db)


def crown_key(kind, artist_key, title_key=""):
    return artist_key if kind == "artist" else f"{artist_key}\x1f{title_key}"


def crown_name(kind, artist, title=""):
    return artist if kind == "artist" else f"{title} by {artist}"


def forget_member(db, member):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='fm_crowns'").fetchone():
        db.execute("DELETE FROM fm_crowns WHERE holder=?", (str(member),))
        db.execute("DELETE FROM fm_crown_history WHERE holder=?", (str(member),))
        db.execute("UPDATE fm_crown_history SET previous=NULL WHERE previous=?", (str(member),))


def forget_guild(root, guild, tables=("fm_crowns", "fm_crown_history", "fm_crown_guilds")):
    def work(db):
        for table in tables:
            db.execute(f"DELETE FROM {table} WHERE guild=?", (guild,))
    _run(root, work)


def settings(root, guild):
    def work(db):
        row = db.execute("SELECT enabled, minimum FROM fm_crown_guilds WHERE guild=?", (guild,)).fetchone()
        return (bool(row[0]), row[1]) if row else (False, DEFAULT_MINIMUM)
    return _run(root, work)


def configure(root, guild, *, enabled=None, minimum=None):
    def work(db):
        db.execute("INSERT OR IGNORE INTO fm_crown_guilds(guild) VALUES (?)", (guild,))
        if enabled is not None:
            db.execute("UPDATE fm_crown_guilds SET enabled=? WHERE guild=?", (int(enabled), guild))
        if minimum is not None:
            db.execute("UPDATE fm_crown_guilds SET minimum=? WHERE guild=?", (minimum, guild))
    _run(root, work)


def claim(root, guild, kind, key, name, rows, now=None):
    now = int(now or time.time())

    def work(db):
        row = db.execute("SELECT enabled, minimum FROM fm_crown_guilds WHERE guild=?", (guild,)).fetchone()
        return claim_one(db, guild, row[1], kind, key, name, rows, now) if row and row[0] else None

    return _run(root, work)


def claim_one(db, guild, minimum, kind, key, name, rows, now):
    def settle():
        current = db.execute("SELECT holder, plays, since FROM fm_crowns WHERE guild=? AND kind=? AND key=?",
                             (guild, kind, key)).fetchone()
        plays = {member: count for member, _, count, *_ in rows}
        top, top_plays = (rows[0][0], rows[0][2]) if rows else (None, 0)
        clear_lead = len(rows) < 2 or rows[1][2] < top_plays
        result = {"holder": None, "plays": 0, "since": None, "previous": None, "changed": False,
                  "minimum": minimum}
        if current and current[0] in plays:
            holder = current[0]
            if top != holder and top_plays > plays[holder] and top_plays >= minimum:
                return take(db, top, top_plays, holder, result)
            db.execute("UPDATE fm_crowns SET plays=?, name=? WHERE guild=? AND kind=? AND key=?",
                       (plays[holder], name, guild, kind, key))
            return {**result, "holder": holder, "plays": plays[holder], "since": current[2]}
        if top is not None and top_plays >= minimum and clear_lead:
            return take(db, top, top_plays, current[0] if current else None, result)
        return result

    def take(db, holder, count, previous, result):
        db.execute("""INSERT INTO fm_crowns VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(guild, kind, key) DO UPDATE SET name=excluded.name, holder=excluded.holder,
            plays=excluded.plays, since=excluded.since""", (guild, kind, key, name, holder, count, now))
        db.execute("INSERT INTO fm_crown_history(guild, kind, key, name, holder, previous, plays, at) "
                   "VALUES (?,?,?,?,?,?,?,?)", (guild, kind, key, name, holder, previous, count, now))
        db.execute("""DELETE FROM fm_crown_history WHERE guild=? AND id NOT IN (
            SELECT id FROM fm_crown_history WHERE guild=? ORDER BY at DESC, id DESC LIMIT ?)""",
                   (guild, guild, HISTORY_KEPT))
        return {**result, "holder": holder, "plays": count, "since": now, "previous": previous, "changed": True}

    return settle()


def claim_artists(root, guild, rankings, now=None):
    from lastfm.listening import display_names

    now = int(now or time.time())

    def work(db):
        row = db.execute("SELECT enabled, minimum FROM fm_crown_guilds WHERE guild=?", (guild,)).fetchone()
        if not row or not row[0]:
            return
        leading = {}
        for key, rows in rankings.items():
            leading.setdefault(rows[0][0], []).append(key)
        names = {}
        for member, keys in leading.items():
            names.update(display_names(db, member, "artist", keys))
        for key, rows in rankings.items():
            claim_one(db, guild, row[1], "artist", key, names[key], rows, now)

    _run(root, work)


SETTLE_SECONDS = 600
settled = {}


async def settle_server(index, guild):
    root = index.service.root
    enabled, minimum = await asyncio.to_thread(settings, root, guild.id)
    if not enabled or not guild.chunked:
        return enabled
    now = time.monotonic()
    if now - settled.get(guild.id, -SETTLE_SECONDS) >= SETTLE_SECONDS:
        settled[guild.id] = now
        async with index.service.write_lock:
            people = await index.listeners(guild, False)
            rankings = await asyncio.to_thread(index.artist_rankings, people, minimum)
            await asyncio.to_thread(claim_artists, root, guild.id, rankings)
    return enabled


def held_by(root, guild, member):
    def work(db):
        return db.execute("SELECT kind, name, plays, since FROM fm_crowns WHERE guild=? AND holder=? "
                          "ORDER BY plays DESC, name", (guild, str(member))).fetchall()
    return _run(root, work)


def leaders(root, guild):
    def work(db):
        return db.execute("SELECT holder, count(*), sum(plays) FROM fm_crowns WHERE guild=? "
                          "GROUP BY holder ORDER BY count(*) DESC, sum(plays) DESC", (guild,)).fetchall()
    return _run(root, work)


def history(root, guild, search=None, limit=15):
    def work(db):
        if search:
            return db.execute("SELECT kind, name, holder, previous, plays, at FROM fm_crown_history "
                              "WHERE guild=? AND name LIKE ? ESCAPE '\\' ORDER BY at DESC, id DESC LIMIT ?",
                              (guild, "%" + search.replace("\\", "\\\\").replace("%", "\\%")
                               .replace("_", "\\_") + "%", limit)).fetchall()
        return db.execute("SELECT kind, name, holder, previous, plays, at FROM fm_crown_history "
                          "WHERE guild=? ORDER BY at DESC, id DESC LIMIT ?", (guild, limit)).fetchall()
    return _run(root, work)


def crown_line(crown, name_of):
    if crown is None:
        return None
    mark = icon("lastfm_top")
    label = f"{mark} Crown" if mark else "Crown"
    if crown["holder"] is None:
        return f"{label} · nobody yet: #1 needs **{crown['minimum']:,}** plays and a clear lead"
    who = name_of(crown["holder"])
    if crown["changed"] and crown["previous"]:
        return f"{label} · **{who}** just took it from {name_of(crown['previous'])}"
    if crown["changed"]:
        return f"{label} · **{who}** claimed it"
    return f"{label} · held by **{who}** since <t:{crown['since']}:D>"


def title(text):
    return prefix("lastfm_top", text, limit=256)


class Crowns(commands.Cog):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root

    async def settle(self, guild):
        service = getattr(self.bot, "lastfm_service", None)
        if service is not None:
            await settle_server(service.index, guild)

    def member_name(self, guild, member_id):
        member = guild.get_member(int(member_id))
        return safe(member.display_name, 60) if member else "a former member"

    @commands.group(name="crowns", aliases=["crown"], invoke_without_command=True)
    @commands.guild_only()
    async def crowns(self, ctx, *, member: discord.Member = None):
        """See the crowns a member holds in this server."""
        member = member or ctx.author
        enabled, minimum = await asyncio.to_thread(settings, self.root, ctx.guild.id)
        p = ctx.clean_prefix
        if not enabled:
            return await ctx.send(embed=card(None, "👑 Crowns are off in this server. Someone with Manage Server can use "
                                             f"`{p}crowns on`.", colour=theme.MUSIC))
        await self.settle(ctx.guild)
        rows = await asyncio.to_thread(held_by, self.root, ctx.guild.id, member.id)
        who = safe(member.display_name, 80)
        if not rows:
            return await ctx.send(embed=card(
                title(f"{who}'s crowns"), f"No crowns yet. Be the top listener of an artist here, with at least **{minimum:,}** plays. "
                f"You need `{p}fmindex on` first.", colour=theme.MUSIC))
        lines = [f"`{i:>3}.` **{safe(name, 90)}** · {KINDS[kind]} · {plays:,} plays · since <t:{since}:d>"
                 for i, (kind, name, plays, since) in enumerate(rows, 1)]
        pages = []
        for start in range(0, len(lines), 15):
            embed = card(title(f"{who}'s crowns"), "\n".join(lines[start:start + 15]), colour=theme.MUSIC)
            embed.set_footer(text=f"{len(rows):,} crown{'s' * (len(rows) != 1)}")
            pages.append(embed)
        await send_pages(ctx, pages)

    @crowns.command(name="top", aliases=["leaderboard", "lb"])
    @commands.guild_only()
    async def top(self, ctx):
        """The members holding the most crowns in this server."""
        await self.settle(ctx.guild)
        rows = [row for row in await asyncio.to_thread(leaders, self.root, ctx.guild.id)
                if ctx.guild.get_member(int(row[0]))]
        if not rows:
            return await ctx.send(embed=card(title("Crown leaders"), "Nobody holds a crown here yet.",
                                             colour=theme.MUSIC))
        lines = [f"`{i:>2}.` **{self.member_name(ctx.guild, holder)}** · {count:,} crown{'s' * (count != 1)}"
                 f" · {plays:,} plays" for i, (holder, count, plays) in enumerate(rows[:50], 1)]
        pages = [card(title("Crown leaders"), "\n".join(lines[i:i + 15]), colour=theme.MUSIC)
                 for i in range(0, len(lines), 15)]
        rank = next((i for i, row in enumerate(rows, 1) if row[0] == str(ctx.author.id)), None)
        for page in pages:
            page.set_footer(text=f"You're #{rank}" if rank else "You don't hold a crown yet")
        await send_pages(ctx, pages)

    @crowns.command(name="history")
    @commands.guild_only()
    async def history_command(self, ctx, *, search: str = None):
        """Recent crown changes in this server, optionally for one artist, album or track."""
        rows = await asyncio.to_thread(history, self.root, ctx.guild.id, search)
        heading = title(f"Crown history · {safe(search, 60)}" if search else "Crown history")
        if not rows:
            return await ctx.send(embed=card(heading, "No crown changes yet.", colour=theme.MUSIC))
        lines = []
        for kind, name, holder, previous, plays, at in rows:
            change = (f"took it from {self.member_name(ctx.guild, previous)}" if previous else "claimed it")
            lines.append(f"<t:{at}:R> **{self.member_name(ctx.guild, holder)}** {change} · "
                         f"**{safe(name, 70)}** ({KINDS[kind].lower()}, {plays:,} plays)")
        await ctx.send(embed=card(heading, "\n".join(lines), colour=theme.MUSIC))

    @crowns.command(name="on")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def turn_on(self, ctx):
        """Turn crowns on in this server."""
        await asyncio.to_thread(configure, self.root, ctx.guild.id, enabled=True)
        settled.pop(ctx.guild.id, None)
        _, minimum = await asyncio.to_thread(settings, self.root, ctx.guild.id)
        await ctx.send(embed=card(None, "👑 Crowns are on. Whoever plays an artist most here holds their crown, "
                                  f"with at least **{minimum:,}** plays.", colour=theme.SUCCESS))

    @crowns.command(name="off")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def turn_off(self, ctx):
        """Turn crowns off. Existing crowns are kept for when they're turned back on."""
        await asyncio.to_thread(configure, self.root, ctx.guild.id, enabled=False)
        await ctx.send(embed=card(None, "👑 Crowns are off. Existing ones are kept.", colour=theme.NEUTRAL))

    @crowns.command(name="minimum", aliases=["threshold"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def minimum(self, ctx, plays: int):
        """Set how many plays a new crown needs (5 to 10,000)."""
        if not 5 <= plays <= 10_000:
            raise UsageError("Choose a minimum between 5 and 10,000 plays.")
        await asyncio.to_thread(configure, self.root, ctx.guild.id, minimum=plays)
        settled.pop(ctx.guild.id, None)
        await ctx.send(embed=card(None, f"👑 New crowns now need at least **{plays:,}** plays.", colour=theme.SUCCESS))

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        await asyncio.to_thread(forget_guild, self.root, guild.id, ("fm_crowns", "fm_crown_history"))

    async def forget_server(self, guild):
        await asyncio.to_thread(forget_guild, self.root, guild.id)
