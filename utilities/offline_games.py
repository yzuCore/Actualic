import asyncio
import random

import discord
from discord.ext import commands

from core.command_input import MemberReference
from core.command_ui import UsageError, card
from core.theme import COMMUNITY
from core import application_emojis

QUESTIONS = {
    "wouldyourather": [
        ("Would you rather explore the ocean or space?", ("Ocean", "Space"), None),
        (
            "Would you rather speak every language or play every instrument?",
            ("Languages", "Instruments"),
            None,
        ),
    ],
    "riddle": [
        ("What gets wetter as it dries?", ("A towel", "The sun", "A door"), 0),
        ("What has keys but opens no locks?", ("A clock", "A piano", "A kite"), 1),
    ],
    "quiz": [
        ("Which planet has the Great Red Spot?", ("Mars", "Jupiter", "Venus"), 1),
        (
            "What is the largest bone in the human body?",
            ("Femur", "Humerus", "Tibia"),
            0,
        ),
    ],
    "musicguess": [
        (
            "Which instrument has a bridge, pegs and a bow?",
            ("Trumpet", "Violin", "Piano"),
            1,
        ),
        (
            "Which term means gradually becoming louder?",
            ("Legato", "Pianissimo", "Crescendo"),
            2,
        ),
    ],
    "scramble": [
        ("Unscramble **NGAROE**.", ("Orange", "Organ", "Onager"), 0),
        ("Unscramble **KYBAER**.", ("Baker", "Bakery", "Break"), 1),
    ],
}


PRIZES = {"higherlower": 10, "hangman": 40, "memory": 40, "rps": 25, "tictactoe": 40, "connectfour": 40}
WORDS = ("planet", "guitar", "basket", "cloud", "orchard", "lantern", "harbour",
         "compass", "thunder", "avocado", "notebook", "penguin", "diamond", "balloon",
         "library", "blanket", "pancake", "whisper", "volcano", "mountain", "cactus",
         "telescope", "keyboard", "rainbow", "jasmine", "sapphire", "umbrella", "sculpture",
         "sandwich", "bicycle", "hedgehog", "marigold", "waterfall", "puzzle", "snowflake")

for name, questions in {
    "wouldyourather": (
        ("Would you rather live above a bakery or next to a library?", ("Bakery", "Library"), None),
        ("Would you rather always find a seat or always skip the queue?", ("Find a seat", "Skip the queue"), None),
        ("Would you rather have a garden on your roof or a cinema in your basement?", ("Roof garden", "Basement cinema"), None),
        ("Would you rather take a long train journey or a road trip with friends?", ("Train", "Road trip"), None),
        ("Would you rather be able to breathe underwater or glide through the air?", ("Breathe underwater", "Glide"), None),
        ("Would you rather have perfect directions or perfect timing?", ("Directions", "Timing"), None),
        ("Would you rather explore a castle or an abandoned theme park?", ("Castle", "Theme park"), None),
        ("Would you rather always have fresh bread or fresh fruit?", ("Bread", "Fruit"), None),
        ("Would you rather spend a week in a mountain cabin or at the beach?", ("Cabin", "Beach"), None),
        ("Would you rather host a game night or a film night?", ("Games", "Films"), None),
    ),
    "riddle": (
        ("What has a neck and no head?", ("A bottle", "A shoe", "A window"), 0),
        ("What has many teeth but never bites?", ("A comb", "A spoon", "A bag"), 0),
        ("I have one eye and cannot see. What am I?", ("A knot", "A needle", "A glove"), 1),
        ("What can fill a room without taking up space?", ("A blanket", "A table", "Light"), 2),
        ("What has cities and roads but no people or cars?", ("A map", "A station", "A window"), 0),
        ("What goes up and down while staying in the same place?", ("A bird", "A staircase", "A lift"), 1),
        ("What has four wheels and flies?", ("A bus", "A rubbish truck", "A cart"), 1),
        ("What has a face and hands but no arms?", ("A mirror", "A clock", "A statue"), 1),
        ("What comes down but never goes back up in the same form?", ("Fog", "A balloon", "Rain"), 2),
        ("What has a ring but no finger?", ("A doorbell", "A shoe", "A necklace"), 0),
    ),
    "quiz": (
        ("Which ocean is the largest?", ("Atlantic", "Indian", "Pacific"), 2),
        ("Which element has the symbol Fe?", ("Fluorine", "Iron", "Francium"), 1),
        ("How many sides does a dodecagon have?", ("Ten", "Twelve", "Twenty"), 1),
        ("Which country has Wellington as its capital?", ("Australia", "New Zealand", "Fiji"), 1),
        ("Which organ pumps blood around the body?", ("Liver", "Heart", "Lungs"), 1),
        ("Which planet has the shortest year?", ("Mercury", "Earth", "Neptune"), 0),
        ("Which language gave us the word karaoke?", ("Korean", "Japanese", "Italian"), 1),
        ("What is the name for a group of stars forming a recognised pattern?", ("A comet", "A constellation", "A crater"), 1),
        ("What is the smallest prime number?", ("Zero", "One", "Two"), 2),
        ("Which unit measures electrical resistance?", ("Watt", "Ohm", "Volt"), 1),
    ),
    "musicguess": (
        ("Who released the album **Thriller**?", ("Prince", "Michael Jackson", "Stevie Wonder"), 1),
        ("Which artist recorded **Rolling in the Deep**?", ("Adele", "Florence + the Machine", "Beyoncé"), 0),
        ("Which Daft Punk album includes **Get Lucky**?", ("Discovery", "Human After All", "Random Access Memories"), 2),
        ("Who recorded **Mr. Brightside**?", ("The Killers", "The Strokes", "The White Stripes"), 0),
        ("Who released the album **Purple Rain**?", ("Michael Jackson", "Prince and the Revolution", "George Michael"), 1),
        ("Which artist released **bad guy**?", ("Lorde", "Billie Eilish", "Clairo"), 1),
        ("Which band recorded **Dreams** on the album **Rumours**?", ("Fleetwood Mac", "The Eagles", "ABBA"), 0),
        ("Who released **good kid, m.A.A.d city**?", ("J. Cole", "Nas", "Kendrick Lamar"), 2),
    ),
}.items():
    QUESTIONS[name].extend(questions)


