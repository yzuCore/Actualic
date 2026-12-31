import asyncio
import random
import re
from decimal import Context, Decimal, DivisionByZero, InvalidOperation, Overflow, localcontext
from functools import lru_cache

import discord
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFont

from core.command_input import MemberReference
from core.command_ui import BriefUsageError, OwnedView, UsageError, card
from core.theme import COMMUNITY
from core import application_emojis
from lastfm.wrapped_card import font
from utilities.fun_images import finish

PIXELS = ImageFont.load_default_imagefont()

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


LONGEST_SUM = 60
NUMBER = r"[0-9]+\.?[0-9]*(?:E[+−][0-9]+)?|\.[0-9]+"
KEYPAD = (("AC", "DEL", "%", "÷"), ("7", "8", "9", "×"), ("4", "5", "6", "−"), ("1", "2", "3", "+"), ("±", "0", ".", "="))
SIGNS = str.maketrans({"*": "×", "x": "×", "X": "×", "/": "÷", "-": "−", "–": "−"})
EXACT = Context(prec=28, Emax=99, Emin=-99, traps=[DivisionByZero, InvalidOperation, Overflow])


def calculate(text):
    text = re.sub(r"[\s,]", "", text).translate(SIGNS)
    tokens = re.findall(rf"{NUMBER}|[+−×÷%()]", text)
    if not tokens or len(text) > LONGEST_SUM or "".join(tokens) != text:
        raise ValueError
    at = 0

    def peek():
        return tokens[at] if at < len(tokens) else ""

    def take():
        nonlocal at
        at += 1
        return tokens[at - 1]

    def single():
        if peek() == "−":
            take()
            value, percent = single()
            return -value, percent
        if peek() == "(":
            take()
            value = total()
            if peek() != ")":
                raise ValueError
            take()
        elif peek()[:1] in tuple("0123456789."):
            value = Decimal(take().replace("−", "-"))
        else:
            raise ValueError
        percent = False
        while peek() == "%":
            take()
            value, percent = value / 100, True
        return value, percent

    def product():
        value, percent = single()
        while peek() in ("×", "÷", "("):
            sign = take() if peek() != "(" else "×"
            other, _ = single()
            value, percent = value * other if sign == "×" else value / other, False
        return value, percent

    def total():
        value, _ = product()
        while peek() in ("+", "−"):
            sign = take()
            other, percent = product()
            if percent:
                other *= value
            value = value + other if sign == "+" else value - other
        return value

    with localcontext(EXACT):
        answer = total()
    if at != len(tokens):
        raise ValueError
    return answer


def readable(value):
    if not value:
        return "0"
    if not Decimal("1E-9") <= abs(value) < Decimal("1E12"):
        digits, _, power = f"{value:.6E}".partition("E")
        return f"{digits.rstrip('0').rstrip('.')}E{power}".replace("-", "−")
    places = 11 - max(0, value.adjusted())
    text = f"{round(value, places):f}"
    return (text.rstrip("0").rstrip(".") if "." in text else text).replace("-", "−")


class Calculator:
    def __init__(self, text=""):
        self.sum, self.answer, self.done, self.pressed = "", None, False, ""
        if text:
            calculate(text)
            self.sum = re.sub(r"[\s,]", "", text).translate(SIGNS)
            self.press("=")
            self.pressed = ""

    def last_number(self):
        found = re.search(rf"(?:{NUMBER})$", self.sum)
        return found[0] if found else ""

    def press(self, key):
        self.pressed = key
        if key == "AC":
            self.sum, self.answer, self.done = "", None, False
        elif key == "=":
            if self.sum and not self.done:
                self.done = True
                try:
                    self.answer = readable(calculate(self.sum))
                except (ValueError, ArithmeticError):
                    self.answer = "Error"
        elif key == "DEL":
            self.sum, self.done = "" if self.done else self.sum[:-1], False
        elif key in "0123456789.":
            self.digit(key)
        else:
            self.sign(key)

    def digit(self, key):
        if self.done:
            self.sum, self.done = "", False
        number = self.last_number()
        if key == ".":
            if "." in number or "E" in number or self.sum.endswith(("%", ")")):
                return
            key = "." if number else "0."
        elif self.sum.endswith(("%", ")")):
            return
        elif number == "0":
            self.sum = self.sum[:-1]
        if len(number) < 12 and len(self.sum) < LONGEST_SUM - 20:
            self.sum += key

    def sign(self, key):
        if self.done:
            self.sum, self.done = "" if self.answer == "Error" else self.answer, False
        ready = self.sum[-1:] in tuple("0123456789.%)")
        if key == "±":
            before, minus, number = re.fullmatch(rf"(.*?[+−×÷(]|)(−?)((?:{NUMBER})?%*)", self.sum).groups()
            if not before.strip("−") and before:
                before, minus = "", "−"
            if number:
                self.sum = before + ("" if minus else "−") + number
        elif key == "%":
            self.sum += "%" if ready else ""
        elif len(self.sum) < LONGEST_SUM - 20:
            if not ready:
                self.sum = self.sum.rstrip("+−×÷") or ("" if key == "−" else "0")
            self.sum += key

    def screen(self):
        if self.done:
            return f"{self.sum}=", self.answer, self.pressed
        return self.sum, self.last_number() or "0", self.pressed

    def words(self):
        small, big, _ = self.screen()
        return f"A calculator showing {small + ' ' if self.done else ''}{big}"


