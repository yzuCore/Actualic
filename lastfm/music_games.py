import asyncio
from collections import deque
from dataclasses import dataclass
from io import BytesIO
import random
import re
from time import monotonic, time
import unicodedata
from urllib.parse import quote

import discord
from discord.ext import commands
from PIL import Image

from community.slurs import has_slur
from core import theme
from core.command_input import MemberReference
from core.command_ui import BriefUsageError, OwnedView, UsageError, artwork_card, card, field, safe
from core.modules import Module
from database.storage import _connection
from lastfm.account_views import objects, text_value
from lastfm.artwork import placeholder_artwork, ranked_covers
from lastfm.discovery import artist_names
from lastfm.lastfm_client import LastFmError
from lastfm.listening import display_names, prepare
from lastfm.profile_cards import artist_picture, optional_data, sharper_cover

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
    with _connection(root) as db:
        prepare_players(db)
        return db.execute("INSERT OR IGNORE INTO fm_whosong VALUES(?)" if joined else "DELETE FROM fm_whosong WHERE member=?",
                          (str(member),)).rowcount > 0


def song_choices(root, members, since):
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
        self.clear_items()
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
        self.timeout = None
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
        field(embed, "Result", (f"{winner.mention} has the better taste" if winner else "It's a draw")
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
            f"{self.winner.mention} got it!" if self.winner else "Nobody got it."), inline=False)
        return embed

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(embed=self.result(self.message.embeds[0]), view=None)
            except discord.HTTPException:
                pass


def register_music_games(register, service):
    @register("tastebattle", "Put your top artists against someone else's and let the server vote: .tastebattle @member")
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
            embed=card("⚔️ Taste battle", f"{first.mention} challenges {second.mention}. "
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

        await ctx.send(embed=embed)

    @register("whosong", "Guess whose song it is, or use join and leave to choose whether yours can come up: "
              ".whosong [join|leave]", ("whosesong",))
    async def whosong(ctx, choice: str = ""):
        p, choice = ctx.clean_prefix, choice.casefold()
        if choice == "join":
            if service.index.read_participant(ctx.author.id) is None:
                raise LastFmError(f"Turn on your listening index first with `{p}fmindex on`.")
            await asyncio.to_thread(set_player, service.root, ctx.author.id, True)
            await ctx.send(embed=card(None, "You're in. Your most-played song of the month can now come up in `whosong`, "
                                      "in any server you share with Actualic.", colour=theme.SUCCESS))
            return
        if choice == "leave":
            await asyncio.to_thread(set_player, service.root, ctx.author.id, False)
            await ctx.send(embed=card(None, "Your songs won't come up in `whosong` any more.", colour=theme.NEUTRAL))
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


GAMES = {"jumble": "Jumble", "pixel": "Pixel", "fmhigherlower": "Higher or lower"}
SECONDS = {"jumble": 25, "pixel": 45, "fmhigherlower": 30}
SHOWN, SPARE = 3, 8
BLOCKS = (8, 12, 16, 22, 30, 42, 58, 80, 110)
CROSSES = 20
AGAIN = 120
ALIKE = str.maketrans({"ø": "o", "đ": "d", "ł": "l", "æ": "ae", "œ": "oe", "ı": "i", "$": "s", "&": " and "})
EXTRAS = re.compile(r"\s*(?:\([^()]*\)|\[[^\[\]]*\]|\s-\s(?:ep|single|deluxe.*|.*edition|.*remaster(?:ed)?))\s*$", re.I)


def plain(name):
    text = re.sub(r"(?<=\w)!(?=\w)", "i", name.casefold()).translate(ALIKE)
    text = "".join(letter for letter in unicodedata.normalize("NFKD", text) if not unicodedata.combining(letter))
    words = re.findall(r"[^\W_]+", text)
    return "".join(words[1:] if len(words) > 1 and words[0] == "the" else words) or " ".join(name.casefold().split())


def album_title(name):
    while (shorter := EXTRAS.sub("", name)) != name and shorter.strip():
        name = shorter
    return name.strip()


def typos(first, second):
    before, row = [], list(range(len(second) + 1))
    for i, letter in enumerate(first, 1):
        older, before, row = before, row, [i]
        for j, other in enumerate(second, 1):
            row.append(min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (letter != other)))
            if i > 1 and j > 1 and letter == second[j - 2] and first[i - 2] == other:
                row[j] = min(row[j], older[j - 2] + 1)
    return row[-1]