def round_question(kind):
    if kind == "higherlower":
        first, second = random.sample(range(1, 14), 2)
        return (
            f"The first card is **{first}**. What is the hidden card?",
            ("Higher", "Lower"),
            int(second < first),
            f"The hidden card was **{second}**.",
        )
    if kind == "scramble":
        word, *others = random.sample(WORDS, 3)
        for _ in range(12):
            mixed = "".join(random.sample(word, len(word)))
            if mixed != word and mixed not in WORDS:
                break
        else:
            mixed = word[1:] + word[0]
        choices = [word, *others]
        random.shuffle(choices)
        return f"Unscramble **{mixed.upper()}**.", tuple(value.title() for value in choices), choices.index(word), ""
    prompt, choices, answer = random.choice(QUESTIONS[kind])
    order = random.sample(range(len(choices)), len(choices))
    return prompt, tuple(choices[i] for i in order), order.index(answer) if answer is not None else None, ""


class Game(discord.ui.View):
    def __init__(self, kind, players):
        super().__init__(timeout=100)
        self.kind = kind
        self.players = players
        self.message = None
        self.lock = asyncio.Lock()
        self.generation = 0
        self.reset()

    def add_control(self, label, value, *, row=None, disabled=False):
        emoji = application_emojis.icon("music_repeat") if value == "replay" else None
        button = discord.ui.Button(label=label, row=row, disabled=disabled, emoji=emoji,
                                   style=discord.ButtonStyle.primary if value in {"accept", "replay"} else discord.ButtonStyle.secondary)
        generation = self.generation

        async def clicked(interaction):
            await self.choose(interaction, value, generation)

        button.callback = clicked
        self.add_item(button)

    def reset(self):
        self.generation += 1
        self.clear_items()
        self.moves = {}
        self.done = False
        self.turn = 0
        self.winner = None
        self.board = [""] * (42 if self.kind == "connectfour" else 9)
        if len(self.players) == 2:
            self.state = "invite"
            self.description = (
                f"{self.players[1].mention}, accept to start."
            )
            self.add_control("Accept", "accept")
            self.add_control("Decline", "decline")
        else:
            self.state = "playing"
            if self.kind == "hangman":
                self.word = random.choice(WORDS)
                self.guesses = set()
                self.render_hangman()
            elif self.kind == "memory":
                self.memory = random.sample(list("AABBCCDDEEFF"), 12)
                self.found = set()
                self.picked = []
                self.turns = 0
                self.render_memory()
            else:
                self.description, choices, self.answer, self.reveal = round_question(
                    self.kind
                )
                self.options = choices
                for index, label in enumerate(choices):
                    self.add_control(label, index)

    def render_hangman(self):
        self.generation += 1
        self.clear_items()
        self.description = " ".join(
            letter if letter in self.guesses else "▱" for letter in self.word
        )
        misses = len(self.guesses - set(self.word))
        self.description += f"\n{6 - misses} misses left."
        if misses:
            self.description += "\nMissed letters: " + ", ".join(sorted(self.guesses - set(self.word))).upper()
        won = set(self.word) <= self.guesses
        if won or misses >= 6:
            self.finish(f"{'You got it!' if won else 'Out of guesses.'} The word was **{self.word}**.", 0 if won else None)
            return
        for letters in ("abcdefghijklm", "nopqrstuvwxyz"):
            options = [
                discord.SelectOption(label=letter.upper(), value=letter)
                for letter in letters
                if letter not in self.guesses
            ]
            if options:
                select = discord.ui.Select(
                    placeholder=f"Guess {letters[0].upper()}–{letters[-1].upper()}",
                    options=options,
                )

                async def selected(interaction, control=select, generation=self.generation):
                    await self.choose(interaction, control.values[0], generation)

                select.callback = selected
                self.add_item(select)

    def render_memory(self):
        self.generation += 1
        self.clear_items()
        self.description = f"Find the matching pairs. **{len(self.found) // 2}/6** found in **{self.turns}** tries."
        for index, letter in enumerate(self.memory):
            revealed = index in self.found or index in self.picked
            self.add_control(letter if revealed else str(index + 1), index,
                             row=index // 4, disabled=index in self.found or index in self.picked and len(self.picked) == 1)

    def finish(self, result, winner=None):
        self.winner = winner
        self.generation += 1
        self.done = True
        self.description += "\n\n" + result
        self.clear_items()
        self.add_control("Play again", "replay")

    def embed(self):
        titles = {
            "wouldyourather": "Would you rather?",
            "higherlower": "Higher or lower?",
            "musicguess": "Music guessing game",
            "rps": "Rock Paper Scissors",
            "tictactoe": "Tic-Tac-Toe",
            "connectfour": "Connect Four",
            "scramble": "Word scramble",
        }
        return card(
            titles.get(self.kind, self.kind.title()), self.description, colour=COMMUNITY
        )

    def render_board(self):
        self.clear_items()
        if self.kind == "tictactoe":
            for index, value in enumerate(self.board):
                self.add_control(
                    value or "·", index, row=index // 3, disabled=bool(value)
                )
        else:
            for column in range(7):
                self.add_control(
                    str(column + 1),
                    column,
                    row=column // 5,
                    disabled=bool(self.board[column]),
                )
        width = 3 if self.kind == "tictactoe" else 7
        rows = (
            " ".join(value or "·" for value in self.board[i : i + width])
            for i in range(0, len(self.board), width)
        )
        self.description = "```\n" + "\n".join(rows) + "\n```"

    def board_move(self, player, value):
        if player != self.turn:
            return "Wait for your turn."
        width = 3 if self.kind == "tictactoe" else 7
        height, goal = (3, 3) if width == 3 else (6, 4)
        positions = (
            [value]
            if width == 3
            else [row * width + value for row in reversed(range(height))]
        )
        index = next((index for index in positions if not self.board[index]), None)
        if index is None:
            return "That space is full."
        mark = self.board[index] = ("X", "O")[player]
        self.render_board()
        y, x = divmod(index, width)
        for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
            count = 1
            for direction in (-1, 1):
                for step in range(1, goal):
                    a, b = y + dy * direction * step, x + dx * direction * step
                    if not (
                        0 <= a < height
                        and 0 <= b < width
                        and self.board[a * width + b] == mark
                    ):
                        break
                    count += 1
            if count >= goal:
                self.finish(f"{mark} wins.", player)
                return
        if all(self.board):
            self.finish("Draw.")
        else:
            self.turn = 1 - self.turn
            self.description += f"\n{('X', 'O')[self.turn]} to move."

    async def choose(self, interaction, value, generation=None):
        ids = [member.id for member in self.players]
        if interaction.user.id not in ids:
            await interaction.response.send_message(
                "This game belongs to its players.", ephemeral=True
            )
            return
        await interaction.response.defer()
        async with self.lock:
            if self.is_finished() or (
                generation is not None and generation != self.generation
            ):
                await interaction.followup.send("That control expired. Use the current game card.", ephemeral=True)
                return
            player = ids.index(interaction.user.id)
            error = None
            if value == "replay" and self.done:
                if player != 0:
                    error = "The host can start another round."
                else:
                    self.reset()
            elif self.done:
                error = "This round has ended."
            elif self.state == "invite":
                if player != 1 or value not in {"accept", "decline"}:
                    error = "Only the invited player can answer."
                elif value == "decline":
                    self.finish("Invitation declined.")
                else:
                    self.state = "playing"
                    self.clear_items()
                    if self.kind == "rps":
                        self.description = (
                            "Choose a move. It stays hidden until both players choose."
                        )
                        for move in ("Rock", "Paper", "Scissors"):
                            self.add_control(move, move)
                    else:
                        self.render_board()
                        self.description += "\nX to move."
            elif self.kind == "rps" and value in {"Rock", "Paper", "Scissors"}:
                if player in self.moves:
                    error = "Your move is already locked."
                else:
                    self.moves[player] = value
                    if len(self.moves) == 2:
                        first, second = self.moves[0], self.moves[1]
                        wins = {
                            "Rock": "Scissors",
                            "Paper": "Rock",
                            "Scissors": "Paper",
                        }
                        result = (
                            "Draw."
                            if first == second
                            else (
                                "Host wins." if wins[first] == second else "Guest wins."
                            )
                        )
                        self.finish(f"{first} vs {second} · {result}", None if first == second else 0 if wins[first] == second else 1)
                    else:
                        error = "Move locked."
            elif self.kind in {"tictactoe", "connectfour"} and isinstance(value, int):
                error = self.board_move(player, value)
            elif self.kind == "hangman" and isinstance(value, str) and len(value) == 1:
                self.guesses.add(value)
                self.render_hangman()
            elif self.kind == "memory" and type(value) is int and 0 <= value < len(self.memory):
                if len(self.picked) == 2:
                    self.picked.clear()
                if value in self.found or value in self.picked:
                    await interaction.followup.send("Choose another tile.", ephemeral=True)
                    return
                self.picked.append(value)
                if len(self.picked) == 2:
                    self.turns += 1
                    first, second = self.picked
                    if self.memory[first] == self.memory[second]:
                        self.found.update(self.picked)
                        self.picked.clear()
                self.render_memory()
                if len(self.found) == len(self.memory):
                    self.finish(f"All six pairs found in **{self.turns}** tries.", 0)
            elif self.kind in (QUESTIONS.keys() | {"higherlower"}) and isinstance(
                value, int
            ):
                if not 0 <= value < len(self.options):
                    return
                if self.answer is None:
                    result = f"You picked **{self.options[value]}**."
                elif value == self.answer:
                    result = f"Correct! **{self.options[value]}**."
                else:
                    result = f"You picked **{self.options[value]}**. The answer was **{self.options[self.answer]}**."
                self.finish(result + (" " + self.reveal if self.reveal else ""), 0 if value == self.answer else None)
            else:
                error = "That control belongs to an earlier round."
            if error:
                await interaction.followup.send(error, ephemeral=True)
            else:
                if self.winner is not None:
                    from community.economy import game_won

                    winner, self.winner = self.players[self.winner], None
                    self.description += await game_won(interaction.client, interaction.guild, winner, PRIZES.get(self.kind, 15))
                await interaction.edit_original_response(embed=self.embed(), view=self)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


class OfflineGames(commands.Cog):
    async def start(self, ctx, kind, opponent=None):
        if opponent is not None and (opponent.bot or opponent.id == ctx.author.id):
            raise UsageError("Invite another player in this server.")
        game = Game(kind, [ctx.author] if opponent is None else [ctx.author, opponent])
        game.message = await ctx.send(
            embed=game.embed(),
            view=game,
            allowed_mentions=discord.AllowedMentions.none(),
        )


def install_games(bot):
    games = OfflineGames()

    def register(name, label, multiplayer=False):
        if multiplayer:

            async def callback(ctx, opponent: MemberReference):
                await games.start(ctx, name, opponent)

        else:

            async def callback(ctx):
                await games.start(ctx, name)

        callback = commands.cooldown(2, 30, commands.BucketType.user)(callback)
        callback = commands.guild_only()(callback) if multiplayer else callback
        bot.add_command(commands.Command(callback, name=name, help=label))

    for name in (
        *QUESTIONS,
        "higherlower",
        "hangman",
        "memory",
        "rps",
        "tictactoe",
        "connectfour",
    ):
        register(name, f"Play {name}.", name in {"rps", "tictactoe", "connectfour"})
