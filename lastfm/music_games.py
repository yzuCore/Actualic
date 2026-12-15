"""Music games: battle over taste, get your listening roasted, and guess whose song it is."""

import asyncio
import random
from time import time

import discord

from core import theme
from core.command_input import MemberReference
from core.command_ui import card, field, safe
from database.storage import _connection
from lastfm.discovery import artist_names
from lastfm.lastfm_client import LastFmError
from lastfm.listening import display_names, prepare

VOTE_SECONDS = 60
GUESS_SECONDS = 30
SONG_DAYS = 30
MIN_PLAYS = 5


def plays(item):
    try:
        return int(item.get("playcount", 0))
    except (TypeError, ValueError):
        return 0


def rows(body, kind, item):
    found = (body or {}).get(kind, {}).get(item, [])
    return [row for row in (found if isinstance(found, list) else [found]) if isinstance(row, dict) and row.get("name")]


def roast_lines(tracks, artists, recent_hours):
    """Every joke that fits this week's listening. `recent_hours` are the UTC hours of recent scrobbles."""
    lines = []
    total = sum(plays(row) for row in artists)
    if tracks:
        song, count = safe(tracks[0]["name"], 80), plays(tracks[0])
        if count >= 100:
            lines.append(f"**{count:,}** plays of **{song}** this week. Are you okay?")
        elif count >= 25:
            lines.append(f"**{song}**, {count} times in a week. The song is tired. Let it sleep.")
        elif count >= 8:
            lines.append(f"**{song}** {count} times this week. We get it.")
        else:
            lines.append(f"Your top song is **{song}** with {count} play{'s' * (count != 1)}. Commitment issues.")
    if artists:
        name, count = safe(artists[0]["name"], 80), plays(artists[0])
        if total and count / total >= 0.5 and count >= 10:
            lines.append(f"**{count / total:.0%}** of your week was **{name}**. That isn't a music taste, it's a hostage situation.")
        elif len(artists) >= 40:
            lines.append(f"**{len(artists)}** artists in a week. Pick one and stick with it.")
        elif len(artists) <= 3:
            lines.append(f"{len(artists)} artist{'s' * (len(artists) != 1)} all week. There are others, you know.")
        else:
            lines.append(f"**{name}** is your top artist. They don't know you exist.")
    if total >= 700:
        lines.append(f"**{total:,}** scrobbles in seven days. When do you hear other people talk?")
    elif total and total < 20:
        lines.append(f"**{total}** scrobbles all week. Did your headphones break?")
    late = sum(1 for hour in recent_hours if 1 <= hour < 5)
    if late >= 10:
        lines.append(f"{late} of your last {len(recent_hours)} songs were between 1am and 5am UTC. Go to bed.")
    return lines


def prepare_players(db):
    prepare(db)
    db.execute("CREATE TABLE IF NOT EXISTS fm_whosong(member TEXT PRIMARY KEY) WITHOUT ROWID")


def set_player(root, member, joined):
    """Join or leave whosong. Returns whether anything changed."""
    with _connection(root) as db:
        prepare_players(db)
        return db.execute("INSERT OR IGNORE INTO fm_whosong VALUES(?)" if joined else "DELETE FROM fm_whosong WHERE member=?",
                          (str(member),)).rowcount > 0


def song_choices(root, members, since):
    """[(member, artist key, track key, plays)]: the most-played recent song of each member who joined whosong."""
    if not members:
        return []
    marks = ",".join("?" * len(members))
    with _connection(root) as db:
        prepare_players(db)
        found = db.execute(
            f"""SELECT l.member,l.artist,l.track,sum(l.copies) total FROM fm_listens l
            JOIN fm_whosong w ON w.member=l.member JOIN fm_participants p ON p.member=l.member
            JOIN fm_reconciled v ON v.member=p.member AND v.generation=p.generation
            WHERE l.member IN ({marks}) AND l.stamp>=? AND l.track!=''
            GROUP BY l.member,l.artist,l.track HAVING total>=? ORDER BY total DESC,l.artist,l.track""",
            (*map(str, members), since, MIN_PLAYS)).fetchall()
    best = {}
    for row in found:
        best.setdefault(row[0], row)
    return list(best.values())


def song_names(root, member, artist, track):
    with _connection(root) as db:
        prepare(db)
        return (display_names(db, member, "artist", [artist])[artist], display_names(db, member, "track", [track])[track])