def matches(guess, answers):
    guess = plain(guess)
    for answer in map(plain, answers):
        spare = 0 if len(answer) < 5 else 1 if len(answer) < 9 else 2
        if guess == answer or (abs(len(guess) - len(answer)) <= spare and re.sub(r"\D", "", guess) == re.sub(r"\D", "", answer)
                               and typos(guess, answer) <= spare):
            return True
    return False


def can_jumble(name):
    return len(name) <= 40 and len({letter for letter in name.casefold() if letter.isalnum()}) >= 4


def jumbled(name, rng=random):
    def mix(word):
        letters = [letter for letter in word if letter.isalnum()]
        for _ in range(30 if len(set(letters)) > 1 else 0):
            mixed = rng.sample(letters, len(letters))
            if mixed != letters:
                return "".join(mixed.pop(0) if letter.isalnum() else letter for letter in word)
        return word
    return " ".join(map(mix, name.upper().split()))


def pixelated(data, blocks, side=640):
    with Image.open(BytesIO(data)) as cover:
        small = cover.convert("RGB").resize((blocks, blocks), Image.Resampling.BOX)
    output = BytesIO()
    small.resize((side, side), Image.Resampling.NEAREST).save(output, "PNG")
    output.seek(0)
    return output


def tags_of(info, *skip):
    tags = info.get("tags") or info.get("toptags")
    names = [text_value(tag.get("name"), "") for tag in objects(tags.get("tag"))] if isinstance(tags, dict) else []
    skip = {plain(name) for name in (*skip, "seen live", "albums I own")}
    return [name for name in names if 0 < len(name) <= 30 and plain(name) not in skip and not has_slur(name)]


def letters_of(name):
    return [letter.upper() for letter in name if letter.isalnum()]


def without_answer(clues, answers):
    hidden = [plain(answer) for answer in answers]
    return [clue for clue in clues if clue and not any(answer in plain(clue) for answer in hidden)]


def played_clue(item, rank, them):
    total = plays(item)
    return f"You've played {them} **{total:,}** time{'s' * (total != 1)}, which makes {them} your **#{rank}**"


