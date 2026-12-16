"""Games: a daily word with streaks, guess the colour, russian roulette and blacktea.

word_list.txt is the ENABLE word list, which its authors released into the public domain.
"""

import asyncio
import random
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import discord
from discord.ext import commands

from core import theme
from core.command_ui import BriefUsageError, card, field, safe
from core.modules import Module
from core.permissions import has_permission
from database.storage import _connection

# The answers, used in a fixed shuffled order, one a day.
ANSWERS = """
about above actor adapt admit adult after again agent agree alarm album alert alien alive allow alone amber angel anger
angle angry ankle apple apron arena argue arrow aside asset audio avoid award awful bacon badge baker basic beach beard
beast begin below bench berry birth black blade blame blank blast blaze blend blind block bloom board boast bonus boost
booth brain brake brand brave bread break brick bride brief bring broad brown brush build bunch burst cabin cable camel
candy cargo carry catch cause chain chair chalk charm chart chase cheap check cheek cheer chess chest chief child chill
choir civil claim clash class clean clear clerk click cliff climb clock close cloth cloud clown coach coast cobra comet
comic coral couch count court cover crack craft crane crash crawl crazy cream creek crime crisp cross crowd crown crust
curve cycle daily dairy dance delay depth diary dizzy dodge donor doubt dough draft drain drama dream dress drift drink
drive eager eagle early earth eight elbow elite empty enemy enjoy enter equal error event exact extra fable faint fairy
faith false fancy favor feast fence ferry fever field fifty fight final flame flash fleet float flock flood floor flour
fluid focus force forge forum found frame fresh front frost fruit fully funny ghost giant given glass globe glory glove
grace grade grain grand grape graph grass great green greet grill group guard guess guest guide habit happy harsh heart
heavy hello honey honor horse hotel house human humor hurry ideal image index inner input ivory jelly jewel joint judge
juice knife knock label large laser later laugh layer learn lemon level light limit liver local logic loose lucky lunar
lunch magic major maple march marsh match medal melon mercy merry metal might minor model money month moral motor mount
mouse mouth movie music nerve night noble noise north novel nurse ocean offer olive onion opera orbit order other outer
owner paint panel panic paper party patch pause peace peach pearl phone photo piano piece pilot pitch pizza place plain
plane plant plate point polar pound power press price pride prime print prize proof proud pulse punch pupil queen quest
quick quiet quilt quote radio raise ranch range rapid reach ready relax reply rider right rival river roast robot rocky
rough round route royal rugby ruler salad salsa sauce scale scare scarf scene scent scout screw sense serve seven shade
shake shape share shark sharp sheep shelf shell shine shirt shock shore short shout siren skate skill skirt sleep slice
slide smart smell smile smoke snack snake solar solid solve sound south space spare spark speak speed spell spice spike
spoon sport stack staff stage stair stamp stand start steak steam steel stick still stone stool storm story stove straw
study sugar sunny super swamp sweet swift swing sword table taste teach thank theme thick thief thing think thorn throw
thumb tiger tired title toast topic torch total touch tough tower toxic track trade trail train treat trend trick truck
trust truth tulip twist uncle under unity upper urban usual valid value vault video virus visit vital vivid vocal voice
wagon waste watch water whale wheat wheel white whole witch woman world worry wound wrist write young youth zebra
""".split()
TRIES = 6
FIRST_DAY = datetime(2026, 12, 1, tzinfo=timezone.utc).date()
MARKS = {"g": "🟩", "y": "🟨", "x": "⬛"}
COLOUR_SECONDS = 20
LOBBY_SECONDS = 25
MAX_PLAYERS = 6
TEA_PLAYERS = 12
TEA_SECONDS = 12  # the first round; each one after is a second shorter
TEA_FASTEST = 5
TEA_WORDS = 400  # letters only come up if at least this many words have them
RUDE = {"ass", "coc", "coo", "cum", "cun", "dyk", "fag", "fuc", "jew", "kik", "nig", "rap", "sex", "shi", "slu", "spi", "tit", "wop"}


@lru_cache(maxsize=1)
def word_list():
    """Every word, with a space each side. One long string takes far less memory than a set of words."""
    return (Path(__file__).parent / "word_list.txt").read_text(encoding="ascii")


def is_word(word):
    return word.isascii() and word.isalpha() and f" {word} " in word_list()