class Battle(discord.ui.View):
    """The other person accepts first. Then the server votes."""

    def __init__(self, first, second, load):
        super().__init__(timeout=120)
        self.first, self.second, self.load = first, second, load
        self.votes, self.message, self.closing = {}, None, None
        self.remove_item(self.vote_first)
        self.remove_item(self.vote_second)

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success)
    async def accept(self, interaction, button):
        if interaction.user.id != self.second.id:
            await interaction.response.send_message("This one isn't for you.", ephemeral=True)
            return
        self.clear_items()  # No second press while Last.fm is answering.
        await interaction.response.edit_message(content=None, view=None)
        try:
            embed = await self.load()
        except LastFmError as error:
            self.stop()
            await interaction.edit_original_response(embed=card("No battle", str(error), colour=theme.WARNING))
            return
        self.vote_first.label = self.first.display_name[:70]
        self.vote_second.label = self.second.display_name[:70]
        self.add_item(self.vote_first)
        self.add_item(self.vote_second)
        self.timeout = None  # The vote below closes it.
        self.message = await interaction.edit_original_response(embed=embed, view=self)
        self.closing = asyncio.create_task(self.finish_later())

    async def finish_later(self):
        await asyncio.sleep(VOTE_SECONDS)
        await self.finish()

    async def finish(self):
        self.stop()
        first, second = self.score()
        winner = self.first if first > second else self.second if second > first else None
        embed = self.message.embeds[0]
        embed.description = None
        field(embed, "Result", (f"**{safe(winner.display_name, 60)}** has the better taste" if winner else "It's a draw")
              + f" · {max(first, second)} to {min(first, second)}", inline=False)
        try:
            await self.message.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass

    def score(self):
        votes = list(self.votes.values())
        return votes.count(1), votes.count(2)

    async def vote(self, interaction, choice):
        if interaction.user.id in (self.first.id, self.second.id):
            await interaction.response.send_message("You can't vote in your own battle.", ephemeral=True)
            return
        self.votes[interaction.user.id] = choice
        await interaction.response.send_message("Vote counted. You can still change it.", ephemeral=True)

    @discord.ui.button(style=discord.ButtonStyle.primary)
    async def vote_first(self, interaction, button):
        await self.vote(interaction, 1)

    @discord.ui.button(style=discord.ButtonStyle.danger)
    async def vote_second(self, interaction, button):
        await self.vote(interaction, 2)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(content=None, view=None, embed=card(
                    "No battle", "They didn't accept in time.", colour=theme.NEUTRAL))
            except discord.HTTPException:
                pass


class WhoseSong(discord.ui.View):
    """Up to four names. Everyone gets one try, and the first right answer wins."""

    def __init__(self, people, answer):
        super().__init__(timeout=GUESS_SECONDS)
        self.answer, self.tried, self.winner, self.message = answer, set(), None, None
        for person in people:
            button = discord.ui.Button(label=person.display_name[:70])
            button.callback = self.pick(person)
            self.add_item(button)

    def pick(self, person):
        async def chosen(interaction):
            if interaction.user.id == self.answer.id:
                await interaction.response.send_message("It's your song. Keep quiet.", ephemeral=True)
            elif self.winner or interaction.user.id in self.tried:
                await interaction.response.send_message("You only get one try.", ephemeral=True)
            else:
                self.tried.add(interaction.user.id)
                if person.id != self.answer.id:
                    await interaction.response.send_message("Not them.", ephemeral=True)
                    return
                self.winner = interaction.user
                self.stop()
                await interaction.response.edit_message(embed=self.result(interaction.message.embeds[0]), view=None)
        return chosen

    def result(self, embed):
        field(embed, "Answer", f"**{safe(self.answer.display_name, 60)}** · " + (
            f"**{safe(self.winner.display_name, 60)}** got it!" if self.winner else "Nobody got it."), inline=False)
        return embed

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(embed=self.result(self.message.embeds[0]), view=None)
            except discord.HTTPException:
                pass


