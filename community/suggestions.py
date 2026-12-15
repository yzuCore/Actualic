"""Suggestions board: members post ideas, everyone votes, staff mark what happens to them.

Off until a server picks a channel. Stores the author, the text and each member's vote, all of
which go when the suggestion is withdrawn or Actualic leaves the server. Profile deletion removes
the member's votes and their name from their suggestions.
"""

import asyncio
import time

import discord
from discord.ext import commands

from core import theme
from core.application_emojis import prefix
from core.command_input import TextChannelReference
from core.command_ui import UsageError, card, safe
from core.modules import Module
from core.permissions import has_permission
from database.storage import _connection

MAX_LENGTH = 1000
STATUSES = {
    "open": ("Open for votes", theme.INFORMATION),
    "considering": ("Being considered", theme.WARNING),
    "planned": ("Planned", theme.SUCCESS),
    "declined": ("Declined", theme.ERROR),
    "done": ("Done", theme.COMMUNITY),
}
FINAL = {"declined", "done"}  # voting closes once staff settle a suggestion
ALIASES = {"approve": "planned", "accept": "planned", "consider": "considering", "deny": "declined",
           "decline": "declined", "reject": "declined", "complete": "done", "reopen": "open"}


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS suggestion_guilds(
        guild INTEGER PRIMARY KEY, channel INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS suggestions(
        guild INTEGER NOT NULL, number INTEGER NOT NULL, author INTEGER NOT NULL, text TEXT NOT NULL,
        channel INTEGER NOT NULL, message INTEGER, status TEXT NOT NULL DEFAULT 'open', note TEXT,
        created INTEGER NOT NULL, PRIMARY KEY(guild, number))""")
    db.execute("CREATE INDEX IF NOT EXISTS suggestions_message ON suggestions(guild, message)")
    db.execute("""CREATE TABLE IF NOT EXISTS suggestion_votes(
        guild INTEGER NOT NULL, number INTEGER NOT NULL, member INTEGER NOT NULL, value INTEGER NOT NULL,
        PRIMARY KEY(guild, number, member))""")


def _run(root, work):
    with _connection(root) as db:
        prepare(db)
        return work(db)


def channel_for(root, guild):
    def work(db):
        row = db.execute("SELECT channel FROM suggestion_guilds WHERE guild=?", (guild,)).fetchone()
        return row[0] if row else None
    return _run(root, work)


def set_channel(root, guild, channel):
    def work(db):
        if channel is None:
            db.execute("DELETE FROM suggestion_guilds WHERE guild=?", (guild,))
        else:
            db.execute("INSERT INTO suggestion_guilds VALUES (?,?) ON CONFLICT(guild) DO UPDATE SET "
                       "channel=excluded.channel", (guild, channel))
    _run(root, work)


def create(root, guild, author, text, channel, now=None):
    def work(db):
        number = db.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM suggestions WHERE guild=?",
                            (guild,)).fetchone()[0]
        db.execute("INSERT INTO suggestions(guild, number, author, text, channel, created) VALUES (?,?,?,?,?,?)",
                   (guild, number, author, text, channel, int(now or time.time())))
        return number
    return _run(root, work)


def attach(root, guild, number, message):
    _run(root, lambda db: db.execute("UPDATE suggestions SET message=? WHERE guild=? AND number=?",
                                     (message, guild, number)))


def load(root, guild, number=None, message=None):
    """The suggestion with its vote totals, found by number or by its posted message."""
    def work(db):
        where, arg = ("number=?", number) if number is not None else ("message=?", message)
        row = db.execute(f"SELECT number, author, text, channel, message, status, note, created FROM suggestions "
                         f"WHERE guild=? AND {where}", (guild, arg)).fetchone()
        if row is None:
            return None
        up, down = db.execute("SELECT COALESCE(SUM(value=1), 0), COALESCE(SUM(value=-1), 0) FROM suggestion_votes "
                              "WHERE guild=? AND number=?", (guild, row[0])).fetchone()
        keys = ("number", "author", "text", "channel", "message", "status", "note", "created")
        return {**dict(zip(keys, row)), "up": up, "down": down}
    return _run(root, work)


def vote(root, guild, number, member, value):
    """Cast, change or (pressing the same button again) take back a vote. Returns the member's vote now."""
    def work(db):
        row = db.execute("SELECT value FROM suggestion_votes WHERE guild=? AND number=? AND member=?",
                         (guild, number, member)).fetchone()
        if row and row[0] == value:
            db.execute("DELETE FROM suggestion_votes WHERE guild=? AND number=? AND member=?", (guild, number, member))
            return 0
        db.execute("INSERT INTO suggestion_votes VALUES (?,?,?,?) ON CONFLICT(guild, number, member) "
                   "DO UPDATE SET value=excluded.value", (guild, number, member, value))
        return value
    return _run(root, work)


def set_status(root, guild, number, status, note):
    _run(root, lambda db: db.execute("UPDATE suggestions SET status=?, note=? WHERE guild=? AND number=?",
                                     (status, note, guild, number)))


def remove(root, guild, number):
    def work(db):
        db.execute("DELETE FROM suggestions WHERE guild=? AND number=?", (guild, number))
        db.execute("DELETE FROM suggestion_votes WHERE guild=? AND number=?", (guild, number))
    _run(root, work)


def forget_member(db, member):
    """Profile deletion: drop their votes; their suggestions stay, no longer linked to them."""
    prepare(db)
    db.execute("DELETE FROM suggestion_votes WHERE member=?", (member,))
    db.execute("UPDATE suggestions SET author=0 WHERE author=?", (member,))


def forget_guild(root, guild):
    def work(db):
        for table in ("suggestions", "suggestion_votes", "suggestion_guilds"):
            db.execute(f"DELETE FROM {table} WHERE guild=?", (guild,))
    _run(root, work)


def suggestion_card(record, author_name):
    label, colour = STATUSES[record["status"]]
    embed = card(prefix("starboard_star", f"Suggestion #{record['number']}", limit=256),
                 safe(record["text"], MAX_LENGTH), colour=colour)
    embed.add_field(name="From", value=author_name)
    embed.add_field(name="Status", value=label)
    total = record["up"] + record["down"]
    share = f" · {round(100 * record['up'] / total)}% for" if total else ""
    embed.add_field(name="Votes", value=f"▲ {record['up']} · ▼ {record['down']}{share}")
    if record["note"]:
        embed.add_field(name="Staff note", value=safe(record["note"], 500), inline=False)
    embed.timestamp = None
    embed.set_footer(text="Vote with the buttons · pressing again takes your vote back"
                     if record["status"] not in FINAL else "Voting has closed")
    return embed


class SuggestionView(discord.ui.View):
    """Persistent: the buttons find their suggestion from the message they're on."""

    def __init__(self, cog, record=None):
        super().__init__(timeout=None)
        self.cog = cog
        closed = record is not None and record["status"] in FINAL
        up = record["up"] if record else 0
        down = record["down"] if record else 0
        self.upvote.label, self.downvote.label = f"▲ {up}", f"▼ {down}"
        self.upvote.disabled = self.downvote.disabled = closed

    @discord.ui.button(label="▲", style=discord.ButtonStyle.success, custom_id="actualic:suggest:up")
    async def upvote(self, interaction, button):
        await self.cog.cast(interaction, 1)

    @discord.ui.button(label="▼", style=discord.ButtonStyle.danger, custom_id="actualic:suggest:down")
    async def downvote(self, interaction, button):
        await self.cog.cast(interaction, -1)


class Suggestions(commands.Cog):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.locks = {}

    async def cog_load(self):
        self.bot.add_view(SuggestionView(self))

    def lock(self, guild):
        return self.locks.setdefault(guild, asyncio.Lock())

    def author_name(self, guild, author):
        member = guild.get_member(author)
        return member.mention if member else "A former member"

    async def refresh(self, guild, record):
        """Redraw a posted suggestion. A deleted message or channel is left alone."""
        channel = guild.get_channel(record["channel"])
        if channel is None or not record["message"]:
            return
        try:
            message = channel.get_partial_message(record["message"])
            await message.edit(embed=suggestion_card(record, self.author_name(guild, record["author"])),
                               view=SuggestionView(self, record))
        except discord.HTTPException:
            pass

    async def cast(self, interaction, value):
        guild = interaction.guild
        if guild is None or interaction.message is None:
            return await interaction.response.send_message("That suggestion no longer exists.", ephemeral=True)
        # Acknowledge first: on a busy board, votes queue for the lock and Discord allows 3 seconds.
        await interaction.response.defer()
        async with self.lock(guild.id):
            record = await asyncio.to_thread(load, self.root, guild.id, message=interaction.message.id)
            if record is None:
                return await interaction.followup.send("This suggestion was withdrawn.", ephemeral=True)
            if record["status"] in FINAL:
                return await interaction.followup.send("Voting has closed on this one.", ephemeral=True)
            if record["author"] == interaction.user.id:
                return await interaction.followup.send("You can't vote on your own suggestion.", ephemeral=True)
            now = await asyncio.to_thread(vote, self.root, guild.id, record["number"], interaction.user.id, value)
            record = await asyncio.to_thread(load, self.root, guild.id, number=record["number"])
            try:
                await interaction.edit_original_response(
                    embed=suggestion_card(record, self.author_name(guild, record["author"])),
                    view=SuggestionView(self, record))
            except discord.HTTPException:
                pass  # the vote is saved; the card catches up on the next vote or status change
        text = {1: "You voted for this.", -1: "You voted against this.", 0: "Your vote was taken back."}[now]
        await interaction.followup.send(text, ephemeral=True)

    @commands.command(name="suggest", help="Post an idea to the server's suggestions channel: ?suggest your idea")
    @commands.guild_only()
    @commands.cooldown(1, 60, commands.BucketType.member)
    async def suggest(self, ctx, *, idea: str):
        idea = idea.strip()
        if not 10 <= len(idea) <= MAX_LENGTH:
            raise UsageError(f"Write between 10 and {MAX_LENGTH:,} characters.")
        channel = ctx.guild.get_channel(await asyncio.to_thread(channel_for, self.root, ctx.guild.id) or 0)
        if not isinstance(channel, discord.TextChannel):
            raise UsageError("Suggestions are off in this server. Someone with Manage Server can use "
                             f"`{ctx.clean_prefix}suggestions channel #channel`.")
        perms = channel.permissions_for(ctx.guild.me)
        if not (perms.send_messages and perms.embed_links):
            raise UsageError(f"Actualic needs Send Messages and Embed Links in {channel.mention}.")
        async with self.lock(ctx.guild.id):
            number = await asyncio.to_thread(create, self.root, ctx.guild.id, ctx.author.id, idea, channel.id)
            record = await asyncio.to_thread(load, self.root, ctx.guild.id, number=number)
            try:
                posted = await channel.send(embed=suggestion_card(record, ctx.author.mention),
                                            view=SuggestionView(self, record),
                                            allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                await asyncio.to_thread(remove, self.root, ctx.guild.id, number)
                raise UsageError(f"Actualic couldn't post in {channel.mention}. Ask staff to check its permissions.")
            await asyncio.to_thread(attach, self.root, ctx.guild.id, number, posted.id)
        embed = card(prefix("reply_success", f"Suggestion #{number} posted", limit=256),
                     f"It's in {channel.mention} for everyone to vote on.", colour=theme.SUCCESS)
        embed.add_field(name="Changed your mind?", value=f"`{ctx.clean_prefix}suggestion withdraw {number}`")
        await ctx.send(embed=embed)

    @commands.group(name="suggestions", invoke_without_command=True)
    @commands.guild_only()
    async def suggestions(self, ctx):
        """Where suggestions go in this server, and how to post one."""
        channel = ctx.guild.get_channel(await asyncio.to_thread(channel_for, self.root, ctx.guild.id) or 0)
        p = ctx.clean_prefix
        embed = card(prefix("starboard_star", "Suggestions", limit=256),
                     f"Suggestions go to {channel.mention}." if channel else "Suggestions are off in this server.",
                     colour=theme.COMMUNITY)
        embed.add_field(name="Post one", value=f"`{p}suggest your idea`", inline=False)
        embed.add_field(name="Staff", value=f"`{p}suggestion planned|considering|declined|done <number> [note]`\n"
                        f"`{p}suggestions channel #channel` · `{p}suggestions off`", inline=False)
        await ctx.send(embed=embed)

    @suggestions.command(name="channel")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def set_board(self, ctx, channel: TextChannelReference):
        """Choose the channel suggestions are posted in."""
        perms = channel.permissions_for(ctx.guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            raise UsageError(f"Actualic needs View Channel, Send Messages and Embed Links in {channel.mention}.")
        await asyncio.to_thread(set_channel, self.root, ctx.guild.id, channel.id)
        await ctx.send(embed=card(prefix("reply_success", "Suggestions are on", limit=256),
                                  f"Members can post with `{ctx.clean_prefix}suggest` and they'll appear in "
                                  f"{channel.mention}.", colour=theme.SUCCESS))

    @suggestions.command(name="off")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def board_off(self, ctx):
        """Stop taking new suggestions. Posted ones and their votes stay."""
        await asyncio.to_thread(set_channel, self.root, ctx.guild.id, None)
        await ctx.send(embed=card(prefix("starboard_star", "Suggestions are off", limit=256),
                                  "No new suggestions can be posted. Existing ones keep their votes.",
                                  colour=theme.NEUTRAL))

    @commands.command(name="suggestion",
                      help="Staff: ?suggestion planned|considering|declined|done|open <number> [note]. "
                           "Anyone: ?suggestion withdraw <number> for their own.")
    @commands.guild_only()
    async def suggestion(self, ctx, action: str, number: int, *, note: str = None):
        action = ALIASES.get(action.casefold(), action.casefold())
        staff = has_permission(ctx.author, "manage_guild")
        async with self.lock(ctx.guild.id):
            record = await asyncio.to_thread(load, self.root, ctx.guild.id, number=number)
            if record is None:
                raise UsageError(f"There's no suggestion #{number} here.")
            if action == "withdraw":
                if record["author"] != ctx.author.id and not staff:
                    raise UsageError("Only the author or staff with Manage Server can withdraw a suggestion.")
                await asyncio.to_thread(remove, self.root, ctx.guild.id, number)
                channel = ctx.guild.get_channel(record["channel"])
                if channel is not None and record["message"]:
                    try:
                        await channel.get_partial_message(record["message"]).delete()
                    except discord.HTTPException:
                        pass
                return await ctx.send(embed=card(prefix("reply_success", f"Suggestion #{number} withdrawn",
                                                        limit=256), "It and its votes were removed.",
                                                 colour=theme.NEUTRAL))
            if action not in STATUSES:
                raise UsageError("Choose planned, considering, declined, done, open or withdraw.")
            if not staff:
                raise commands.MissingPermissions(["manage_guild"])
            note = note.strip()[:500] if note else None
            await asyncio.to_thread(set_status, self.root, ctx.guild.id, number, action, note)
            record = await asyncio.to_thread(load, self.root, ctx.guild.id, number=number)
            await self.refresh(ctx.guild, record)
        label, colour = STATUSES[action]
        embed = card(prefix("starboard_star", f"Suggestion #{number}: {label}", limit=256),
                     safe(record["text"], 300), colour=colour)
        if note:
            embed.add_field(name="Note", value=safe(note, 500), inline=False)
        await ctx.send(embed=embed)


def previews():
    base = {"number": 12, "author": 1, "channel": 1, "message": 1, "created": 0, "note": None,
            "text": "Add a channel where members share playlists, with a weekly pick pinned by staff."}
    return [
        ("Open for votes", suggestion_card({**base, "status": "open", "up": 14, "down": 3}, "@Sam")),
        ("Planned, with a staff note", suggestion_card(
            {**base, "status": "planned", "up": 31, "down": 4, "note": "Coming with the next music update."}, "@Sam")),
        ("Declined by staff, author has left", suggestion_card(
            {**base, "status": "declined", "up": 2, "down": 19, "note": "We'd rather keep music in one channel."},
            "A former member")),
        ("Longest text and note allowed", suggestion_card(
            {**base, "status": "considering", "up": 0, "down": 0, "text": "w " * (MAX_LENGTH // 2), "note": "n" * 500},
            "@Sam")),
    ]


MODULE = Module(
    name="suggestions",
    title="Suggestions board",
    summary="Members post ideas, everyone votes, and staff mark what happens to them.",
    category="Community",
    cogs=(lambda ctx: Suggestions(ctx.bot, ctx.runtime),),
    files=("community/suggestions.py", "tests/test_suggestions.py"),
    forget_member=forget_member,
    forget_guild=forget_guild,
    previews=previews,
)
