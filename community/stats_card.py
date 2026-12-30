import unicodedata
from io import BytesIO

from PIL import Image, ImageDraw

from lastfm.wrapped_card import BACKGROUND, BORDER, MUTED, RAISED, SECONDARY, SURFACE, TEXT, compact, font, mark
from utilities.fun_images import circle, drawable, finish, open_avatar

WIDTH, HEIGHT = 1200, 675
SCALE = 2
FIRST, SECOND, BEFORE = "#9887ef", "#00a888", MUTED
UP, DOWN = "#3fb68b", "#eb6263"


def writable(name, fallback=""):
    text = drawable(unicodedata.normalize("NFKC", name))
    kept = "".join(c for c in text if ord(c) < 0x250 or 0x370 <= ord(c) < 0x530 or 0x2010 <= ord(c) <= 0x2026).strip()
    return kept if any(c.isalnum() for c in kept) and len(kept) * 2 > len(text) else fallback


def steps(peak):
    if peak <= 4:
        return list(range(max(1, peak) + 1))
    size = 10 ** (len(str(peak)) - 1)
    step = next(step for step in (size // 10 * 2 or 1, size // 4 if size >= 100 else size // 2, size // 2, size, size * 2, size * 5)
                if step and step * 4 >= peak)
    return [step * index for index in range(-(-peak // step) + 1)]


class Card:
    def __init__(self, title, subtitle, face=None):
        self.image = Image.new("RGB", (WIDTH * SCALE, HEIGHT * SCALE), BACKGROUND)
        self.draw = ImageDraw.Draw(self.image)
        picture = None
        if face:
            try:
                picture = circle(open_avatar(face, 68 * SCALE))
            except (OSError, ValueError):
                pass
        picture = picture or mark(68 * SCALE)
        if picture is not None:
            self.image.paste(picture, (40 * SCALE, 30 * SCALE), picture)
        left = 128 if picture is not None else 40
        self.text(left, 28, self.fitted(title, 34, 1000, True), 34, bold=True)
        self.text(left, 72, subtitle, 21, SECONDARY)

    def text(self, x, y, words, size, colour=TEXT, *, bold=False, anchor="la"):
        self.draw.text((x * SCALE, y * SCALE), words, font=font(size * SCALE, bold), fill=colour, anchor=anchor)

    def fitted(self, words, size, room, bold=False):
        face = font(size * SCALE, bold)
        if face.getlength(words) <= room * SCALE:
            return words
        while words and face.getlength(words + "…") > room * SCALE:
            words = words[:-1]
        return words.rstrip() + "…"

    def box(self, left, top, right, bottom, colour, radius=0, **options):
        self.draw.rounded_rectangle([value * SCALE for value in (left, top, right, bottom)], radius * SCALE, fill=colour, **options)

    def dot(self, x, y, radius, colour):
        self.draw.ellipse([value * SCALE for value in (x - radius, y - radius, x + radius, y + radius)], fill=colour)

    def change(self, x, y, change, period, room):
        percent = round(abs(change) * 100)
        if not percent:
            self.text(x, y, self.fitted(f"Same as the {period} before", 16, room), 16, SECONDARY)
            return
        up = change > 0
        points = ((0, 14), (12, 14), (6, 4)) if up else ((0, 5), (12, 5), (6, 15))
        self.draw.polygon([((x + a) * SCALE, (y + b) * SCALE) for a, b in points], fill=UP if up else DOWN)
        wordings = (f"{percent:,}% on the {period} before", f"{percent:,}% on last {period}", f"{percent:,}%")
        words = next((words for words in wordings if font(16 * SCALE).getlength(words) <= (room - 18) * SCALE), wordings[-1])
        self.text(x + 18, y, words, 16, SECONDARY)

    def tiles(self, tiles, period):
        gap = 14
        width = (WIDTH - 80 - gap * (len(tiles) - 1)) / len(tiles)
        for index, (label, value, change, note) in enumerate(tiles):
            left = 40 + index * (width + gap)
            self.box(left, 124, left + width, 242, RAISED, 14)
            self.text(left + 20, 138, label, 17, SECONDARY)
            self.text(left + 20, 162, value, 34, bold=True)
            if change is not None:
                self.change(left + 20, 210, change, period, width - 40)
            elif note:
                self.text(left + 20, 210, self.fitted(note, 16, width - 40), 16, SECONDARY)

    def sides(self, sides):
        width = (WIDTH - 80 - 14) / 2
        for index, (colour, name, value, note) in enumerate(sides):
            left = 40 + index * (width + 14)
            self.box(left, 124, left + width, 242, RAISED, 14)
            self.dot(left + 28, 150, 6, colour)
            self.text(left + 44, 138, self.fitted(name, 18, width - 70), 18, SECONDARY)
            self.text(left + 20, 162, value, 34, bold=True)
            self.text(left + 20, 210, self.fitted(note, 16, width - 32), 16, SECONDARY)

    def plot(self, title, peak, top=258):
        self.box(40, top, WIDTH - 40, HEIGHT - 32, SURFACE, 18)
        self.text(64, top + 16, title, 19, bold=True)
        ticks = steps(peak)
        gutter = max(font(16 * SCALE).getlength(compact(tick)) for tick in ticks) / SCALE
        left, right, high, base = 64 + gutter + 16, WIDTH - 72, top + 62, HEIGHT - 76
        for tick in ticks:
            y = base - (base - high) * tick / ticks[-1]
            self.draw.line((left * SCALE, y * SCALE, right * SCALE, y * SCALE), fill=BORDER, width=SCALE)
            self.text(left - 14, y, compact(tick), 16, MUTED, anchor="rm")
        return left, right, high, base, ticks[-1]

    def days(self, places, labels, base):
        every = 1 if len(labels) <= 10 else 5
        for index, label in enumerate(labels):
            if (len(labels) - 1 - index) % every == 0:
                self.text(places[index], base + 14, label, 16, MUTED, anchor="ma")

    def columns(self, title, values, labels):
        left, right, high, base, most = self.plot(title, max(values))
        slot = (right - left) / len(values)
        places = [left + slot * (index + 0.5) for index in range(len(values))]
        half = min(24, slot * 0.68) / 2
        best = values.index(max(values))
        for index, (x, value) in enumerate(zip(places, values)):
            if value:
                y = base - max(3, (base - high) * value / most)
                self.draw.rounded_rectangle([n * SCALE for n in (x - half, y, x + half, base)], min(4, (base - y) / 2) * SCALE,
                                            fill=FIRST, corners=(True, True, False, False))
                if index == best:
                    self.text(x, y - 6, f"{value:,}", 16, bold=True, anchor="mb")
        self.days(places, labels, base)

    def lines(self, title, series, labels):
        left, right, high, base, most = self.plot(title, max(max(values) for _, values in series))
        slot = (right - left) / len(labels)
        places = [left + slot * (index + 0.5) for index in range(len(labels))]
        for colour, values in reversed(series):
            points = [(x, base - (base - high) * value / most) for x, value in zip(places, values)]
            self.draw.line([(x * SCALE, y * SCALE) for x, y in points], fill=colour, width=3 * SCALE, joint="curve")
            self.dot(*points[-1], 8, SURFACE)
            self.dot(*points[-1], 5.5, colour)
        self.days(places, labels, base)

    def rows(self, rows):
        self.box(40, 124, WIDTH - 40, HEIGHT - 32, SURFACE, 18)
        height = min(50, (HEIGHT - 32 - 124 - 28) / max(len(rows), 6))
        most = rows[0][1]
        for index, (name, amount) in enumerate(rows):
            y = 138 + height * (index + 0.5)
            self.text(92, y, str(index + 1), 18, MUTED, anchor="rm")
            self.text(112, y, self.fitted(name, 20, 290, index == 0), 20, bold=index == 0, anchor="lm")
            end = 420 + max(6, 600 * amount / most)
            self.draw.rounded_rectangle([n * SCALE for n in (420, y - 10, end, y + 10)], 4 * SCALE, fill=FIRST,
                                        corners=(False, True, True, False))
            self.text(end + 12, y, f"{amount:,}", 18, SECONDARY, anchor="lm")

    def png(self) -> BytesIO:
        return finish(self.image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS))