def register_music_games(register, service):
    @register("tastebattle", "Put your top artists against someone else's and let the server vote: ?tastebattle @member")
    async def tastebattle(ctx, member: MemberReference):
        if not ctx.guild:
            raise LastFmError("Run this in a server.")
        if member.bot or member.id == ctx.author.id:
            raise LastFmError("Choose another member to battle.")
        first, second = ctx.author, member
        service.account(first.id)
        try:
            service.account(second.id)
        except LastFmError:
            raise LastFmError("They haven't linked a Last.fm account yet.") from None

        async def load():
            # Read the accounts again, in case someone unlinked theirs before accepting.
            names = [service.account(person.id) for person in (first, second)]
            charts = await asyncio.gather(*(
                service.request("user.getTopArtists", user=name, period="1month", limit=5) for name in names))
            embed = card("⚔️ Taste battle", f"Who has the better taste? Voting ends <t:{int(time()) + VOTE_SECONDS}:R>.",
                         colour=theme.MUSIC)
            for person, chart in zip((first, second), charts):
                top = artist_names(chart)[:5]
                if not top:
                    raise LastFmError("One of you hasn't scrobbled anything this month.")
                field(embed, safe(person.display_name, 60), "\n".join(
                    f"**{n}.** {safe(name, 60)}" for n, name in enumerate(top, 1)))
            embed.set_footer(text="Top artists from the last month on Last.fm")
            return embed

        view = Battle(first, second, load)
        view.message = await ctx.send(
            member.mention, view=view, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member]),
            embed=card("⚔️ Taste battle", f"**{safe(first.display_name, 60)}** challenges **{safe(second.display_name, 60)}**. "
                       "Accepting shows your top Last.fm artists from the last month here.", colour=theme.MUSIC))

    @register("fmroast", "Get your last week of listening roasted")
    async def fmroast(ctx):
        username = service.account(ctx.author.id)
        tracks, artists, recent = await asyncio.gather(
            service.request("user.getTopTracks", user=username, period="7day", limit=1),
            service.request("user.getTopArtists", user=username, period="7day", limit=200),
            service.request("user.getRecentTracks", user=username, limit=50))
        hours = []
        for row in rows(recent, "recenttracks", "track"):
            stamp = str((row.get("date") or {}).get("uts", ""))
            if stamp.isdecimal():
                hours.append(int(stamp) // 3600 % 24)
        lines = roast_lines(rows(tracks, "toptracks", "track"), rows(artists, "topartists", "artist"), hours)
        if not lines:
            raise LastFmError("You haven't scrobbled anything this week. That's the roast.")
        embed = card("🔥 Your week in music", "\n\n".join(lines), colour=theme.MUSIC)
        embed.set_footer(text="Last 7 days on Last.fm")
        await ctx.send(embed=embed)

    @register("whosong", "Guess whose song it is, or use join and leave to choose whether yours can come up: "
              "?whosong [join|leave]", ("whosesong",))
    async def whosong(ctx, choice: str = ""):
        p, choice = ctx.clean_prefix, choice.casefold()
        if choice == "join":
            if service.index.read_participant(ctx.author.id) is None:
                raise LastFmError(f"Turn on your listening index first with `{p}fmindex on`.")
            await asyncio.to_thread(set_player, service.root, ctx.author.id, True)
            await ctx.send(embed=card("You're in", "Your most-played song of the month can now come up in `whosong`, in any "
                                      f"server you share with Actualic. Use `{p}whosong leave` to stop.", colour=theme.SUCCESS))
            return
        if choice == "leave":
            await asyncio.to_thread(set_player, service.root, ctx.author.id, False)
            await ctx.send(embed=card("You're out", "Your songs won't come up in `whosong`.", colour=theme.NEUTRAL))
            return
        if choice:
            raise LastFmError(f"Use `{p}whosong`, `{p}whosong join` or `{p}whosong leave`.")
        if not ctx.guild:
            raise LastFmError("Run this in a server.")
        if not ctx.guild.chunked:
            raise LastFmError("Server membership is still loading. Try again shortly.")
        people = {str(member.id): member for member in ctx.guild.members if not member.bot}
        index = await asyncio.to_thread(service.index.coverage)
        joined = [row[0] for row in index if row[0] in people]
        songs = await asyncio.to_thread(song_choices, service.root, joined, int(time()) - SONG_DAYS * 86400)
        if len(songs) < 3:
            raise LastFmError(f"This needs at least 3 members who've used `{p}whosong join` and played a song "
                              f"{MIN_PLAYS} times this month.")
        member, artist, track, count = random.choice(songs)
        others = random.sample([row[0] for row in songs if row[0] != member], min(3, len(songs) - 1))
        choices = [people[number] for number in random.sample([member, *others], len(others) + 1)]
        artist, track = await asyncio.to_thread(song_names, service.root, member, artist, track)
        embed = card("🎧 Whose song is this?", f"### {safe(track, 150)}\nby **{safe(artist, 120)}**\n\nSomeone here has played it "
                     f"**{count:,}** times in the last {SONG_DAYS} days.", colour=theme.MUSIC)
        embed.set_footer(text=f"{GUESS_SECONDS} seconds, one try each · Only members who joined")
        view = WhoseSong(choices, people[member])
        view.message = await ctx.send(embed=embed, view=view)
