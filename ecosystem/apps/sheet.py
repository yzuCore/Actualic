from functools import lru_cache

import numpy as np
from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip

from .themes import mix

BORDERS = {
    "round": "╭╮╯╰─│├┤┬┴┼",
    "sharp": "┌┐┘└─│├┤┬┴┼",
    "heavy": "┏┓┛┗━┃┣┫┳┻╋",
    "double": "╔╗╝╚═║╠╣╦╩╬",
    "ascii": "++++-|+++++",
}
BLOCKS = " ▁▂▃▄▅▆▇█"


@lru_cache(maxsize=8192)
def style(fore, back, bold):
    return Style(color=fore, bgcolor=back, bold=bold or None)


def cut(text, width):
    text = str(text)
    if cell_len(text) <= width:
        return text
    kept = ""
    for letter in text:
        if cell_len(kept + letter) > width - 1:
            break
        kept += letter
    return kept + "…" if width > 0 else ""


def wrap(text, width):
    lines = []
    for paragraph in str(text).split("\n"):
        line = ""
        for word in paragraph.split(" "):
            joined = f"{line} {word}" if line else word
            if cell_len(joined) <= width:
                line = joined
            else:
                if line:
                    lines.append(line)
                line = cut(word, width)
        lines.append(line)
    return lines


