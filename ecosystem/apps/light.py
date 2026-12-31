from functools import lru_cache

import numpy as np

from .glyphs import Frame, to_frame
from .themes import rgb

LETTERS = {
    "A": (14, 17, 17, 31, 17, 17, 17),
    "B": (30, 17, 17, 30, 17, 17, 30),
    "C": (14, 17, 16, 16, 16, 17, 14),
    "D": (30, 17, 17, 17, 17, 17, 30),
    "E": (31, 16, 16, 30, 16, 16, 31),
    "F": (31, 16, 16, 30, 16, 16, 16),
    "G": (14, 17, 16, 23, 17, 17, 14),
    "H": (17, 17, 17, 31, 17, 17, 17),
    "I": (31, 4, 4, 4, 4, 4, 31),
    "L": (16, 16, 16, 16, 16, 16, 31),
    "M": (17, 27, 21, 21, 17, 17, 17),
    "N": (17, 25, 21, 19, 17, 17, 17),
    "O": (14, 17, 17, 17, 17, 17, 14),
    "P": (30, 17, 17, 30, 16, 16, 16),
    "Q": (14, 17, 17, 17, 21, 18, 13),
    "R": (30, 17, 17, 30, 20, 18, 17),
    "S": (15, 16, 16, 14, 1, 1, 30),
    "T": (31, 4, 4, 4, 4, 4, 4),
    "U": (17, 17, 17, 17, 17, 17, 14),
    "V": (17, 17, 17, 17, 17, 10, 4),
    "Y": (17, 17, 10, 4, 4, 4, 4),
    " ": (0,) * 7,
}


def tone(colour):
    return np.array(rgb(colour), np.float32) / 255


def ss(low, high, x):
    k = np.clip((x - low) / (high - low), 0, 1)
    return k * k * (3 - 2 * k)


@lru_cache(maxsize=32)
def lettering(word):
    rows = [
        [bool(LETTERS[letter][row] >> (4 - dot) & 1) if dot < 5 else False for letter in word for dot in range(6)]
        for row in range(7)
    ]
    return np.array(rows)[:, :-1]


def bloom(image, strength=0.5, reach=3):
    rows, columns = image.shape[0], image.shape[1]
    small = np.clip(image - 0.35, 0, None).reshape(rows // 3, 3, columns // 2, 2, 3).mean((1, 3))
    for axis, wide in ((0, reach), (1, reach * 2)):
        for _ in range(2):
            pad = [(0, 0)] * 3
            pad[axis] = (wide + 1, wide)
            run = np.cumsum(np.pad(small, pad, mode="edge"), axis)
            ahead, behind = [slice(None)] * 3, [slice(None)] * 3
            ahead[axis], behind[axis] = slice(2 * wide + 1, None), slice(None, -2 * wide - 1)
            small = (run[tuple(ahead)] - run[tuple(behind)]) / (2 * wide + 1)
    return image + strength * small.repeat(3, 0).repeat(2, 1)


class Light:
    def __init__(self, width, height, aspect=2.0):
        self.width, self.height, self.aspect = width, height, aspect
        self.columns, self.rows = width * 2, height * 3
        self.tall = height * aspect
        self.image = np.zeros((self.rows, self.columns, 3), np.float32)
        self.x = ((np.arange(self.columns, dtype=np.float32) + 0.5) / 2 - width / 2)[None]
        self.y = (((np.arange(self.rows, dtype=np.float32) + 0.5) / 3 - height / 2) * aspect)[:, None]

    def glow(self, amount, colour):
        self.image += np.asarray(amount, np.float32)[..., None] * colour

    def cover(self, mask, colour):
        mask = np.broadcast_to(np.asarray(mask, np.float32), (self.rows, self.columns))[..., None]
        self.image = self.image * (1 - mask) + mask * colour

    def dots(self, x, y, colour):
        x, y = np.asarray(x, np.float32).ravel(), np.asarray(y, np.float32).ravel()
        column = np.floor((x + self.width / 2) * 2)
        row = np.floor((y / self.aspect + self.height / 2) * 3)
        seen = (column >= 0) & (column < self.columns) & (row >= 0) & (row < self.rows)
        at = (row[seen] * self.columns + column[seen]).astype(np.int64)
        colour = np.broadcast_to(np.asarray(colour, np.float32), (len(x), 3))[seen]
        flat = self.image.reshape(-1, 3)
        for part in range(3):
            flat[:, part] += np.bincount(at, colour[:, part], self.rows * self.columns).astype(np.float32)

    def path(self, points, colour, step=0.45):
        points = np.asarray(points, np.float32)
        for first, last in zip(points, points[1:]):
            count = max(2, int(np.hypot(*(last - first)) / step))
            along = np.linspace(0, 1, count, dtype=np.float32)[:, None]
            line = first + (last - first) * along
            self.dots(line[:, 0], line[:, 1], colour)

    def word(self, text, y=0.0, wide=0.7, tall=0.3, x=0.0):
        dots = lettering(text)
        size = min(self.width * wide / dots.shape[1], self.tall * tall / 7)
        u, v = (self.x - x) / size + dots.shape[1] / 2, (self.y - y) / size + 3.5
        column, row = np.floor(u).astype(int), np.floor(v).astype(int)
        inside = (column >= 0) & (column < dots.shape[1]) & (row >= 0) & (row < 7)
        lit = dots[np.clip(row, 0, 6), np.clip(column, 0, dots.shape[1] - 1)] & inside
        return lit, u / dots.shape[1], v / 7

    def frame(self, shade=0.42, strength=0.5, scan=True):
        image = bloom(self.image, strength)
        if scan:
            image = image * (0.93 + 0.07 * (np.arange(self.rows) % 3 != 2))[:, None, None]
        picture = to_frame(np.clip(image, 0, 1).astype(np.float32), shade)
        behind = np.zeros_like(picture.rgb) if picture.bg is None else picture.bg
        return Frame(picture.chars, picture.rgb, behind)


def stamp(frame, x, y, text, colour, fade=1.0):
    height, width = frame.chars.shape
    if not 0 <= y < height or fade <= 0:
        return
    for i, letter in enumerate(text):
        if 0 <= x + i < width and letter != " ":
            frame.chars[y, x + i] = letter
            frame.rgb[y, x + i] = [int(part * min(1, fade)) for part in rgb(colour)]