def artist_clues(name, item, rank, info, tracks, albums):
    tags, letters = tags_of(info, name), letters_of(name)
    similar = [text_value(row.get("name"), "") for row in objects((info.get("similar") or {}).get("artist"))]
    similar = without_answer(similar, [name])
    listeners = plays({"playcount": (info.get("stats") or {}).get("listeners")})
    songs = [row["name"] for row in rows(tracks, "toptracks", "track")]
    records = [row["name"] for row in rows(albums, "topalbums", "album")]
    clues = without_answer([
        played_clue(item, rank, "them") + " artist",
        tags and f"Genre: **{safe(tags[0], 40)}**",
        listeners and f"**{listeners:,}** people have played them on Last.fm",
        tags[1:] and f"Also tagged **{safe(tags[1], 40)}**",
        similar and f"Fans also like **{safe(similar[0], 60)}**",
        similar[1:] and f"They also like **{safe(similar[1], 60)}**",
        records and f"They made **{safe(records[0], 80)}**",
        songs and f"A popular song: **{safe(songs[0], 80)}**",
        songs[1:] and f"Another song: **{safe(songs[1], 80)}**",
    ], [name])
    return clues + [f"Starts with **{letters[0]}**", f"Ends with **{letters[-1]}**",
                    *(f"Letter {place} is **{letters[place - 1]}**" for place in range(2, len(letters) // 2 + 1))]


def album_clues(name, artist, item, rank, info):
    title = album_title(name)
    tags, letters = tags_of(info, name, title, artist), letters_of(title)
    songs = [text_value(row.get("name"), "") for row in objects((info.get("tracks") or {}).get("track"))]
    listeners, words = plays({"playcount": info.get("listeners")}), len(title.split())
    named = [song for song in songs if without_answer([song], [title])]
    clues = without_answer([
        played_clue(item, rank, "it") + " album",
        tags and f"Genre: **{safe(tags[0], 40)}**",
        listeners and f"**{listeners:,}** people have played it on Last.fm",
        songs and f"It has **{len(songs)}** track{'s' * (len(songs) != 1)}",
        f"The artist starts with **{(letters_of(artist) or ['?'])[0]}**",
        f"The title is **{words}** word{'s' * (words != 1)}",
        named and f"It has a song called **{safe(named[-1], 80)}**",
        f"It's by **{safe(artist, 80)}**",
        named[1:] and f"Another song: **{safe(named[0], 80)}**",
    ], [title])
    return clues + ([f"Starts with **{letters[0]}**", f"Ends with **{letters[-1]}**"] if len(letters) > 2 else [])


@dataclass
class Puzzle:
    game: str
    answer: str
    answers: tuple
    clues: list
    link: str
    by: str = ""
    text: str = ""
    data: bytes | None = None
    picture: str | None = None
    colour: int | None = None


def prepare_scores(db):
    db.execute("""CREATE TABLE IF NOT EXISTS fm_game_scores(
        guild INTEGER, member INTEGER, game TEXT, played INTEGER NOT NULL, won INTEGER NOT NULL, streak INTEGER NOT NULL,
        best INTEGER NOT NULL, fastest INTEGER, PRIMARY KEY(guild,member,game)) WITHOUT ROWID""")


def with_scores(root, work):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare_scores(db)
        return work(db)


def save_score(root, guild, member, game, won, *, run=None, fastest=None):
    def work(db):
        old = db.execute("SELECT streak,best FROM fm_game_scores WHERE guild=? AND member=? AND game=?",
                         (guild, member, game)).fetchone() or (0, 0)
        streak = run if run is not None else old[0] + 1 if won else 0
        db.execute("""INSERT INTO fm_game_scores VALUES(?,?,?,1,?,?,?,?) ON CONFLICT(guild,member,game) DO UPDATE SET
            played=played+1,won=won+excluded.won,streak=excluded.streak,best=max(best,excluded.best),
            fastest=coalesce(min(fastest,excluded.fastest),fastest,excluded.fastest)""",
                   (guild, member, game, won, streak, streak, fastest))
        return streak, old[1]
    return with_scores(root, work)


def member_scores(root, guild, member):
    return with_scores(root, lambda db: {row[0]: row[1:] for row in db.execute(
        "SELECT game,played,won,streak,best,fastest FROM fm_game_scores WHERE guild=? AND member=?", (guild, member))})


def leaders(root, guild, game):
    order = "best" if game == "fmhigherlower" else "won"
    return with_scores(root, lambda db: db.execute(
        f"SELECT member,{order},fastest FROM fm_game_scores WHERE guild=? AND game=? AND {order}>0 "
        f"ORDER BY {order} DESC,fastest,member LIMIT 50", (guild, game)).fetchall())


def saved_scores(db, member):
    prepare_scores(db)
    return [{"guild_id": guild, "game": game, "played": played, "won": won, "best_streak": best, "fastest_ms": fastest}
            for guild, game, played, won, best, fastest in db.execute(
                "SELECT guild,game,played,won,best,fastest FROM fm_game_scores WHERE member=? ORDER BY guild,game", (member,))]


def forget_member(db, member):
    prepare_scores(db)
    db.execute("DELETE FROM fm_game_scores WHERE member=?", (member,))


def forget_guild(root, guild):
    with_scores(root, lambda db: db.execute("DELETE FROM fm_game_scores WHERE guild=?", (guild,)))


class PlayAgain(discord.ui.Button):
    def __init__(self, start):
        super().__init__(label="Play again", style=discord.ButtonStyle.primary)
        self.start = start

    async def callback(self, interaction):
        await interaction.response.defer()
        view, self.disabled = self.view, True
        try:
            await self.start()
        except UsageError as error:
            self.disabled = False
            await interaction.followup.send(str(error), ephemeral=True)
            return
        view.stop()
        await interaction.edit_original_response(view=None)


class Round(OwnedView):
    def __init__(self, cog, ctx, puzzle):
        super().__init__(ctx)
        self.timeout = None
        self.cog, self.puzzle = cog, puzzle
        self.asked = self.crosses = 0
        self.over, self.clock, self.lock = False, None, asyncio.Lock()
        self.began, self.ends = monotonic(), int(time()) + SECONDS[puzzle.game]
        self.label()

    @property
    def spare(self):
        most = SPARE if self.puzzle.data else min(SPARE, len(self.puzzle.clues) - SHOWN)
        return max(0, most - self.asked)

    def label(self):
        self.hint.label, self.hint.disabled = f"Hint ({self.spare} left)" if self.spare else "No hints left", not self.spare

    def embed(self):
        clues = "\n".join(f"- {clue}" for clue in self.puzzle.clues[:SHOWN + self.asked])
        embed = artwork_card("🎧 Which artist is this?" if self.puzzle.game == "jumble" else "🖼️ Which album is this?",
                             f"{self.puzzle.text}{clues}\n\nType the {'artist' if self.puzzle.game == 'jumble' else 'album'} in "
                             f"chat. Time's up <t:{self.ends}:R>.", self.puzzle.colour)
        if self.puzzle.data:
            embed.set_image(url=f"attachment://{self.picture_name}")
        return embed

    @property
    def picture_name(self):
        return f"cover-{self.ends}-{self.asked}.png"

    async def files(self):
        if not self.puzzle.data:
            return []
        picture = await asyncio.to_thread(pixelated, self.puzzle.data, BLOCKS[self.asked])
        return [discord.File(picture, self.picture_name)]

    async def begin(self):
        self.message = await self.ctx.send(embed=self.embed(), view=self, files=await self.files(), as_written=True)
        self.began = monotonic()
        self.clock = asyncio.create_task(self.run_out())

    async def run_out(self):
        await asyncio.sleep(max(0, self.ends - time()))
        await self.finish("Time's up")

    @discord.ui.button(label="Hint", style=discord.ButtonStyle.primary)
    async def hint(self, interaction, button):
        await interaction.response.defer()
        async with self.lock:
            if self.over or not self.spare:
                return
            self.asked += 1
            self.label()
            await interaction.edit_original_response(embed=self.embed(), view=self, attachments=await self.files())

    @discord.ui.button(label="Give up", style=discord.ButtonStyle.secondary)
    async def give_up(self, interaction, button):
        await interaction.response.defer()
        await self.finish("You gave up")

    async def guess(self, message):
        if self.over:
            return None
        if matches(message.content, self.puzzle.answers):
            asyncio.create_task(self.finish("Got it", message.author))
            return "✅"
        self.crosses += 1
        return "❌" if self.crosses <= CROSSES else None

    async def finish(self, how, winner=None):
        if self.over:
            return
        self.over, took = True, monotonic() - self.began
        self.cog.rounds.pop(self.ctx.channel.id, None)
        if self.clock is not None and self.clock is not asyncio.current_task():
            self.clock.cancel()
        lines = [await self.cog.score(self, winner, took)]
        puzzle = self.puzzle
        answer = f"**[{safe(puzzle.answer, 120).replace('[', '(').replace(']', ')')}]({puzzle.link})**"
        lines.insert(0, f"It was {answer}" + (f" by **{safe(puzzle.by, 100)}**" if puzzle.by else "") + ".")
        embed = artwork_card(f"{'🎉' if winner else '⌛' if self.clock is asyncio.current_task() else '🏳️'} {how}",
                             "\n".join(line for line in lines if line), puzzle.colour)
        if puzzle.picture:
            (embed.set_image if puzzle.data else embed.set_thumbnail)(url=puzzle.picture)
        self.clear_items()
        self.add_item(PlayAgain(lambda: self.cog.play(self.ctx, puzzle.game)))
        self.timeout = AGAIN
        async with self.lock:
            try:
                await self.message.edit(embed=embed, view=self, attachments=[])
            except discord.HTTPException:
                self.stop()

    async def on_timeout(self):
        try:
            await self.message.edit(view=None)
        except discord.HTTPException:
            pass


class HigherLower(OwnedView):
    def __init__(self, cog, ctx, service, pool, best, rng=random):
        super().__init__(ctx)
        self.timeout, self.clock = None, None
        self.cog, self.service, self.pool, self.best, self.rng = cog, service, list(pool), best, rng
        self.streak, self.busy, self.over = 0, False, False
        self.known = self.pool.pop(self.rng.randrange(len(self.pool)))
        self.other = self.next_artist()
        self.picture = self.colour = None

    def next_artist(self):
        apart = max(1.5, 6 - self.streak * 0.4)
        fair = [row for row in self.pool if row[1] != self.known[1]]
        near = [row for row in fair if 1 / apart <= row[1] / self.known[1] <= apart]
        if not fair:
            return None
        chosen = self.rng.choice(near or fair)
        self.pool.remove(chosen)
        return chosen

    async def look(self):
        self.picture, self.colour = await artist_picture(self.service, self.other[0])
        self.ends = int(time()) + SECONDS["fmhigherlower"]

    def dressed(self, title, text):
        embed = artwork_card(title, text, self.service.embed_colour(self.service.settings(self.ctx.author.id), self.colour))
        if self.picture:
            embed.set_thumbnail(url=self.picture)
        return embed

    def embed(self):
        streak = f"Streak **{self.streak}** · " if self.streak else ""
        return self.dressed("📊 Higher or lower", f"You've played **{safe(self.known[0], 80)}** **{self.known[1]:,}** times.\n\n"
                            f"### {safe(self.other[0], 80)}\nHave you played them more, or less?\n\n"
                            f"-# {streak}Best **{max(self.best, self.streak)}** · Answer <t:{self.ends}:R>")

    async def begin(self):
        await self.look()
        self.message = await self.ctx.send(embed=self.embed(), view=self, as_written=True)
        self.clock = asyncio.create_task(self.run_out())

    async def run_out(self):
        await asyncio.sleep(max(0, self.ends - time()))
        await self.finish("⌛ Time's up")

    async def answer(self, interaction, higher):
        await interaction.response.defer()
        if self.busy or self.over:
            return
        self.busy = True
        if self.clock is not None:
            self.clock.cancel()
        try:
            if (self.other[1] > self.known[1]) is not higher:
                await self.finish("❌ Not quite")
                return
            self.streak += 1
            self.known, self.other = self.other, self.next_artist()
            if self.other is None:
                await self.finish("🏆 You beat the whole list")
                return
            await self.look()
            self.clock = asyncio.create_task(self.run_out())
            await interaction.edit_original_response(embed=self.embed(), view=self)
        finally:
            self.busy = False

    @discord.ui.button(label="Higher", emoji="🔼", style=discord.ButtonStyle.success)
    async def higher(self, interaction, button):
        await self.answer(interaction, True)

    @discord.ui.button(label="Lower", emoji="🔽", style=discord.ButtonStyle.danger)
    async def lower(self, interaction, button):
        await self.answer(interaction, False)

    async def finish(self, title):
        if self.over:
            return
        self.over = True
        text = f"You've played **{safe(self.other[0], 80)}** **{self.other[1]:,}** times.\n\n" if self.other else ""
        _, best = await asyncio.to_thread(save_score, self.cog.root, self.ctx.guild.id, self.ctx.author.id, "fmhigherlower",
                                          self.streak, run=self.streak)
        text += f"You got **{self.streak}** in a row. "
        text += ("That's your new best!" if self.streak > best else f"Your best is **{best}**.")
        self.clear_items()
        self.add_item(PlayAgain(lambda: self.cog.play(self.ctx, "fmhigherlower")))
        self.timeout = AGAIN
        try:
            await self.message.edit(embed=self.dressed(title, text), view=self)
        except discord.HTTPException:
            self.stop()

    async def on_timeout(self):
        try:
            await self.message.edit(view=None)
        except discord.HTTPException:
            pass


class ScoresView(OwnedView):
    def __init__(self, ctx, own, top):
        super().__init__(ctx)
        self.pages, self.at = (own, top), 0

    @discord.ui.button(label="Server leaders", style=discord.ButtonStyle.secondary)
    async def other(self, interaction, button):
        self.at = 1 - self.at
        button.label = "Back to scores" if self.at else "Server leaders"
        await interaction.response.edit_message(embed=self.pages[self.at], view=self)


class GuessingGames(commands.Cog):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.rounds = {}
        self.lately = {}

    @commands.Cog.listener()
    async def on_message(self, message):
        running = self.rounds.get(message.channel.id)
        if running is None or message.author.bot or not message.content or len(message.content) > 100:
            return
        if message.content.startswith(running.ctx.clean_prefix):
            return
        if mark := await running.guess(message):
            try:
                await message.add_reaction(mark)
            except discord.HTTPException:
                pass

    async def favourites(self, user, kind):
        service = self.bot.lastfm_service
        try:
            username = service.account(user)
            body = await service.request(f"user.getTop{kind.title()}s", user=username, period="overall", limit=200)
        except LastFmError as error:
            raise BriefUsageError(str(error)) from None
        return username, [(row["name"], text_value(row.get("artist"), ""), row, rank)
                          for rank, row in enumerate(rows(body, f"top{kind}s", kind), 1) if plays(row)]

    def choose(self, user, game, found):
        seen = self.lately.setdefault((user, game), deque(maxlen=15))
        fresh = [row for row in found if row[0] not in seen] or found
        return random.sample(fresh, min(5, len(fresh)))

    async def artist_puzzle(self, user):
        username, found = await self.favourites(user, "artist")
        found = [row for row in found if can_jumble(row[0])]
        if not found:
            raise BriefUsageError("You need a few artists on Last.fm first. Play some music, then try again.")
        name, _, item, rank = self.choose(user, "jumble", found)[0]
        service = self.bot.lastfm_service
        info, tracks, albums, (picture, colour) = await asyncio.gather(
            optional_data(service, "artist.getInfo", artist=name, username=username, autocorrect=1),
            optional_data(service, "artist.getTopTracks", artist=name, autocorrect=1, limit=5),
            optional_data(service, "artist.getTopAlbums", artist=name, autocorrect=1, limit=5),
            artist_picture(service, name))
        info = info.get("artist") or {}
        return Puzzle("jumble", name, (name,), artist_clues(name, item, rank, info, tracks, albums),
                      "https://www.last.fm/music/" + quote(name, safe=""), text=f"## {safe(jumbled(name), 100)}\n",
                      picture=picture, colour=service.embed_colour(service.settings(user), colour))

    async def album_puzzle(self, user):
        username, found = await self.favourites(user, "album")
        found = [row for row in found if row[1] and len(plain(album_title(row[0]))) >= 2]
        service = self.bot.lastfm_service
        for name, artist, item, rank in self.choose(user, "pixel", found):
            cover = next((url for _, url in ranked_covers(objects(item.get("image"))) if not placeholder_artwork(url)), None)
            data, _, colour = await service.artwork_colours.lookup(cover) if cover else (None, 0, None)
            if data:
                break
        else:
            raise BriefUsageError("None of the albums I picked has a cover I can use. Try again, or play some more music first.")
        info, sharp = await asyncio.gather(
            optional_data(service, "album.getInfo", artist=artist, album=name, username=username, autocorrect=1),
            sharper_cover(service, cover, name, artist))
        title = album_title(name)
        return Puzzle("pixel", name, (name, title), album_clues(name, artist, item, rank, info.get("album") or {}),
                      f"https://www.last.fm/music/{quote(artist, safe='')}/{quote(name, safe='')}", by=artist, data=data,
                      picture=sharp or cover, colour=service.embed_colour(service.settings(user), colour))

    async def play(self, ctx, game):
        if game == "fmhigherlower":
            _, found = await self.favourites(ctx.author.id, "artist")
            if len(found) < 10:
                raise BriefUsageError("You need at least 10 artists on Last.fm for this one.")
            scores = await asyncio.to_thread(member_scores, self.root, ctx.guild.id, ctx.author.id)
            pool = [(name, plays(item)) for name, _, item, _ in found]
            await HigherLower(self, ctx, self.bot.lastfm_service, pool, scores.get(game, (0,) * 5)[3]).begin()
            return
        channel = ctx.channel.id
        if channel in self.rounds:
            raise BriefUsageError("A game is already running in this channel.")
        self.rounds[channel] = None
        try:
            puzzle = await (self.artist_puzzle if game == "jumble" else self.album_puzzle)(ctx.author.id)
            self.lately[(ctx.author.id, game)].append(puzzle.answer)
            while len(self.lately) > 500:
                self.lately.pop(next(iter(self.lately)))
            running = Round(self, ctx, puzzle)
            await running.begin()
            if not running.over:
                self.rounds[channel] = running
        finally:
            if self.rounds.get(channel) is None:
                self.rounds.pop(channel, None)

    async def score(self, played, winner, took):
        guild, game, starter = played.ctx.guild.id, played.puzzle.game, played.ctx.author
        if winner is None or winner.id != starter.id:
            await asyncio.to_thread(save_score, self.root, guild, starter.id, game, 0)
        if winner is None:
            return ""
        streak, best = await asyncio.to_thread(save_score, self.root, guild, winner.id, game, 1, fastest=int(took * 1000))
        run = f" That's **{streak}** in a row{', a new best' if streak > best else ''}." if streak > 1 else ""
        return f"{winner.mention} got it in **{took:.1f}** seconds.{run}"

    @commands.command()
    @commands.guild_only()
    @commands.cooldown(3, 30, commands.BucketType.user)
    async def jumble(self, ctx):
        """Work out one of your artists from mixed-up letters. You get 25 seconds and some hints."""
        async with ctx.typing():
            await self.play(ctx, "jumble")

    @commands.command(aliases=["pixelcover"])
    @commands.guild_only()
    @commands.cooldown(3, 30, commands.BucketType.user)
    @commands.bot_has_permissions(attach_files=True)
    async def pixel(self, ctx):
        """Name one of your albums from its pixelated cover. Each hint makes it sharper."""
        async with ctx.typing():
            await self.play(ctx, "pixel")

    @commands.command(aliases=["fmhl"])
    @commands.guild_only()
    @commands.cooldown(3, 30, commands.BucketType.user)
    async def fmhigherlower(self, ctx):
        """Have you played this artist more or less than the last one? See how long you can go."""
        async with ctx.typing():
            await self.play(ctx, "fmhigherlower")

    @commands.command()
    @commands.guild_only()
    @commands.cooldown(3, 15, commands.BucketType.user)
    async def gamestats(self, ctx, member: MemberReference = None):
        """See your wins, streaks and fastest answers in the music games, and who leads the server."""
        member = member or ctx.author
        scores = await asyncio.to_thread(member_scores, self.root, ctx.guild.id, member.id)
        tables = [await asyncio.to_thread(leaders, self.root, ctx.guild.id, game) for game in GAMES]
        p = ctx.clean_prefix
        own = card(f"🎮 {safe(member.display_name, 80)}'s game stats", None if scores else
                   f"No games yet. Try `{p}jumble`, `{p}pixel` or `{p}fmhigherlower`.", colour=theme.MUSIC)
        top = card("🏆 Music game leaders", None if any(tables) else "Nobody has won one here yet.", colour=theme.MUSIC)
        for (game, title), table in zip(GAMES.items(), tables):
            if game in scores:
                field(own, title, score_text(game, *scores[game]))
            here = [(person, value) for number, value, _ in table if (person := ctx.guild.get_member(number))][:5]
            if here:
                unit = "in a row" if game == "fmhigherlower" else "won"
                field(top, title, "\n".join(f"**{place}.** {safe(person.display_name, 40)} · {value:,} {unit}"
                                            for place, (person, value) in enumerate(here, 1)), inline=False)
        view = ScoresView(ctx, own, top)
        view.message = await ctx.send(embed=own, view=view)


def score_text(game, played, won, streak, best, fastest):
    if game == "fmhigherlower":
        return f"Best streak **{best:,}**\n{played:,} game{'s' * (played != 1)}"
    lines = [f"Won **{won:,}** of {played:,} ({won / played:.0%})",
             f"Best streak **{best:,}**" + (f" · now {streak:,}" if streak else "")]
    return "\n".join(lines + ([f"Fastest **{fastest / 1000:.1f}s**"] if fastest else []))


MODULE = Module(
    name="music-guessing",
    title="Music guessing games",
    summary="Guess your own artists and albums from jumbled names, pixelated covers and play counts.",
    category="Fun",
    cogs=(lambda ctx: GuessingGames(ctx.bot, ctx.runtime),),
    files=("lastfm/music_games.py",),
    forget_member=forget_member,
    forget_guild=forget_guild,
    configurable=False,
)