class Sheet:
    def __init__(self, width, height, ink, borders="round", scanlines=False):
        self.width, self.height, self.ink, self.scanlines = width, height, ink, scanlines
        self.frame = BORDERS[borders]
        self.chars = [[" "] * width for _ in range(height)]
        self.fore = [[ink.text] * width for _ in range(height)]
        self.back = [[ink.bg] * width for _ in range(height)]
        self.bold = [[False] * width for _ in range(height)]
        self.hits = []

    def put(self, x, y, text, fore=None, back=None, bold=False, limit=None):
        x, y = int(x), int(y)
        if limit is not None:
            text = cut(text, max(0, limit))
        text = str(text)
        plain = text.isascii()
        if not 0 <= y < self.height:
            return x + (len(text) if plain else cell_len(text))
        chars, fores, backs, bolds = self.chars[y], self.fore[y], self.back[y], self.bold[y]
        for letter in text:
            size = 1 if plain else cell_len(letter)
            if size == 0 or letter < " ":
                continue
            if 0 <= x and x + size <= self.width:
                chars[x] = letter
                for place in range(x, x + size):
                    fores[place] = fore or self.ink.text
                    if back:
                        backs[place] = back
                    bolds[place] = bold
                if size == 2:
                    chars[x + 1] = ""
            x += size
        return x

    def right(self, x, y, text, fore=None, back=None, bold=False):
        return self.put(x - cell_len(str(text)), y, text, fore, back, bold)

    def middle(self, x, width, y, text, fore=None, back=None, bold=False):
        text = cut(text, width)
        return self.put(x + (width - cell_len(text)) // 2, y, text, fore, back, bold)

    def char(self, x, y):
        return self.chars[y][x] if 0 <= y < self.height and 0 <= x < self.width else " "

    def fore_at(self, x, y):
        return self.fore[y][x] if 0 <= y < self.height and 0 <= x < self.width else self.ink.text

    def fill(self, x, y, width, height, back=None, letter=None, fore=None):
        for row in range(max(0, y), min(self.height, y + height)):
            for column in range(max(0, x), min(self.width, x + width)):
                if back:
                    self.back[row][column] = back
                if letter is not None:
                    self.chars[row][column] = letter
                    self.fore[row][column] = fore or self.ink.line

    def across(self, x, y, width, fore=None, letter=None):
        self.put(x, y, (letter or self.frame[4]) * max(0, width), fore or self.ink.line)

    def down(self, x, y, height, fore=None, letter=None):
        for row in range(y, y + height):
            self.put(x, row, letter or self.frame[5], fore or self.ink.line)

    def box(self, x, y, width, height, title="", fore=None, note="", back=None, name=None, bold=True):
        if width < 2 or height < 2:
            return
        fore = fore or self.ink.line
        nw, ne, se, sw, flat = self.frame[:5]
        if back:
            self.fill(x, y, width, height, back, " ")
        self.put(x, y, nw + flat * (width - 2) + ne, fore, back)
        self.put(x, y + height - 1, sw + flat * (width - 2) + se, fore, back)
        self.down(x, y + 1, height - 2, fore)
        self.down(x + width - 1, y + 1, height - 2, fore)
        if title:
            self.put(x + 2, y, f" {cut(title, width - 6)} ", name or self.ink.accent, back, bold)
        if note:
            note = f" {cut(note, width - 6)} "
            self.right(x + width - 2, y + height - 1, note, self.ink.dim, back)

    def wire(self, x0, y0, x1, y1, fore=None, bend=None):
        fore = fore or self.ink.edge
        nw, ne, se, sw, flat, upright = self.frame[:6]
        if x1 < x0:
            x0, y0, x1, y1 = x1, y1, x0, y0
        bend = (x0 + x1) // 2 if bend is None else min(max(bend, x0), x1)
        if y0 == y1:
            self.across(x0, y0, x1 - x0 + 1, fore)
            return
        self.across(x0, y0, bend - x0, fore)
        self.across(bend + 1, y1, x1 - bend, fore)
        low, high = sorted((y0, y1))
        self.down(bend, low + 1, high - low - 1, fore)
        self.put(bend, y0, ne if y1 > y0 else se, fore)
        self.put(bend, y1, sw if y1 > y0 else nw, fore)

    def bar(self, x, y, width, value, peak, fore=None, rest=None):
        full = 0 if peak <= 0 else round(width * min(value, peak) / peak)
        full = max(full, 1) if value > 0 else full
        self.put(x, y, "━" * full, fore or self.ink.accent)
        self.put(x + full, y, "─" * (width - full), rest or self.ink.line)

    def columns(self, x, y, height, values, fore=None, peak=None, wide=1, gap=0, colours=None):
        peak = peak or max(values, default=0)
        for i, value in enumerate(values):
            eighths = 0 if peak <= 0 else round(value * height * 8 / peak)
            eighths = max(1, eighths) if value > 0 else 0
            colour = colours[i] if colours else fore or self.ink.accent
            for row in range(height):
                part = min(8, max(0, eighths - row * 8))
                if part:
                    self.put(x + i * (wide + gap), y + height - 1 - row, BLOCKS[part] * wide, colour)

    def trace(self, x, y, width, height, values, peak, fore=None, low=0):
        dots, tall, last = {}, height * 4, None
        for i, value in enumerate(values[: width * 2]):
            if value is None or peak <= low:
                last = None
                continue
            row = round((1 - min(1, max(0, (value - low) / (peak - low)))) * (tall - 1))
            first, end = sorted((row, last if last is not None else row))
            for step in range(first + (last is not None and first != row and first != end), end + 1):
                cell = (i // 2, step // 4)
                dots[cell] = dots.get(cell, 0) | ((0x01, 0x02, 0x04, 0x40), (0x08, 0x10, 0x20, 0x80))[i % 2][step % 4]
            last = row
        for (column, row), bits in dots.items():
            self.put(x + column, y + row, chr(0x2800 + bits), fore or self.ink.accent)

    def picture(self, x, y, frame, over=False):
        chars, rgb = frame.chars, frame.rgb >> 3 << 3
        height, width = chars.shape
        glow = None
        if frame.bg is not None and not over:
            page = [int(self.ink.bg[i : i + 2], 16) for i in (1, 3, 5)]
            glow = (np.minimum(255, frame.bg.astype(np.int16) + page).astype(np.uint8) >> 2 << 2).tolist()
        for row in range(max(0, -y), min(height, self.height - y)):
            line, tones = chars[row].tolist(), rgb[row].tolist()
            to_chars, to_fore = self.chars[y + row], self.fore[y + row]
            to_bold = self.bold[y + row]
            if glow is not None:
                to_back = self.back[y + row]
                for column in range(max(0, -x), min(width, self.width - x)):
                    red, green, blue = glow[row][column]
                    to_back[x + column] = f"#{red:02x}{green:02x}{blue:02x}"
            for column in range(max(0, -x), min(width, self.width - x)):
                letter = line[column]
                if letter == " " and over:
                    continue
                red, green, blue = tones[column]
                to_chars[x + column] = letter
                to_fore[x + column] = (
                    f"#{red:02x}{green:02x}{blue:02x}"
                    if self.ink.dark
                    else mix(self.ink.bg, "#000000", min(0.85, max(red, green, blue) / 260))
                )
                to_bold[x + column] = False

    def hit(self, x, y, width, height, what):
        self.hits.append((x, y, x + width, y + height, what))

    def at(self, x, y):
        return next(
            (what for left, top, right, bottom, what in reversed(self.hits) if left <= x < right and top <= y < bottom), None
        )

    def text(self):
        return "\n".join("".join(row).rstrip() for row in self.chars)

    def strips(self):
        result = []
        for y in range(self.height):
            chars, fore, back, bold = self.chars[y], self.fore[y], self.back[y], self.bold[y]
            if self.scanlines and y % 2:
                shade = "#000000" if self.ink.dark else self.ink.text
                back = [mix(colour, shade, 0.35 if self.ink.dark else 0.05) for colour in back]
            segments, start, wide = [], 0, "" in chars
            keys = list(zip(fore, back, bold))
            for x in range(1, self.width + 1):
                if x == self.width or keys[x] != keys[start]:
                    segments.append(Segment("".join(chars[start:x]), style(*keys[start])))
                    start = x
            strip = Strip(segments, None if wide else self.width)
            result.append(strip.adjust_cell_length(self.width) if wide else strip)
        return result