def text_in(draw, box, text, size, fill, bold=True):
    draw.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), text, font=font(size, bold), fill=fill, anchor="mm")


def lifted(draw, box, radius, colour, edge, depth):
    left, top, right, bottom = box
    draw.rounded_rectangle((left, top + 9, right, bottom + 9), radius, fill=(12, 12, 15))
    draw.rounded_rectangle((left, top + 6, right, bottom + 6), radius, fill=edge)
    draw.rounded_rectangle((left, top + depth, right, bottom + depth), radius, fill=colour)


SEGMENTS = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd", "6": "afgedc", "7": "abc",
            "8": "abcdefg", "9": "abcdfg", "−": "g", "E": "afged", "r": "eg", "o": "gcde", "+": "g"}


def segment(draw, x, y, wide, tall, letter, colour):
    thick, half = 9, tall / 2
    lean = lambda px, py: (x + px + (tall - py) * 0.07, y + py)  # noqa: E731
    flat = lambda py: [lean(*point) for point in (  # noqa: E731
        (4, py), (10, py - thick / 2), (wide - 10, py - thick / 2), (wide - 4, py), (wide - 10, py + thick / 2), (10, py + thick / 2))]
    upright = lambda px, top, end: [lean(*point) for point in (  # noqa: E731
        (px, top + 4), (px + thick / 2, top + 10), (px + thick / 2, end - 10), (px, end - 4), (px - thick / 2, end - 10), (px - thick / 2, top + 10))]
    shapes = {"a": flat(0), "g": flat(half), "d": flat(tall), "f": upright(0, 0, half), "b": upright(wide, 0, half),
              "e": upright(0, half, tall), "c": upright(wide, half, tall)}
    for name in SEGMENTS.get(letter, ""):
        draw.polygon(shapes[name], fill=colour)


def key_box(row, column):
    left, top = 52 + column * 218, 480 + row * 158
    return left, top, left + 190, top + 126