def pick_letters(used=()):
    """Three letters that plenty of words have, in that order."""
    words = word_list()
    while True:
        start = random.randrange(len(words) - 3)
        letters = words[start:start + 3]
        if letters.isalpha() and letters not in RUDE and letters not in used and words.count(letters) >= TEA_WORDS:
            return letters


def today():
    return datetime.now(timezone.utc).date()


def day_number(day):
    return (day - FIRST_DAY).days + 1


def answer_for(day):
    order = random.Random("actualic daily word").sample(ANSWERS, len(ANSWERS))
    return order[(day - FIRST_DAY).days % len(order)]


def marks(guess, answer):
    """g for the right place, y for the wrong place, x for not in the word. Repeated letters count once each."""
    result = ["g" if a == b else "x" for a, b in zip(guess, answer)]
    left = [b for mark, b in zip(result, answer) if mark != "g"]
    for index, letter in enumerate(guess):
        if result[index] == "x" and letter in left:
            result[index] = "y"
            left.remove(letter)
    return "".join(result)


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS daily_word_games (
        member INTEGER PRIMARY KEY, day TEXT NOT NULL, guesses TEXT NOT NULL, finished INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS daily_word_stats (
        member INTEGER PRIMARY KEY, played INTEGER NOT NULL, wins INTEGER NOT NULL,
        streak INTEGER NOT NULL, best INTEGER NOT NULL, last TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS daily_word_wins (
        guild INTEGER, member INTEGER, wins INTEGER NOT NULL, guesses INTEGER NOT NULL,
        PRIMARY KEY(guild, member)) WITHOUT ROWID""")


def run(root, work):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        return work(db)


def forget_member(db, member):
    prepare(db)
    for table in ("daily_word_games", "daily_word_stats", "daily_word_wins"):
        db.execute(f"DELETE FROM {table} WHERE member=?", (member,))


def forget_guild(root, guild):
    run(root, lambda db: db.execute("DELETE FROM daily_word_wins WHERE guild=?", (guild,)))


def read_game(db, member, day):
    row = db.execute("SELECT guesses,finished FROM daily_word_games WHERE member=? AND day=?",
                     (member, day.isoformat())).fetchone()
    return (row[0].split(), bool(row[1])) if row else ([], False)


def load_game(root, member, day):
    return run(root, lambda db: read_game(db, member, day))


def add_guess(root, guild, member, day, guess):
    """Save a guess. Returns (guesses, finished), and updates the streak and server wins when the game ends."""
    def work(db):
        guesses, finished = read_game(db, member, day)
        if finished:
            return guesses, True
        guesses.append(guess)
        won = guess == answer_for(day)
        finished = won or len(guesses) >= TRIES
        db.execute("INSERT OR REPLACE INTO daily_word_games VALUES (?,?,?,?)",
                   (member, day.isoformat(), " ".join(guesses), finished))
        if finished:
            played, wins, streak, best, last = db.execute(
                "SELECT played,wins,streak,best,last FROM daily_word_stats WHERE member=?",
                (member,)).fetchone() or (0, 0, 0, 0, "")
            kept = last == (day - timedelta(days=1)).isoformat()
            streak = (streak if kept else 0) + 1 if won else 0
            db.execute("INSERT OR REPLACE INTO daily_word_stats VALUES (?,?,?,?,?,?)",
                       (member, played + 1, wins + won, streak, max(best, streak), day.isoformat()))
            if won:
                db.execute("""INSERT INTO daily_word_wins VALUES (?,?,1,?) ON CONFLICT(guild,member)
                    DO UPDATE SET wins=wins+1,guesses=guesses+excluded.guesses""", (guild, member, len(guesses)))
        return guesses, finished
    return run(root, work)


def read_stats(root, member, day):
    """(played, wins, current streak, best streak). A streak ends once a whole day is missed."""
    def work(db):
        row = db.execute("SELECT played,wins,streak,best,last FROM daily_word_stats WHERE member=?", (member,)).fetchone()
        if not row:
            return 0, 0, 0, 0
        current = row[4] >= (day - timedelta(days=1)).isoformat()
        return row[0], row[1], row[2] if current else 0, row[3]
    return run(root, work)


def server_wins(root, guild):
    return run(root, lambda db: db.execute(
        "SELECT member,wins,guesses FROM daily_word_wins WHERE guild=? ORDER BY wins DESC,guesses,member LIMIT 100",
        (guild,)).fetchall())


def board(guesses, answer, *, letters):
    rows = []
    for guess in guesses:
        row = "".join(MARKS[mark] for mark in marks(guess, answer))
        rows.append(f"{row}  `{guess.upper()}`" if letters else row)
    return "\n".join(rows)


def unused(guesses, answer):
    """Letters already shown not to be in the word."""
    return " ".join(sorted({letter.upper() for guess in guesses for letter in guess if letter not in answer}))


class GuessModal(discord.ui.Modal, title="Daily word"):
    guess = discord.ui.TextInput(label="Your guess", placeholder="Five letters", min_length=5, max_length=5)

    def __init__(self, cog, channel, day):
        super().__init__(timeout=600)
        self.cog, self.channel, self.day = cog, channel, day

    async def on_submit(self, interaction):
        guess = self.guess.value.casefold()
        if not (guess.isascii() and guess.isalpha()):
            await interaction.response.send_message("Use five letters from A to Z.", ephemeral=True)
            return
        if self.day != today():
            await interaction.response.send_message("That word has ended. Press Play for today's.", ephemeral=True)
            return
        before, over = await asyncio.to_thread(load_game, self.cog.root, interaction.user.id, self.day)
        guesses, finished = await asyncio.to_thread(
            add_guess, self.cog.root, interaction.guild_id, interaction.user.id, self.day, guess)
        embed = self.cog.private_board(guesses, finished, self.day)
        await interaction.response.edit_message(
            embed=embed, view=None if finished else PrivateGame(self.cog, self.channel, self.day))
        if finished and not over:
            await self.cog.announce(self.channel, interaction.user, guesses, self.day)


class PrivateGame(discord.ui.View):
    """The Guess button on a player's own private board."""

    def __init__(self, cog, channel, day):
        super().__init__(timeout=840)
        self.cog, self.channel, self.day = cog, channel, day

    @discord.ui.button(label="Guess", style=discord.ButtonStyle.primary)
    async def guess(self, interaction, button):
        await interaction.response.send_modal(GuessModal(self.cog, self.channel, self.day))


class OpenGame(discord.ui.View):
    """The public Play button. Anyone can press it, and each person gets their own private board."""

    def __init__(self, cog):
        super().__init__(timeout=3600)
        self.cog, self.message = cog, None

    @discord.ui.button(label="Play", style=discord.ButtonStyle.success)
    async def play(self, interaction, button):
        day = today()
        guesses, finished = await asyncio.to_thread(load_game, self.cog.root, interaction.user.id, day)
        view = {} if finished else {"view": PrivateGame(self.cog, interaction.channel, day)}
        await interaction.response.send_message(embed=self.cog.private_board(guesses, finished, day), ephemeral=True, **view)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


def make_colours():
    """Four colours that are easy to tell apart."""
    chosen = []
    while len(chosen) < 4:
        colour = random.randrange(0x1000000)
        parts = [colour >> shift & 255 for shift in (16, 8, 0)]
        if all(sum(abs(a - b) for a, b in zip(parts, [other >> shift & 255 for shift in (16, 8, 0)])) > 180
               for other in chosen):
            chosen.append(colour)
    return chosen


class ColourGame(discord.ui.View):
    """Four numbered buttons. Everyone gets one try, and the first right answer wins."""

    def __init__(self, answer):
        super().__init__(timeout=COLOUR_SECONDS)
        self.answer, self.tried, self.winner, self.message = answer, set(), None, None
        for index in range(4):
            button = discord.ui.Button(label=str(index + 1))
            button.callback = self.pick(index)
            self.add_item(button)

    def pick(self, index):
        async def chosen(interaction):
            if self.winner or interaction.user.id in self.tried:
                await interaction.response.send_message("You only get one try." if not self.winner else "Someone beat you to it.",
                                                        ephemeral=True)
                return
            self.tried.add(interaction.user.id)
            if index != self.answer:
                await interaction.response.send_message("Not that one.", ephemeral=True)
                return
            self.winner = interaction.user
            self.stop()
            await interaction.response.edit_message(view=self.reveal(), embed=self.result(interaction.message.embeds[0]))
        return chosen

    def reveal(self):
        for index, button in enumerate(self.children):
            button.disabled = True
            if index == self.answer:
                button.style = discord.ButtonStyle.success
        return self

    def result(self, embed):
        text = (f"**{safe(self.winner.display_name, 60)}** got it!" if self.winner else "Nobody got it.")
        field(embed, "Answer", f"Number {self.answer + 1}. {text}", inline=False)
        return embed

    async def on_timeout(self):
        if self.message and not self.winner:
            try:
                await self.message.edit(view=self.reveal(), embed=self.result(self.message.embeds[0]))
            except discord.HTTPException:
                pass


class Lobby(discord.ui.View):
    limit = MAX_PLAYERS

    def __init__(self, host):
        super().__init__(timeout=LOBBY_SECONDS)
        self.players = [host]

    def embed(self):
        names = "\n".join(f"🔫 {safe(player.display_name, 60)}" for player in self.players)
        embed = card("Russian roulette", "One chamber is loaded. Whoever gets it is timed out for **1 minute**.\n\n" + names,
                     colour=theme.WARNING)
        embed.set_footer(text=f"Starts in {LOBBY_SECONDS} seconds · 2 to {MAX_PLAYERS} players")
        return embed

    @discord.ui.button(label="Join", style=discord.ButtonStyle.danger)
    async def join(self, interaction, button):
        if any(player.id == interaction.user.id for player in self.players):
            await interaction.response.send_message("You're already in.", ephemeral=True)
            return
        self.players.append(interaction.user)
        await interaction.response.edit_message(embed=self.embed())
        if len(self.players) >= self.limit:
            self.stop()


class TeaLobby(Lobby):
    limit = TEA_PLAYERS

    def embed(self):
        names = "\n".join(f"🍵 {safe(player.display_name, 60)}" for player in self.players)
        embed = card("Blacktea", "Each round, type a word with the three letters before time runs out. "
                     "Last one standing wins.\n\n" + names, colour=theme.COMMUNITY)
        embed.set_footer(text=f"Starts in {LOBBY_SECONDS} seconds · 2 to {TEA_PLAYERS} players")
        return embed


class TeaRound:
    """One round: who still has to answer, and which words are taken."""

    def __init__(self, letters, players, used):
        self.letters, self.used = letters, used
        self.waiting, self.safe = {player.id for player in players}, set()
        self.finished = asyncio.Event()

    def answer(self, member, text):
        """✅ for a good word, ❌ for one somebody already used, None for anything else."""
        word = text.strip().casefold()
        if member not in self.waiting or self.letters not in word or len(word) > 40 or not is_word(word):
            return None
        if word in self.used:
            return "❌"
        self.used.add(word)
        self.waiting.discard(member)
        self.safe.add(member)
        if not self.waiting:
            self.finished.set()
        return "✅"


class FunGames(commands.Cog, name="Fun games"):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.playing = set()
        self.rounds = {}  # channel: the blacktea round being played there
        self.pause = 2.5

    # Daily word

    def private_board(self, guesses, finished, day):
        answer = answer_for(day)
        won = bool(guesses) and guesses[-1] == answer
        text = board(guesses, answer, letters=True) or "Guess the five-letter word. You have six tries."
        embed = card(f"Daily word {day_number(day)}", text,
                     colour=theme.SUCCESS if won else theme.WARNING if finished else theme.COMMUNITY)
        if finished:
            field(embed, "The word", f"**{answer.upper()}**")
            embed.set_footer(text="Come back tomorrow for a new one")
        else:
            if missing := unused(guesses, answer):
                field(embed, "Not in the word", missing)
            embed.set_footer(text="🟩 right place · 🟨 wrong place · ⬛ not in the word")
        return embed

    async def announce(self, channel, user, guesses, day):
        answer = answer_for(day)
        won = guesses[-1] == answer
        _, _, streak, _ = await asyncio.to_thread(read_stats, self.root, user.id, day)
        score = f"{len(guesses)}/{TRIES}" if won else f"X/{TRIES}"
        embed = card(f"Daily word {day_number(day)} · {score}", f"**{safe(user.display_name, 60)}**\n"
                     + board(guesses, answer, letters=False), colour=theme.SUCCESS if won else theme.NEUTRAL)
        if streak > 1:
            embed.set_footer(text=f"🔥 {streak} days in a row")
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass  # The player has already seen their result.

    @commands.group(invoke_without_command=True, case_insensitive=True, aliases=["dailyword"])
    @commands.guild_only()
    @commands.cooldown(2, 10, commands.BucketType.user)
    async def wordle(self, ctx):
        """Guess the daily five-letter word. Only you can see your guesses."""
        day = today()
        ends = datetime.combine(day + timedelta(days=1), datetime.min.time(), timezone.utc)
        embed = card(f"Daily word {day_number(day)}", "One word a day, the same for everyone. Six tries, and only you can "
                     "see your guesses.", colour=theme.COMMUNITY)
        field(embed, "Next word", f"<t:{int(ends.timestamp())}:R>")
        field(embed, "More", f"`{ctx.clean_prefix}wordle stats` · `{ctx.clean_prefix}wordle top`")
        view = OpenGame(self)
        view.message = await ctx.send(embed=embed, view=view)

    @wordle.command(name="stats")
    @commands.guild_only()
    async def wordle_stats(self, ctx):
        """See your wins and streaks."""
        played, wins, streak, best = await asyncio.to_thread(read_stats, self.root, ctx.author.id, today())
        embed = card(f"{safe(ctx.author.display_name, 80)}'s daily words", None if played else "No games finished yet.",
                     colour=theme.COMMUNITY)
        if played:
            field(embed, "Won", f"{wins:,} of {played:,} ({wins / played:.0%})")
            field(embed, "Streak", f"{streak:,}")
            field(embed, "Best streak", f"{best:,}")
        await ctx.send(embed=embed)

    @wordle.command(name="top", aliases=["leaderboard"])
    @commands.guild_only()
    async def wordle_top(self, ctx):
        """See who's won the most in this server."""
        rows = [(ctx.guild.get_member(member), wins, guesses)
                for member, wins, guesses in await asyncio.to_thread(server_wins, self.root, ctx.guild.id)]
        text = "\n".join(f"`{n:>2}.` **{safe(member.display_name, 40)}** · {wins:,} win{'s' * (wins != 1)} · "
                         f"{guesses / wins:.1f} guesses on average"
                         for n, (member, wins, guesses) in enumerate([row for row in rows if row[0]][:10], 1))
        await ctx.send(embed=card("Daily word leaders", text or "Nobody has won one here yet.", colour=theme.COMMUNITY))

    # Guess the colour

    @commands.command(aliases=["guessthecolour", "guessthecolor"])
    @commands.guild_only()
    @commands.cooldown(2, 15, commands.BucketType.user)
    async def gtc(self, ctx):
        """Guess which colour matches a hex code. First right answer wins."""
        from utilities.fun_images import swatches

        colours, answer = make_colours(), random.randrange(4)
        output = await asyncio.to_thread(swatches, colours)
        embed = card(f"Which one is #{colours[answer]:06X}?", f"You have {COLOUR_SECONDS} seconds and one try each.",
                     colour=theme.COMMUNITY)
        embed.set_image(url="attachment://colours.png")
        view = ColourGame(answer)
        view.message = await ctx.send(embed=embed, view=view, file=discord.File(output, "colours.png"))

    # Russian roulette

    @commands.group(invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def russianroulette(self, ctx):
        """Join in, and the loser is timed out for a minute. Off until staff turn it on."""
        p = ctx.clean_prefix
        if not self.bot.community.config(ctx.guild.id).get("russianroulette"):
            raise BriefUsageError(f"This game is off here. Someone with Manage Server can use `{p}russianroulette on`.")
        if not ctx.guild.me.guild_permissions.moderate_members:
            raise BriefUsageError("Actualic needs the Time out members permission for this game.")
        if ctx.channel.id in self.playing:
            raise BriefUsageError("A game is already running in this channel.")
        self.playing.add(ctx.channel.id)
        try:
            lobby = Lobby(ctx.author)
            message = await ctx.send(embed=lobby.embed(), view=lobby)
            await lobby.wait()
            await message.edit(view=None)
            if len(lobby.players) < 2:
                await ctx.send(embed=card("Game cancelled", "Nobody else joined.", colour=theme.NEUTRAL))
                return
            await self.pull(ctx, lobby.players)
        finally:
            self.playing.discard(ctx.channel.id)

    async def pull(self, ctx, players):
        order = random.sample(players, len(players))
        loser = random.choice(order)
        lines, message = [], None
        for player in order:
            hit = player.id == loser.id
            lines.append(f"**{safe(player.display_name, 60)}** pulls the trigger... " + ("💥 **BANG!**" if hit else "*click*"))
            embed = card("Russian roulette", "\n".join(lines), colour=theme.ERROR if hit else theme.WARNING)
            if hit:
                field(embed, "Result", await self.time_out(ctx.guild, loser), inline=False)
            if message is None:
                message = await ctx.send(embed=embed)
            else:
                await message.edit(embed=embed)
            if hit:
                return
            await asyncio.sleep(self.pause)

    async def time_out(self, guild, loser):
        """A minute's timeout, or the reason it couldn't happen. An existing timeout is never shortened."""
        name = safe(loser.display_name, 60)
        member = guild.get_member(loser.id)
        if member is None:
            return f"{name} left before the timeout."
        if member.is_timed_out():
            return f"{name} is already timed out."
        if member.id == guild.owner_id or has_permission(member, "administrator") or member.top_role >= guild.me.top_role:
            return f"{name} can't be timed out, so they got away with it."
        try:
            await member.timeout(timedelta(minutes=1), reason="Lost Russian roulette")
        except discord.HTTPException:
            return f"Actualic couldn't time out {name}, so they got away with it."
        return f"{name} is timed out for 1 minute."

    # Blacktea

    @commands.Cog.listener()
    async def on_message(self, message):
        tea = self.rounds.get(message.channel.id)
        if tea is None or message.author.bot:
            return
        if mark := tea.answer(message.author.id, message.content):
            try:
                await message.add_reaction(mark)
            except discord.HTTPException:
                pass  # The word still counts.

    @commands.command(aliases=["greentea"])
    @commands.guild_only()
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def blacktea(self, ctx):
        """Type a word with the three letters before time runs out. Last one standing wins."""
        if ctx.channel.id in self.playing:
            raise BriefUsageError("A game is already running in this channel.")
        self.playing.add(ctx.channel.id)
        try:
            lobby = TeaLobby(ctx.author)
            message = await ctx.send(embed=lobby.embed(), view=lobby)
            await asyncio.to_thread(word_list)
            await lobby.wait()
            await message.edit(view=None)
            if len(lobby.players) < 2:
                await ctx.send(embed=card("Game cancelled", "Nobody else joined.", colour=theme.NEUTRAL))
                return
            await self.pour(ctx, lobby.players)
        finally:
            self.rounds.pop(ctx.channel.id, None)
            self.playing.discard(ctx.channel.id)

    async def pour(self, ctx, players):
        used, seen, number, silent = set(), set(), 0, 0
        while len(players) > 1:
            letters = await asyncio.to_thread(pick_letters, seen)
            seen.add(letters)
            seconds = max(TEA_FASTEST, TEA_SECONDS - number)
            number += 1
            tea = self.rounds[ctx.channel.id] = TeaRound(letters, players, used)
            embed = card(f"Round {number} · {letters.upper()}", f"Type a word with **{letters.upper()}** in it. "
                         f"You have **{seconds} seconds**.", colour=theme.COMMUNITY)
            embed.set_footer(text=f"{len(players)} players left · Each word works once")
            await ctx.send(embed=embed)
            try:
                await asyncio.wait_for(tea.finished.wait(), seconds)
            except TimeoutError:
                pass
            self.rounds.pop(ctx.channel.id, None)
            if not tea.safe:
                silent += 1
                if silent == 2:
                    await ctx.send(embed=card("Nobody wins", "Two rounds went by without a word.", colour=theme.NEUTRAL))
                    return
                await ctx.send(embed=card("Nobody got one", "Everyone stays in. Here's another.", colour=theme.WARNING))
                continue
            silent = 0
            out = [player for player in players if player.id not in tea.safe]
            players = [player for player in players if player.id in tea.safe]
            if out and len(players) > 1:
                await ctx.send(embed=card("Out of tea", "\n".join(f"☕ {safe(player.display_name, 60)}" for player in out),
                                          colour=theme.ERROR))
        await ctx.send(embed=card("Blacktea", f"🏆 **{safe(players[0].display_name, 60)}** wins after {number} "
                                  f"round{'s' * (number != 1)}!", colour=theme.SUCCESS))

    async def switch(self, ctx, on):
        await asyncio.to_thread(self.bot.community.change, ctx.guild.id, russianroulette=on)
        await ctx.send(embed=card("Russian roulette", "The game is on. Only people who join can be timed out, for 1 minute."
                                  if on else "The game is off.", colour=theme.SUCCESS if on else theme.NEUTRAL))

    @russianroulette.command(name="on")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def roulette_on(self, ctx):
        """Allow the game in this server."""
        await self.switch(ctx, True)

    @russianroulette.command(name="off")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def roulette_off(self, ctx):
        """Stop the game being used in this server."""
        await self.switch(ctx, False)


MODULE = Module(
    name="fun-games",
    optional=True,
    title="Fun games",
    summary="A daily word with streaks, guess the colour, russian roulette and blacktea.",
    category="Fun",
    cogs=(lambda ctx: FunGames(ctx.bot, ctx.runtime),),
    files=("utilities/fun_games.py",),
    forget_member=forget_member,
    forget_guild=forget_guild,
    configurable=False,
)