@lru_cache(maxsize=24)
def calculator_case(pressed):
    image = Image.new("RGBA", (944, 1300), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((6, 14, 938, 1294), 70, fill=(16, 16, 20))
    draw.rounded_rectangle((6, 6, 938, 1280), 70, fill=(58, 59, 68))
    draw.rounded_rectangle((14, 12, 930, 1272), 64, fill=(43, 44, 52))
    draw.text((56, 50), "ACTUALIC", font=font(46, True), fill=(232, 232, 238))
    draw.text((56, 106), "SOLAR · 12 DIGITS", font=font(24), fill=(160, 161, 172))
    draw.rounded_rectangle((560, 46, 888, 136), 10, fill=(20, 14, 18))
    for cell in range(4):
        left = 568 + cell * 79
        draw.rectangle((left, 54, left + 74, 128), fill=(62, 34, 38))
        for line in range(1, 5):
            draw.line((left + line * 15, 54, left + line * 15, 128), fill=(82, 50, 52), width=2)
    draw.rounded_rectangle((40, 166, 904, 436), 30, fill=(22, 22, 27))
    draw.rounded_rectangle((62, 188, 882, 414), 14, fill=(190, 203, 178))
    draw.rectangle((62, 200, 882, 208), fill=(172, 186, 161))
    for row, keys in enumerate(KEYPAD):
        for column, key in enumerate(keys):
            colour, edge, ink = (92, 94, 107), (62, 63, 73), (255, 255, 255)
            if key in ("AC", "DEL"):
                colour, edge = (226, 92, 74), (156, 54, 42)
            elif key == "=":
                colour, edge = (157, 63, 253), (104, 34, 178)
            elif key in "÷×−+%±":
                colour, edge, ink = (206, 208, 218), (146, 148, 160), (36, 37, 44)
            depth = 6 if key == pressed else 0
            if depth:
                colour = tuple(round(part * 0.82) for part in colour)
            box = key_box(row, column)
            lifted(draw, box, 26, colour, edge, depth)
            text_in(draw, (box[0], box[1] + depth, box[2], box[3] + depth), key, 46 if len(key) > 1 else 68, ink)
    return image


def draw_calculator(small, big, pressed):
    image = calculator_case(pressed).copy()
    draw, ink = ImageDraw.Draw(image), (28, 34, 26)
    small = small if len(small) <= 34 else "…" + small[-33:]
    draw.text((862, 214), small, font=font(36), fill=(66, 76, 60), anchor="ra")
    x = 852
    for letter in reversed(big):
        if letter == ".":
            draw.ellipse((x - 1, 378, x + 11, 390), fill=ink)
            continue
        x -= 57
        if letter == "+":
            draw.rectangle((x + 16, 308, x + 25, 346), fill=ink)
        segment(draw, x, 284, 38, 96, letter, ink)
    return finish(image.resize((472, 650), Image.Resampling.LANCZOS))


GREENS = (155, 188, 15, 139, 172, 15, 48, 98, 48, 15, 56, 15)
LIGHT, PALE, DARK, BLACK = range(4)
WAYS = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def pixel_text(draw, x, y, text, shade=BLACK):
    draw.text((x, y), text, font=PIXELS, fill=shade)


def middle_text(draw, y, text, shade=BLACK, left=0, right=160):
    pixel_text(draw, (left + right - 6 * len(text)) // 2, y, text, shade)


class Snake:
    title, tip = "SNAKE", "Arrows move · A runs ahead"
    wide, tall = 10, 8

    def __init__(self, rng):
        self.rng, self.body, self.way = rng, [(4, 4), (3, 4), (2, 4)], (1, 0)
        self.score, self.over = 0, ""
        self.place_food()

    def place_food(self):
        free = [(x, y) for x in range(self.wide) for y in range(self.tall) if (x, y) not in self.body]
        self.food = self.rng.choice(free) if free else None
        if not free:
            self.over = "YOU WIN!"

    def blocked(self, way):
        x, y = self.body[0][0] + way[0], self.body[0][1] + way[1]
        return not (0 <= x < self.wide and 0 <= y < self.tall) or (x, y) in self.body[:-1]

    def step(self, way):
        self.way = way
        if self.blocked(way):
            self.over = "GAME OVER"
            return
        self.body.insert(0, (self.body[0][0] + way[0], self.body[0][1] + way[1]))
        if self.body[0] == self.food:
            self.score += 1
            self.place_food()
        else:
            self.body.pop()

    def press(self, key):
        if key == "a":
            score = self.score
            while not self.over and self.score == score and not self.blocked(self.way):
                self.step(self.way)
        elif key in WAYS and WAYS[key] != (-self.way[0], -self.way[1]):
            self.step(WAYS[key])

    def draw(self, draw):
        for x in range(self.wide):
            for y in range(self.tall):
                if (x + y) % 2:
                    draw.rectangle((x * 16, 16 + y * 16, x * 16 + 15, y * 16 + 31), fill=PALE)
        for index, (x, y) in enumerate(self.body):
            left, top = x * 16, 16 + y * 16
            draw.rectangle((left + 1, top + 1, left + 14, top + 14), fill=BLACK if index == 0 else DARK)
            if index == 0:
                for side in (-3, 3):
                    eye = (left + 7 + self.way[0] * 3 + self.way[1] * side, top + 7 + self.way[1] * 3 + self.way[0] * side)
                    draw.rectangle((*eye, eye[0] + 1, eye[1] + 1), fill=LIGHT)
        if self.food:
            left, top = self.food[0] * 16, 16 + self.food[1] * 16
            draw.ellipse((left + 3, top + 4, left + 12, top + 13), fill=BLACK)
            draw.line((left + 8, top + 1, left + 8, top + 4), fill=BLACK)
            draw.point((left + 6, top + 7), fill=LIGHT)


SHAPES = {"I": ("....", "####", "....", "...."), "O": ("##", "##"), "T": (".#.", "###", "..."), "S": (".##", "##.", "..."),
          "Z": ("##.", ".##", "..."), "J": ("#..", "###", "..."), "L": ("..#", "###", "...")}


class Blocks:
    title, tip = "BLOCKS", "Up drops · A and B turn"
    wide, tall = 10, 16

    def __init__(self, rng):
        self.rng, self.bag, self.score, self.lines, self.over = rng, [], 0, 0, ""
        self.well = [[0] * self.wide for _ in range(self.tall)]
        self.next = self.pick()
        self.bring()

    def pick(self):
        if not self.bag:
            self.bag = self.rng.sample(sorted(SHAPES), len(SHAPES))
        return self.bag.pop()

    def bring(self):
        self.kind, self.next = self.next, self.pick()
        self.shape, self.y = SHAPES[self.kind], -1 if self.kind == "I" else 0
        self.x = (self.wide - len(self.shape)) // 2
        if not self.fits(self.shape, self.x, self.y):
            self.over = "GAME OVER"

    @staticmethod
    def cells(shape, x, y):
        return [(x + column, y + row) for row, line in enumerate(shape) for column, mark in enumerate(line) if mark == "#"]

    def fits(self, shape, x, y):
        return all(0 <= cx < self.wide and 0 <= cy < self.tall and not self.well[cy][cx] for cx, cy in self.cells(shape, x, y))

    def lowest(self):
        y = self.y
        while self.fits(self.shape, self.x, y + 1):
            y += 1
        return y

    def land(self):
        for x, y in self.cells(self.shape, self.x, self.y):
            self.well[y][x] = 1
        kept = [row for row in self.well if not all(row)]
        cleared = self.tall - len(kept)
        self.well = [[0] * self.wide for _ in range(cleared)] + kept
        self.lines += cleared
        self.score += (0, 40, 100, 300, 1200)[cleared]
        self.bring()

    def press(self, key):
        if key in ("left", "right"):
            x = self.x + WAYS[key][0]
            self.x = x if self.fits(self.shape, x, self.y) else self.x
        elif key == "down" and self.y != self.lowest():
            self.y += 1
        elif key in ("up", "down"):
            self.y = self.lowest()
            self.land()
        elif key in ("a", "b"):
            turned = tuple("".join(row) for row in (zip(*self.shape[::-1]) if key == "a" else list(zip(*self.shape))[::-1]))
            for nudge in (0, -1, 1, -2, 2):
                if self.fits(turned, self.x + nudge, self.y):
                    self.shape, self.x = turned, self.x + nudge
                    break

    def draw(self, draw):
        def block(x, y, shade=DARK):
            draw.rectangle((x, y, x + 7, y + 7), fill=BLACK)
            draw.rectangle((x + 1, y + 1, x + 6, y + 6), fill=shade)
            draw.point((x + 2, y + 2), fill=LIGHT)

        draw.rectangle((0, 16, 7, 143), fill=PALE)
        draw.rectangle((88, 16, 159, 143), fill=PALE)
        draw.line((7, 16, 7, 143), fill=BLACK)
        draw.line((88, 16, 88, 143), fill=BLACK)
        for y, row in enumerate(self.well):
            for x, full in enumerate(row):
                if full:
                    block(8 + x * 8, 16 + y * 8)
        if not self.over:
            for x, y in self.cells(self.shape, self.x, self.lowest()):
                draw.rectangle((9 + x * 8, 17 + y * 8, 14 + x * 8, 22 + y * 8), outline=PALE)
            for x, y in self.cells(self.shape, self.x, self.y):
                block(8 + x * 8, 16 + y * 8, BLACK)
        middle_text(draw, 24, "NEXT", left=88)
        draw.rectangle((104, 38, 143, 69), fill=LIGHT, outline=BLACK)
        shape = SHAPES[self.next]
        for x, y in self.cells(shape, 0, 0):
            block(124 - len(shape) * 4 + x * 8, (46 if len(shape) < 4 else 42) + y * 8)
        middle_text(draw, 84, "LINES", left=88)
        middle_text(draw, 97, str(self.lines), left=88)


class Merge:
    title, tip = "2048", "Arrows slide the tiles"

    def __init__(self, rng):
        self.rng, self.board, self.score, self.over = rng, [0] * 16, 0, ""
        self.add()
        self.add()

    def add(self):
        free = [place for place, value in enumerate(self.board) if not value]
        if free:
            self.board[self.rng.choice(free)] = 4 if self.rng.random() < 0.1 else 2

    def slid(self, key):
        board, points = [0] * 16, 0
        for line in range(4):
            places = [line * 4 + step if key in ("left", "right") else step * 4 + line for step in range(4)]
            places = places if key in ("left", "up") else places[::-1]
            values, merged = [self.board[place] for place in places if self.board[place]], []
            while values:
                value = values.pop(0)
                if values and values[0] == value:
                    value += values.pop(0)
                    points += value
                merged.append(value)
            for place, value in zip(places, merged):
                board[place] = value
        return board, points

    def press(self, key):
        if key not in WAYS:
            return
        board, points = self.slid(key)
        if board == self.board:
            return
        self.board, self.score = board, self.score + points
        self.add()
        if all(self.slid(way)[0] == self.board for way in WAYS):
            self.over = "GAME OVER"

    def draw(self, draw):
        draw.rectangle((0, 16, 159, 143), fill=DARK)
        for place, value in enumerate(self.board):
            left, top = 17 + place % 4 * 32, 17 + place // 4 * 32
            power = value.bit_length() - 1
            fill = PALE if not value else LIGHT if power < 4 else PALE if power < 7 else BLACK
            draw.rectangle((left, top, left + 29, top + 29), fill=fill, outline=BLACK if value else None)
            if value:
                text = str(value)
                draw.text((left + 15 - 3 * len(text), top + 10), text, font=PIXELS, fill=LIGHT if fill == BLACK else BLACK)


class Raid:
    title, tip = "STAR RAID", "Left and right move · A fires · B waits"
    wide, tall = 10, 8

    def __init__(self, rng):
        self.rng, self.x, self.score, self.lives, self.wave, self.over = rng, 4, 0, 3, 0, ""
        self.next_wave()

    def next_wave(self):
        self.wave += 1
        self.ships = {(x, y) for x in range(1, 7) for y in range(min(2 + self.wave // 3, 3))}
        self.way, self.ticks, self.shots, self.bombs = 1, 0, [], []

    def hits(self):
        for shot in [shot for shot in self.shots if shot in self.ships]:
            self.shots.remove(shot)
            self.ships.discard(shot)
            self.score += 10

    def march(self):
        if any(not 0 <= x + self.way < self.wide for x, _ in self.ships):
            self.way = -self.way
            self.ships = {(x, y + 1) for x, y in self.ships}
        else:
            self.ships = {(x + self.way, y) for x, y in self.ships}

    def press(self, key):
        if key in ("left", "right"):
            self.x = min(max(self.x + WAYS[key][0], 0), self.wide - 1)
        elif key == "a" and len(self.shots) < 3:
            self.shots.append((self.x, self.tall - 1))
        elif key not in ("a", "b"):
            return
        self.ticks += 1
        for _ in range(2):
            self.shots = [(x, y - 1) for x, y in self.shots if y > 0]
            self.hits()
        if self.ticks % 2 == 0 or self.wave > 3:
            self.march()
            self.hits()
        self.bombs = [(x, y + 1) for x, y in self.bombs if y + 1 < self.tall]
        if (self.x, self.tall - 1) in self.bombs:
            self.lives, self.bombs = self.lives - 1, []
        if self.ships and self.rng.random() < min(0.2 + self.wave * 0.05, 0.5):
            column = self.rng.choice(sorted({x for x, _ in self.ships}))
            self.bombs.append((column, max(y for x, y in self.ships if x == column)))
        if not self.lives or any(y >= self.tall - 1 for _, y in self.ships):
            self.over = "GAME OVER"
        elif not self.ships:
            self.next_wave()

    def draw(self, draw):
        draw.rectangle((0, 16, 159, 143), fill=BLACK)
        for star in range(26):
            draw.point((star * 53 % 160, 18 + star * 37 % 124), fill=DARK)
        for x, y in self.ships:
            for row, line in enumerate(("..#....#..", "...#..#...", "..######..", ".##.##.##.", "##########", "#.######.#", "#.#....#.#", "...##.##..")):
                for column, mark in enumerate(line):
                    if mark == "#":
                        draw.point((x * 16 + 3 + column, 19 + y * 16 + row), fill=LIGHT)
        for x, y in self.shots:
            draw.rectangle((x * 16 + 7, 18 + y * 16, x * 16 + 8, 26 + y * 16), fill=LIGHT)
        for x, y in self.bombs:
            draw.rectangle((x * 16 + 6, 20 + y * 16, x * 16 + 9, 25 + y * 16), fill=PALE)
        left = self.x * 16
        draw.polygon([(left + 7, 130), (left + 8, 130), (left + 14, 141), (left + 1, 141)], fill=LIGHT)
        for life in range(self.lives):
            draw.rectangle((2 + life * 6, 139, 5 + life * 6, 142), fill=PALE)


class Mines:
    title, tip = "MINES", "Arrows aim · A digs · B flags"
    wide, tall, mines = 10, 8, 12

    def __init__(self, rng):
        self.rng, self.at, self.hidden, self.open, self.flags = rng, (4, 3), set(), set(), set()
        self.score, self.over = 0, ""

    def around(self, place):
        return [(x, y) for x in range(place[0] - 1, place[0] + 2) for y in range(place[1] - 1, place[1] + 2)
                if (x, y) != place and 0 <= x < self.wide and 0 <= y < self.tall]

    def dig(self, place):
        if place in self.flags or place in self.open:
            return
        if not self.hidden:
            safe = {place, *self.around(place)}
            field = [(x, y) for x in range(self.wide) for y in range(self.tall) if (x, y) not in safe]
            self.hidden = set(self.rng.sample(field, self.mines))
        if place in self.hidden:
            self.over = "BOOM!"
            return
        todo = [place]
        while todo:
            here = todo.pop()
            if here in self.open or here in self.flags:
                continue
            self.open.add(here)
            if not any(near in self.hidden for near in self.around(here)):
                todo += self.around(here)
        self.score = len(self.open)
        if self.score == self.wide * self.tall - self.mines:
            self.over = "YOU WIN!"

    def press(self, key):
        if key in WAYS:
            self.at = ((self.at[0] + WAYS[key][0]) % self.wide, (self.at[1] + WAYS[key][1]) % self.tall)
        elif key == "a":
            self.dig(self.at)
        elif key == "b" and self.at not in self.open:
            self.flags ^= {self.at}

    def draw(self, draw):
        for x in range(self.wide):
            for y in range(self.tall):
                place, left, top = (x, y), x * 16, 16 + y * 16
                shown = place in self.open or self.over and place in self.hidden
                draw.rectangle((left, top, left + 15, top + 15), fill=LIGHT if shown else PALE, outline=DARK)
                if self.over and place in self.hidden:
                    draw.ellipse((left + 4, top + 4, left + 11, top + 11), fill=BLACK)
                elif shown and (near := sum(spot in self.hidden for spot in self.around(place))):
                    pixel_text(draw, left + 5, top + 3, str(near))
                elif place in self.flags:
                    draw.polygon([(left + 5, top + 3), (left + 11, top + 6), (left + 5, top + 9)], fill=BLACK)
                    draw.line((left + 5, top + 3, left + 5, top + 12), fill=BLACK)
        left, top = self.at[0] * 16, 16 + self.at[1] * 16
        draw.rectangle((left, top, left + 15, top + 15), outline=BLACK, width=2)


CARTRIDGES = (Snake, Blocks, Merge, Raid, Mines)


class Handheld:
    def __init__(self, rng=None):
        self.rng, self.choice, self.game, self.best, self.pressed = rng or random.Random(), 0, None, {}, ""

    def press(self, key):
        self.pressed = key
        if self.game is None:
            if key in ("up", "down"):
                self.choice = (self.choice + WAYS[key][1]) % len(CARTRIDGES)
            elif key in ("a", "start"):
                self.game = CARTRIDGES[self.choice](self.rng)
        elif key == "select":
            self.game = None
        elif key == "start" or self.game.over and key == "a":
            self.game = type(self.game)(self.rng)
        elif not self.game.over:
            self.game.press(key)
            self.best[self.game.title] = max(self.game.score, self.best.get(self.game.title, 0))

    def tip(self):
        return f"{self.game.tip} · START begins again · SELECT for the games" if self.game else "Up and down choose · A starts"

    def words(self):
        return f"A handheld console playing {self.game.title}, score {self.game.score}" if self.game else "A handheld console's list of games"

    def screen(self):
        image = Image.new("P", (160, 144), LIGHT)
        image.putpalette(GREENS)
        draw = ImageDraw.Draw(image)
        if self.game is None:
            draw.rectangle((0, 0, 159, 27), fill=DARK)
            middle_text(draw, 8, "CHOOSE A GAME", LIGHT)
            for index, game in enumerate(CARTRIDGES):
                top = 36 + index * 18
                if index == self.choice:
                    draw.rectangle((10, top - 3, 149, top + 12), fill=BLACK)
                    draw.polygon([(16, top + 1), (16, top + 9), (21, top + 5)], fill=LIGHT)
                shade = LIGHT if index == self.choice else BLACK
                pixel_text(draw, 28, top, game.title, shade)
                if best := self.best.get(game.title):
                    pixel_text(draw, 144 - 6 * len(str(best)), top, str(best), shade)
            middle_text(draw, 130, "A TO START", DARK)
            return image
        draw.rectangle((0, 0, 159, 15), fill=BLACK)
        pixel_text(draw, 4, 2, self.game.title, LIGHT)
        score = str(self.game.score)
        pixel_text(draw, 156 - 6 * len(score), 2, score, LIGHT)
        self.game.draw(draw)
        if self.game.over:
            draw.rectangle((26, 56, 133, 101), fill=LIGHT, outline=BLACK, width=2)
            middle_text(draw, 64, self.game.over)
            middle_text(draw, 82, "A: PLAY AGAIN", DARK)
        return image


@lru_cache(maxsize=12)
def handheld_case(pressed):
    image = Image.new("RGBA", (960, 1500), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    cases = (((4, 4, 956, 1496), (120, 117, 110)), ((8, 6, 950, 1486), (207, 203, 194)))
    for box, fill in cases:
        draw.rounded_rectangle(box, 34, fill=fill)
    draw.rectangle((800, 1336, 960, 1500), fill=(0, 0, 0, 0))
    for (_, _, right, bottom), fill in cases:
        draw.pieslice((right - 312, bottom - 320, right, bottom), 0, 90, fill=fill)
    draw.line((8, 62, 950, 62), fill=(168, 164, 155), width=5)
    for x in (70, 888):
        draw.line((x, 8, x, 62), fill=(168, 164, 155), width=5)
    text_in(draw, (80, 14, 260, 58), "OFF · ON", 24, (150, 146, 138))
    draw.rounded_rectangle((70, 100, 888, 740), 30, fill=(91, 92, 108))
    draw.rectangle((790, 640, 892, 744), fill=(207, 203, 194))
    draw.pieslice((688, 540, 888, 740), 0, 90, fill=(91, 92, 108))
    draw.rectangle((788, 620, 888, 640), fill=(91, 92, 108))
    draw.line((100, 122, 256, 122), fill=(138, 38, 90), width=6)
    draw.line((100, 138, 256, 138), fill=(44, 46, 110), width=6)
    draw.line((704, 122, 858, 122), fill=(138, 38, 90), width=6)
    draw.line((704, 138, 858, 138), fill=(44, 46, 110), width=6)
    text_in(draw, (256, 112, 704, 148), "DOT MATRIX, WITH BUTTONS", 27, (206, 206, 216))
    draw.ellipse((98, 300, 126, 328), fill=(232, 44, 52))
    draw.ellipse((104, 305, 113, 314), fill=(255, 170, 170))
    text_in(draw, (70, 336, 156, 362), "BATTERY", 17, (206, 206, 216), bold=False)
    draw.rectangle((156, 158, 804, 740), fill=(70, 71, 86))
    draw.text((74, 758), "Actualic", font=font(62, True), fill=(52, 50, 124))
    depth = lambda key: 6 if key == pressed else 0  # noqa: E731
    x, y, arm = 220, 1010, 46
    draw.ellipse((x - 156, y - 156, x + 156, y + 156), fill=(196, 192, 183))
    for shift, colour in ((10, (12, 12, 15)), (0, (38, 38, 44))):
        draw.rounded_rectangle((x - arm, y - 136 + shift, x + arm, y + 136 + shift), 14, fill=colour)
        draw.rounded_rectangle((x - 136, y - arm + shift, x + 136, y + arm + shift), 14, fill=colour)
    draw.ellipse((x - 28, y - 28, x + 28, y + 28), fill=(30, 30, 35))
    for key, (across, down) in WAYS.items():
        middle, side = (x + across * 98, y + down * 98), 17
        points = [(middle[0] + across * side, middle[1] + down * side), (middle[0] - across * side + down * side, middle[1] - down * side + across * side),
                  (middle[0] - across * side - down * side, middle[1] - down * side - across * side)]
        if key == pressed:
            draw.rounded_rectangle((middle[0] - 40, middle[1] - 36, middle[0] + 40, middle[1] + 36), 12, fill=(18, 18, 22))
        draw.polygon(points, fill=(157, 63, 253) if key == pressed else (72, 72, 82))
    for spot, radius in (((640, 1050), 82), ((800, 976), 82)):
        draw.ellipse((spot[0] - radius, spot[1] - radius, spot[0] + radius, spot[1] + radius), fill=(192, 188, 179))
    draw.polygon([(606, 976), (766, 902), (834, 1050), (674, 1124)], fill=(192, 188, 179))
    for key, spot in (("b", (640, 1050)), ("a", (800, 976))):
        lower = depth(key)
        draw.ellipse((spot[0] - 60, spot[1] - 50, spot[0] + 60, spot[1] + 70), fill=(84, 18, 52))
        shade = (128, 28, 80) if lower else (164, 38, 104)
        draw.ellipse((spot[0] - 60, spot[1] - 60 + lower, spot[0] + 60, spot[1] + 60 + lower), fill=shade)
        text_in(draw, (spot[0] - 30, spot[1] + 82, spot[0] + 50, spot[1] + 130), key.upper(), 44, (52, 50, 124))
    for key, spot in (("select", (370, 1270)), ("start", (540, 1270))):
        lower = depth(key)
        tile = Image.new("RGBA", (190, 130), (0, 0, 0, 0))
        pen = ImageDraw.Draw(tile)
        pen.rounded_rectangle((14, 14, 176, 66), 26, fill=(192, 188, 179))
        pen.rounded_rectangle((28, 28, 162, 58), 14, fill=(84, 84, 92))
        pen.rounded_rectangle((28, 24 + lower // 2, 162, 52 + lower // 2), 14, fill=(104, 104, 114) if lower else (134, 134, 144))
        text_in(pen, (14, 74, 176, 110), key.upper(), 28, (52, 50, 124))
        tile = tile.rotate(24, Image.Resampling.BICUBIC, expand=True)
        image.alpha_composite(tile, (spot[0] - tile.width // 2, spot[1] - tile.height // 2))
    for line in range(6):
        left = 640 + line * 44
        draw.line((left, 1420 - line * 9, left + 60, 1290 - line * 9), fill=(150, 146, 138), width=17)
    return image


def draw_handheld(screen, pressed):
    image = handheld_case(pressed).resize((480, 750), Image.Resampling.LANCZOS)
    image.paste(screen.convert("RGB").resize((320, 288), Image.Resampling.NEAREST), (80, 80))
    return finish(image)


class Machine(discord.ui.LayoutView):
    def __init__(self, ctx, model, name, buttons):
        super().__init__(timeout=600)
        self.ctx, self.model, self.name, self.message = ctx, model, name, None
        self.drawing = self.behind = False
        self.gallery, self.note = discord.ui.MediaGallery(), discord.ui.TextDisplay("-# …")
        rows = []
        for keys in buttons:
            row = discord.ui.ActionRow()
            for label, emoji, key, style in keys:
                button = discord.ui.Button(label=label, emoji=emoji, style=style, disabled=key is None)
                if key is not None:
                    button.callback = self.presses(key)
                row.add_item(button)
            rows.append(row)
        self.rows = rows
        self.add_item(discord.ui.Container(self.gallery, *([self.note] if hasattr(model, "tip") else []), *rows))
        self.refresh()

    async def interaction_check(self, interaction):
        return await OwnedView.interaction_check(self, interaction)

    async def on_error(self, interaction, error, item):
        await OwnedView.on_error(self, interaction, error, item)

    def refresh(self):
        self.gallery.items = [discord.MediaGalleryItem(f"attachment://{self.name}", description=self.model.words())]
        if hasattr(self.model, "tip"):
            self.note.content = f"-# {self.model.tip()}"

    async def picture(self):
        self.refresh()
        if isinstance(self.model, Calculator):
            made = await asyncio.to_thread(draw_calculator, *self.model.screen())
        else:
            made = await asyncio.to_thread(draw_handheld, self.model.screen(), self.model.pressed)
        return discord.File(made, self.name)

    def presses(self, key):
        async def pressed(interaction):
            self.model.press(key)
            if self.drawing:
                self.behind = True
                await interaction.response.defer()
                return
            self.drawing = True
            try:
                self.behind = False
                picture = await self.picture()
                await interaction.response.edit_message(view=self, attachments=[picture])
                while self.behind:
                    self.behind = False
                    picture = await self.picture()
                    await interaction.edit_original_response(view=self, attachments=[picture])
            finally:
                self.drawing = False
        return pressed

    async def on_timeout(self):
        for row in self.rows:
            for button in row.children:
                button.disabled = True
        self.refresh()
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


def keypad():
    looks = {"AC": discord.ButtonStyle.danger, "DEL": discord.ButtonStyle.danger, "=": discord.ButtonStyle.success,
             **dict.fromkeys("÷×−+%±", discord.ButtonStyle.primary)}
    return [[(key, None, key, looks.get(key, discord.ButtonStyle.secondary)) for key in keys] for keys in KEYPAD]


def console_buttons():
    grey, blank = discord.ButtonStyle.secondary, ("\u200b", None, None, discord.ButtonStyle.secondary)
    arrow = {key: (None, emoji, key, grey) for key, emoji in (("up", "⬆️"), ("down", "⬇️"), ("left", "⬅️"), ("right", "➡️"))}
    face = {key: (key.upper(), None, key, discord.ButtonStyle.danger) for key in ("a", "b")}
    return [[blank, arrow["up"], blank, blank, face["a"]], [arrow["left"], blank, arrow["right"], face["b"], blank],
            [blank, arrow["down"], blank, ("SELECT", None, "select", grey), ("START", None, "start", grey)]]


async def open_machine(ctx, model, name, buttons):
    view = Machine(ctx, model, name, buttons)
    view.message = await ctx.send(view=view, file=await view.picture(), allowed_mentions=discord.AllowedMentions.none())


@commands.command(name="calculator", aliases=["calc"], help="A calculator you can press. Or give it a sum: .calculator 12 * 4")
@commands.cooldown(3, 30, commands.BucketType.user)
@commands.bot_has_permissions(attach_files=True)
async def calculator(ctx, *, sum: str = ""):
    try:
        model = Calculator(sum)
    except (ValueError, ArithmeticError) as error:
        raise BriefUsageError("You can't divide by zero." if isinstance(error, DivisionByZero) else
                              f"That isn't a sum I can do. Try `{ctx.clean_prefix}calculator (12 + 8) * 3`.") from None
    await open_machine(ctx, model, "calculator.png", keypad())


@commands.command(name="gameboy", aliases=["gb"], help="A handheld console with five games to play.")
@commands.cooldown(2, 30, commands.BucketType.user)
@commands.bot_has_permissions(attach_files=True)
async def gameboy(ctx):
    await open_machine(ctx, Handheld(), "gameboy.png", console_buttons())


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
    for command in (calculator, gameboy):
        bot.add_command(command)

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
