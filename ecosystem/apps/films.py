from math import cos, pi, sin, tau

import numpy as np

from .glyphs import fbm, noise
from .light import Light, ss, stamp, tone

QUIET, SURE = "off", "ok"


def ease(k):
    k = min(1.0, max(0.0, k))
    return k * k * (3 - 2 * k)


class Film:
    seconds = 4.0
    strength = 0.5
    skips = True

    def __init__(self, colours, name, line, facts=list):
        self.colours, self.name, self.line, self.facts = colours, name.upper(), line, facts
        self.a, self.b, self.white = tone(colours.accent), tone(colours.second), tone(colours.text)
        self.setup(np.random.default_rng(20261231))

    def setup(self, rng):
        pass

    def paint(self, light, t):
        raise NotImplementedError

    def frame(self, width, height, t):
        light = Light(width, height)
        self.paint(light, t)
        light.image *= ease(t / 0.35) * (1 - ease((t - self.seconds + 0.45) / 0.45))
        picture = light.frame(strength=self.strength)
        self.words(picture, t)
        return picture

    def words(self, picture, t):
        height, width = picture.chars.shape
        out = 1 - ease((t - self.seconds + 0.45) / 0.45)
        marks = {SURE: ("ok", self.colours.ok), "bad": ("!!", self.colours.bad), QUIET: ("--", self.colours.faint)}
        lines = self.facts()[-min(4, max(0, height // 8)) :]
        for i, (state, words) in enumerate(lines):
            shown = ease((t - 0.5 - i * 0.35) / 0.3) * out
            mark, colour = marks[state]
            y = height - len(lines) - 1 + i
            stamp(picture, 2, y, f"[{mark}]", colour, shown)
            stamp(
                picture,
                7,
                y,
                words[: int(len(words) * min(1, (t - 0.5 - i * 0.35) / 0.4))] if shown else "",
                self.colours.dim,
                shown,
            )
        skip = "any key skips" if self.skips else ""
        stamp(picture, width - len(skip) - 2, height - 2, skip, self.colours.faint, 0.8 * out * ease(t / 0.8))
        if t > self.seconds * 0.6:
            stamp(
                picture,
                int(width * self.line_x - len(self.line) / 2),
                self.line_row(height),
                self.line,
                self.colours.text,
                out * ease((t - self.seconds * 0.6) / 0.5),
            )

    def line_row(self, height):
        return int(height * 0.5 + self.line_at * height) + (height < 24)

    line_at, line_x = 0.42, 0.5


class Reaction(Film):
    seconds = 4.4
    line_at = 0.36

    def setup(self, rng):
        self.bubbles = rng.random((90, 4)).astype(np.float32)

    def paint(self, c, t):
        tall = c.tall
        x, y = c.x, c.y + 0.06 * tall
        top, neck, base = -0.30 * tall, -0.12 * tall, 0.20 * tall
        slope = np.clip((y - neck) / (base - neck), 0, 1)
        half = 0.05 * tall + slope * 0.19 * tall
        half = np.where(y > base - 0.03 * tall, half - (y - base + 0.03 * tall) ** 2 * 1.2 / tall, half)
        inside = (np.abs(x) < half) & (y > top) & (y < base)
        level = base - (base - neck) * (0.10 + 0.72 * ease((t - 0.25) / 1.3)) - 0.10 * tall * ease((t - 1.9) / 0.5)
        wave = 0.012 * tall * np.sin(x * 0.55 + t * 7) * (1 + 2 * ease((t - 1.7) / 0.4))
        liquid = inside & (y > level + wave)
        churn = fbm(x * 0.09 + 40, y * 0.09 - t * 1.3 + 40)
        blend = np.clip(ss(0.35, 0.65, churn) * (0.4 + ease((t - 1.2) / 0.8)), 0, 1)[..., None]
        boil = ease((t - 1.8) / 0.4)
        c.glow(liquid * (0.26 + 0.30 * churn + 0.35 * boil), self.a * (1 - blend) + self.b * blend)
        c.glow(inside * np.exp(-(((y - level - wave) / 0.8) ** 2)) * 0.9, self.white)
        glass = (y > top) & (y < base + 0.5)
        c.glow(glass * np.exp(-(((np.abs(x) - half) / 0.42) ** 2)) * 0.75, self.white)
        c.glow(glass * np.exp(-(((x + half * 0.72) / 0.5) ** 2)) * 0.16, self.white)
        c.glow((np.abs(x) < half) * np.exp(-(((y - base) / 0.6) ** 2)) * 0.7, self.white)
        c.glow((np.abs(x) < 0.08 * tall) * np.exp(-(((y - top) / 0.6) ** 2)) * 0.8, self.white)
        marks = (
            inside
            & (np.abs((y - neck) / (0.06 * tall) % 1 - 0.5) < 0.09)
            & (x > half * 0.55)
            & (x < half * 0.86)
            & (slope > 0.12)
        )
        c.glow(marks * 0.35, self.white)
        for start, along, speed, size in self.bubbles:
            rise = (start + t * (0.35 + speed * 0.7)) % 1
            by = base - rise * (base - neck) * 1.1 - 0.10 * tall
            if by < level - 0.10 * tall + 0.6 or t < 0.7:
                continue
            reach = (0.05 + 0.19 * np.clip((by + 0.10 * tall - neck) / (base - neck), 0, 1)) * tall * 0.85
            bx = (along * 2 - 1) * reach + sin(t * 4 + start * 9) * 0.5
            ring = np.linspace(0, tau, 7)
            c.dots(bx + np.cos(ring) * size * 1.2, by + np.sin(ring) * size * 1.2, self.white * 0.55)
        if t < 0.55:
            c.dots(np.zeros(5), np.linspace(0, 1.6, 5) - c.tall / 2 + (t / 0.55) ** 2 * c.tall * 0.55, self.b * 1.5)
        steam = ease((t - 1.9) / 0.6)
        if steam:
            up = np.clip((top - (y)) / (0.4 * tall), -0.2, 1.3)
            spread = 0.05 * tall + np.clip(up, 0, 2) * 0.5 * tall
            cloud = fbm(x * 0.10 + 90, y * 0.12 + t * 2.4 + 90)
            c.glow(
                steam * (y < top) * np.exp(-((x / spread) ** 2)) * ss(0.42, 0.75, cloud) * 0.55 * (1.2 - 0.6 * np.clip(up, 0, 1)),
                self.a * 0.6 + self.b * 0.4,
            )
        lit, across, _ = c.word(self.name, y=0.25 * tall, wide=0.66, tall=0.17)
        grain = noise(c.x * 1.7 + 300, c.y * 1.7 + 300)
        shown = lit & (grain < ease((t - 2.2) / 0.9) * 1.05)
        fresh = np.clip(1 - (ease((t - 2.2) / 0.9) * 1.05 - grain) * 5, 0, 1)
        c.cover(lit * ease((t - 2.2) / 0.3) * 0.8, np.zeros(3, np.float32))
        c.glow(shown * (0.62 + 0.6 * fresh), self.a * (1 - across[..., None]) + self.b * across[..., None])


class Globe(Film):
    seconds = 4.6
    line_at = 0.24

    @staticmethod
    def ground(lon, lat):
        u, v = (lon / tau % 1) * 8, lat * 1.9 + 40
        return 0.55 * noise(u, v, 8) + 0.29 * noise(u * 2, v * 2 + 9, 16) + 0.16 * noise(u * 5, v * 5 + 23, 40)

    def paint(self, c, t):
        size = 0.40 * c.tall * (0.55 + 0.45 * ease(t / 0.9))
        x, y = c.x, c.y + 0.02 * c.tall
        far = np.sqrt(x * x + y * y) / size
        flat = ease((t - 1.9) / 1.0)
        z = np.sqrt(np.clip(1 - far**2, 0, 1))
        turned = -t * 1.5 * (1 - flat * 0.6)
        lon = np.arctan2(x / size, z + 1e-3) * (1 - flat) + flat * x / c.width * tau * 0.92
        lat = np.arcsin(np.clip(y / size, -1, 1)) * (1 - flat) + flat * y / c.tall * pi * 0.95
        land = self.ground(lon + turned + 20, lat)
        world = (far < 1 + flat * 9) * 1.0
        shore = np.exp(-(((land - 0.52) / 0.016) ** 2))
        ground = ss(0.52, 0.60, land)
        day = np.clip((x * -0.55 + y * -0.35) / size + z * 0.85, 0.05, 1) * (1 - flat) + flat * 0.62
        c.glow(world * day * ground * (0.30 + 0.9 * np.clip(land - 0.52, 0, 1)), self.a)
        c.glow(world * day * (1 - ground) * (0.16 + 0.06 * np.sin(lat * 60 + t * 3)), self.b)
        c.glow(world * shore * (0.42 + 0.3 * flat), self.white * 0.6 + self.a * 0.4)
        grid = np.maximum(
            np.exp(-(((((lon + turned) / (pi / 6)) % 1 - 0.5) / 0.03) ** 2)),
            np.exp(-((((lat / (pi / 6)) % 1 - 0.5) / 0.03) ** 2)),
        )
        c.glow(world * grid * 0.16, self.b)
        c.glow((1 - flat) ** 4 * np.exp(-(((far - 1.02) / 0.05) ** 2)) * 0.6, self.b)
        c.glow((1 - flat) ** 4 * (far > 1) * np.exp(-(far - 1) / 0.18) * 0.25, self.b)
        if flat < 1:
            stars = noise(c.x * 2.3 + 70, c.y * 2.3 + 11)
            c.glow((far > 1.12) * (stars > 0.955) * (1 - flat) * (0.4 + 0.3 * np.sin(t * 5 + c.x)), self.white)
        lit, across, _ = c.word(self.name, y=0.0, wide=0.56, tall=0.30)
        k = ease((t - 2.8) / 0.7)
        if k:
            c.cover(lit * (across < k) * 0.85, np.zeros(3, np.float32))
            c.glow(lit * (across < k) * 0.85, self.a * 0.7 + self.white * 0.4)
            c.glow((k < 1) * np.exp(-(((across - k) / 0.006) ** 2)) * (np.abs(c.y) < 0.25 * c.tall) * 0.9, self.b)


class Draughting(Film):
    seconds = 4.5
    strength = 0.35
    line_at = 0.40

    def setup(self, rng):
        self.blocks = []
        for row in range(-2, 3):
            for column in range(-2, 3):
                away = abs(row) + abs(column)
                if away == 4 or (away and rng.random() < 0.12):
                    continue
                size = rng.uniform(0.26, 0.38, 2)
                high = (2.3 if not away else 0.35 + 1.5 * rng.random()) * (1.1 - 0.16 * away)
                self.blocks.append((column, row, *size, high, 0.2 + away * 0.32 + 0.3 * rng.random()))

    def paint(self, c, t):
        for size, power in ((10.0, 0.20), (2.5, 0.05)):
            c.glow(((c.x / size) % 1 < 0.5 / size) * power, self.a)
            c.glow(((c.y / size) % 1 < 0.67 / size) * power, self.a)
        yaw, lift = 0.5 + t * 0.30, 0.46 + 0.10 * sin(t * 0.7)
        size = 0.90 * c.tall

        def at(px, py, pz):
            rx, ry = px * cos(yaw) - py * sin(yaw), px * sin(yaw) + py * cos(yaw)
            depth = 8.5 - ry * cos(lift) - pz * sin(lift)
            return rx / depth * size, (ry * sin(lift) - pz * cos(lift)) / depth * size + 0.05 * c.tall, depth

        for column, row, wide, deep, high, born in sorted(self.blocks, key=lambda b: -at(b[0], b[1], 0)[2]):
            drawn = (t - born) / 0.7
            if drawn <= 0:
                continue
            ring = [(column + sx * wide, row + sy * deep) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
            low, top = [at(*p, 0)[:2] for p in ring], [at(*p, high * ease(drawn))[:2] for p in ring]
            solid = ease((drawn - 0.5) / 0.6)
            for i, face in enumerate((*([low[i], low[(i + 1) % 4], top[(i + 1) % 4], top[i]] for i in range(4)), top)):
                turned = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(face, (*face[1:], face[0])))
                if turned > 0 if i < 4 else False:
                    continue
                inside = np.ones_like(c.x + c.y, bool)
                order = face if turned < 0 else face[::-1]
                for a, b in zip(order, (*order[1:], order[0])):
                    inside &= (b[0] - a[0]) * (c.y - a[1]) - (b[1] - a[1]) * (c.x - a[0]) <= 0
                shade = 0.20 if i == 4 else 0.05 + 0.10 * (i % 2)
                c.cover(inside * solid, self.a * shade)
                for level in np.arange(0.28, high, 0.28) if i < 4 and i % 2 else ():
                    k = level / high
                    if k < drawn - 0.4:
                        c.path(
                            [
                                (face[0][0] + (face[3][0] - face[0][0]) * k, face[0][1] + (face[3][1] - face[0][1]) * k),
                                (face[1][0] + (face[2][0] - face[1][0]) * k, face[1][1] + (face[2][1] - face[1][1]) * k),
                            ],
                            self.a * 0.22,
                        )
                c.path([*face, face[0]], self.a * 0.45 + self.white * (0.15 + 0.9 * np.exp(-max(0, drawn - 0.3) * 3)))
        lit, across, down = c.word(self.name, y=0.31 * c.tall, wide=0.64, tall=0.16)
        edge = lit & ~(np.roll(lit, 1, 0) & np.roll(lit, -1, 0) & np.roll(lit, 1, 1) & np.roll(lit, -1, 1))
        pen = ease((t - 1.7) / 1.1) * 1.1
        c.cover(
            ss(0, 1, (t - 1.6) / 0.4) * (np.abs(down - 0.5) < 0.85) * (across > -0.04) * (across < 1.04) * 0.8,
            np.zeros(3, np.float32),
        )
        c.glow(edge * (across < pen) * (0.75 + 1.2 * np.exp(-np.abs(pen - across) / 0.03)), self.white)
        hatch = np.abs((c.x + c.y) * 0.5 % 1 - 0.5) < 0.24
        c.glow(lit * hatch * (across < ease((t - 2.6) / 0.8) * 1.1) * 0.55, self.a)


class Needle(Film):
    seconds = 4.8
    line_at, line_x = 0.44, 0.74

    def paint(self, c, t):
        size = 0.40 * c.tall
        slide = ease((t - 0.15) / 0.9)
        cx, cy = -0.55 * size + slide * 0.95 * size - 0.4 * size * ease((t - 1.1) / 0.6), -0.09 * c.tall
        x, y = c.x - cx, c.y - cy
        far = np.sqrt(x * x + y * y) / size
        angle = np.arctan2(y, x)
        turned = 3.5 * max(0, t - 0.7) + 1.8 * max(0, t - 0.7) * ease((t - 0.7) / 0.9)
        disc = far < 1
        groove = 0.5 + 0.5 * np.sin(far * size * 5.2 + 0.7 * np.sin(angle - turned))
        shine = np.clip(np.cos(2 * (angle - 0.85)), 0, 1) ** 10 + 0.45 * np.clip(np.cos(2 * (angle + 0.5)), 0, 1) ** 16
        gaps = np.exp(-((((far * 5.5) % 1 - 0.5) / 0.05) ** 2)) * (far > 0.42)
        c.glow(disc * (far > 0.36) * (0.05 + 0.10 * groove + shine * (0.22 + 0.30 * groove)) * (1 - 0.6 * gaps), self.white)
        c.glow(disc * (far > 0.36) * shine * 0.25, self.a)
        c.glow(np.exp(-(((far - 1) / 0.012) ** 2)) * 0.5, self.white)
        label = far < 0.34
        stripes = np.sin((angle - turned) * 3) > 0
        c.glow(label * (far > 0.045) * (0.45 + 0.25 * stripes), np.where(stripes[..., None], self.a, self.b))
        c.glow(np.exp(-(((far - 0.34) / 0.02) ** 2)) * 0.7, self.b)
        sx = c.x + 0.55 * size + 1.5 * size * ease((t - 0.7) / 0.7) + 0.1 * size
        sleeve = (np.abs(sx) < 1.02 * size) & (np.abs(y) < 1.02 * size)
        art = fbm(sx * 0.11 + 7, y * 0.11 + 3)
        c.cover(sleeve * 1.0, self.a * 0.10 + self.b * 0.05)
        c.glow(sleeve * (0.10 + 0.5 * ss(0.45, 0.7, art) * (np.sin(sx * 0.5 + art * 9) > 0)), self.b * 0.7 + self.a * 0.3)
        c.glow(sleeve * ((np.abs(sx) > 1.02 * size - 0.6) | (np.abs(y) > 1.02 * size - 0.7)) * 0.6, self.a)
        down = ease((t - 1.5) / 0.7)
        if t > 0.9:
            px, py = cx + 1.35 * size, cy - 0.85 * size
            swing = 2.28 - 0.50 * (1 - down)
            reach = 1.40 * size
            tip = np.array([px + reach * cos(swing), py + reach * sin(swing)])
            joint = np.array([px + reach * 0.8 * cos(swing - 0.07), py + reach * 0.8 * sin(swing - 0.07)])
            shown = ease((t - 0.9) / 0.3)
            for off in (0, 0.35):
                c.path([(px + off, py), joint + off, tip], self.white * 0.75 * shown)
            pivot = np.hypot(c.x - px, c.y - py)
            c.glow(shown * (np.exp(-(((pivot - 0.09 * size) / 0.5) ** 2)) + (pivot < 0.05 * size)) * 0.7, self.white)
            if t > 2.2:
                ring = np.hypot(c.x - tip[0], c.y - tip[1]) / c.tall
                beat = (t - 2.2) * 1.15
                pulse = (
                    np.exp(-(((((ring - beat * 0.5) * 5.5) % 1 - 0.5) / 0.06) ** 2)) * (ring < beat * 0.55) * np.exp(-ring * 2.3)
                )
                c.glow(pulse * 0.42 * ~disc, self.b)
        lit, across, _ = c.word(self.name, y=0.33 * c.tall, wide=0.46, tall=0.18, x=0.24 * c.width)
        shown = ease((t - 2.2) / 0.5)
        level = 0.55 + 0.45 * np.abs(np.sin(across * 21 + t * 9) * np.sin(across * 8 - t * 5))
        c.cover(lit * shown * 0.85, np.zeros(3, np.float32))
        c.glow(lit * shown * level, self.a * (1 - across[..., None]) + self.b * across[..., None])


class Tuning(Film):
    seconds = 4.4
    line_at = 0.27

    def paint(self, c, t):
        lock = ease((t - 0.7) / 1.6)
        hunt = (1 - lock) * (0.6 + 0.4 * sin(t * 9))
        step = int(t * 22)
        static = noise(c.x * 3.1 + step * 37.7, c.y * 2.3 + step * 11.3)
        band = 0.6 + 0.4 * np.sin(c.y * 0.5 - t * 6)
        c.glow(ss(0.62, 1.0, static) * hunt * band * 0.75, self.white * 0.5 + self.a * 0.5)
        for size, power in ((c.width / 10, 0.12),):
            grid = np.maximum(
                np.exp(-((((c.x / size + 0.5) % 1 - 0.5) / 0.012) ** 2)), np.exp(-((((c.y / size + 0.5) % 1 - 0.5) / 0.012) ** 2))
            )
            c.glow(grid * power * ease(t / 0.6), self.a)
        wobble = (noise(c.x * 0.35 + t * 31, np.full_like(c.x, step * 0.7)) - 0.5) * 2 * (1 - lock)
        across = c.x / c.width
        envelope = np.cos(np.clip(across * pi, -pi / 2, pi / 2)) ** 0.6
        for i, (rate, size, colour, power) in enumerate(
            ((5, 0.21, self.a, 0.95), (8, 0.13, self.b, 0.55), (13, 0.08, self.white, 0.35))
        ):
            wave = (
                np.sin(across * tau * rate + t * (5 + i * 2)) * size * c.tall * envelope * (0.35 + 0.65 * lock)
                + wobble * 0.3 * c.tall
            )
            slope = np.abs(np.gradient(wave[0])) * 2
            thick = 0.62 + 0.45 * slope[None]
            c.glow(np.exp(-(((c.y + 0.06 * c.tall - wave) / thick) ** 2)) * power * (1 - 0.55 * ease((t - 2.3) / 0.5)), colour)
        foot = 0.33 * c.tall
        ticks = (np.abs(c.y - foot) < np.where(np.floor((c.x / 2 + 500) % 5) == 0, 1.9, 0.8)) & (
            np.abs((c.x / 2) % 1 - 0.5) < 0.14
        )
        c.glow(ticks * (np.abs(across) < 0.4) * 0.5, self.white)
        place = (0.34 * sin(t * 3.1) * (1 - lock) - 0.02) * c.width
        c.glow(np.exp(-(((c.x - place) / 0.55) ** 2)) * (np.abs(c.y - foot) < 3.0) * 1.2, self.b)
        lit, u, v = c.word(self.name, y=-0.06 * c.tall, wide=0.78, tall=0.26)
        k = ease((t - 1.8) / 0.5)
        if k:
            torn = np.roll(lit, 0, 1)
            if k < 1:
                rng = np.random.default_rng(step)
                torn = lit.copy()
                for row in range(0, c.rows, 3):
                    torn[row : row + 3] = np.roll(lit[row : row + 3], int(rng.integers(-14, 15) * (1 - k)), 1)
            c.cover(torn * k * 0.9, np.zeros(3, np.float32))
            c.glow(torn * k * (0.8 + 0.2 * np.sin(v * 40 - t * 8)), self.a * 0.8 + self.white * 0.3)


class Strings(Film):
    seconds = 4.6
    line_at = 0.35

    def setup(self, rng):
        lines = rng.permutation(np.arange(16) % 5)
        self.notes = [(0.55 + i * 0.165, int(lines[i % 16])) for i in range(34)]

    def paint(self, c, t):
        gap, bar = 0.085 * c.tall, -0.30 * c.width
        middle = 0.08 * c.tall
        for line in range(5):
            swing = np.zeros_like(c.x)
            for when, on in self.notes:
                if on == line and t > when:
                    age = t - when
                    swing = swing + 0.9 * np.exp(-age * 3.2) * np.sin(age * 46) * np.exp(
                        -(((c.x - bar) / (6 + age * 90)) ** 2)
                    ) * np.cos((c.x - bar) * 0.10)
            y = middle + (line - 2) * gap + swing * gap * 0.45
            c.glow(
                np.exp(-(((c.y - y) / 0.42) ** 2)) * (0.30 + 0.9 * np.clip(np.abs(swing), 0, 1)) * ss(-0.5, 0.2, t - 0.1 * line),
                self.white * 0.6 + self.a * 0.5,
            )
        c.glow(np.exp(-(((c.x - bar) / 0.5) ** 2)) * (np.abs(c.y - middle) < gap * 2.7) * 0.9, self.b)
        before = None
        for i, (when, line) in enumerate(self.notes):
            x, y = bar + (when - t) * 0.52 * c.width, middle + (line - 2) * gap
            if abs(x) > c.width * 0.6:
                before = (x, y)
                continue
            colour = self.b if i % 3 == 0 else self.a
            hit = max(0.0, 1 - abs(t - when) / 0.14)
            head = ((c.x - x) * 0.92 + (c.y - y) * 0.35) ** 2 / (0.036 * c.tall) ** 2 + (
                (c.y - y) * 0.95 - (c.x - x) * 0.30
            ) ** 2 / (0.026 * c.tall) ** 2 / 1.0
            c.cover((head < 1) * 1.0, colour * (0.75 + 0.8 * hit))
            partner = middle + (self.notes[i ^ 1][1] - 2) * gap
            top = min(y, partner) - 1.5 * gap
            c.path([(x + 0.033 * c.tall, y), (x + 0.033 * c.tall, top)], colour * 0.7)
            if before is not None and i % 2:
                c.path([(before[0] + 0.033 * c.tall, top), (x + 0.033 * c.tall, top)], colour * 0.9)
            before = (x, y)
            if hit:
                ring = np.hypot(c.x - x, c.y - y)
                c.glow(np.exp(-(((ring - (1 - hit) * 9) / 0.9) ** 2)) * hit, self.white)
        lit, u, v = c.word(self.name, y=-0.30 * c.tall, wide=0.62, tall=0.20)
        letters = len(self.name)
        for i in range(letters):
            when = self.notes[i * 2 % 16][0] + 0.05
            if t > when:
                mine = lit & (np.floor(u * (letters * 6 - 1) / 6) == i)
                c.glow(mine * (0.62 + 1.0 * np.exp(-(t - when) * 6)), self.b if i % 2 else self.a)


class Horizon(Film):
    seconds = 4.7
    line_at = 0.05

    def setup(self, rng):
        self.towers = rng.random((400, 2)).astype(np.float32)

    def paint(self, c, t):
        away = ease((t - 1.6) / 0.9)
        horizon = -0.02 * c.tall
        if away > 0:
            below = c.y > horizon
            depth = 0.20 * c.tall / np.maximum(c.y - horizon, 0.12)
            world = c.x * depth / (0.20 * c.tall)
            moved = depth + t * 5.5
            row = np.exp(-(((moved % 1 - 0.5) / (0.035 + 0.02 * depth)) ** 2))
            week = np.floor(moved) % 7 == 0
            lanes = np.exp(-((((world * 1.6) % 1 - 0.5) / (0.03 + 0.012 * depth)) ** 2))
            fade = np.exp(-depth / 5) * below * away
            c.glow(fade * row * np.where(week, 1.0, 0.45), self.b)
            c.glow(fade * lanes * 0.30, self.b)
            for step in range(26, 0, -1):
                d = step * 0.62 - (t * 5.5 % 0.62)
                if d < 0.35:
                    continue
                index = int(step + t * 5.5 // 0.62) % 400
                for side in (-1, 1):
                    high = (0.15 + 0.85 * self.towers[index, (side + 1) // 2]) * 0.55
                    left = side * 1.25 / d * 0.20 * c.tall
                    wide = 0.32 / d * 0.20 * c.tall
                    ground = horizon + 0.20 * c.tall / d
                    tower = (np.abs(c.x - left) < wide) & (c.y < ground) & (c.y > ground - high / d * 0.20 * c.tall)
                    c.cover(tower * min(1, away * 1.2) * 0.96, self.a * np.exp(-d / 6) * (0.75 if side < 0 else 0.5))
            sun = np.hypot(c.x, (c.y - horizon + 0.10 * c.tall))
            stripes = (np.abs((c.y / 2.4 + t) % 1 - 0.5) > 0.16) | (c.y < horizon - 0.16 * c.tall)
            c.glow((sun < 0.24 * c.tall) * ~below * stripes * away * 0.60, self.a * 0.7 + self.b * 0.3)
            c.glow(np.exp(-(((c.y - horizon) / 0.7) ** 2)) * away * 0.9, self.white * 0.5 + self.a * 0.5)
        if away < 1:
            size = 0.40 * c.tall * (1 + 9 * ease((t - 1.5) / 0.9) ** 2)
            far, angle = np.hypot(c.x, c.y) / size, np.arctan2(c.x, -c.y)
            gone = 1 - away
            c.glow(np.exp(-(((far - 1) / 0.022) ** 2)) * gone, self.white * 0.5 + self.a * 0.5)
            hour = np.abs(((angle / tau * 12) + 0.5) % 1 - 0.5) < 0.05
            minute = np.abs(((angle / tau * 60) + 0.5) % 1 - 0.5) < 0.12
            c.glow((hour & (far > 0.80) & (far < 0.95)) * gone, self.white)
            c.glow((minute & (far > 0.90) & (far < 0.95)) * gone * 0.5, self.white)
            wound = 1.2 * t + 2.6 * t**3
            for reach, turned, colour, wide in ((0.52, wound / 6, self.a, 0.075), (0.78, wound * 2, self.b, 0.05)):
                off = np.abs(np.sin(angle - turned)) * far
                ahead = np.cos(angle - turned) > 0
                c.glow((ahead & (far < reach)) * np.exp(-((off / wide) ** 2)) * gone**3 * 1.1, colour)
                trail = ((turned - angle) % tau) / tau
                c.glow((far < reach) * np.exp(-trail * 9) * gone**3 * 0.22, colour)
            c.glow((far < 0.06) * gone**3, self.white)
        lit, u, v = c.word(self.name, y=-0.27 * c.tall + 0.20 * c.tall * (1 - ease((t - 2.4) / 0.7)), wide=0.62, tall=0.20)
        k = ease((t - 2.4) / 0.6)
        if k:
            sky = c.y < horizon - 0.4
            c.cover(lit * sky * k * 0.9, np.zeros(3, np.float32))
            c.glow(lit * sky * k, self.white * (0.85 * (1 - v)[..., None]) + self.a * (0.35 + 0.65 * v)[..., None])


class Corridor(Film):
    seconds = 5.0
    line_at = 0.24

    def paint(self, c, t):
        length = 13.0
        walk = ease(t / 3.4)
        camera = walk * (length - 1.55)
        bob = 0.02 * sin(t * 9) * (1 - ease((t - 2.8) / 0.6))
        lens = 0.62 * c.tall
        dx, dy = c.x / lens, c.y / lens + 0.0
        half, up, floor = 1.0, -0.62 - bob, 0.58 - bob
        to_wall = half / np.maximum(np.abs(dx), 1e-4)
        to_flat = np.where(dy < 0, up, floor) / np.where(np.abs(dy) < 1e-4, 1e-4, dy)
        to_end = length - camera
        z = np.minimum(np.minimum(to_wall, to_flat), to_end)
        wall = (to_wall <= to_flat) & (to_wall < to_end)
        end = (to_end <= to_wall) & (to_end <= to_flat)
        ground = ~wall & ~end & (dy > 0)
        roof = ~wall & ~end & (dy <= 0)
        along = z + camera
        high = dy * z
        fog = np.exp(-z / 5.5)
        lamp = 0.35 + 0.65 * np.exp(-((((along + 1) % 2 - 1) / 0.42) ** 2))
        c.glow(wall * fog * (0.15 + 0.16 * lamp * np.clip(1 - np.abs(high + 0.1) * 0.9, 0, 1)), self.b * 0.5 + self.a * 0.5)
        spot = (along + 1) % 2 - 1
        index = np.floor((along + 1) / 2) * 2 + (dx > 0)
        inside = np.maximum(np.abs(spot) / 0.52, np.abs(high + 0.08) / 0.30)
        c.glow(wall * fog * ((inside > 1) & (inside < 1.16)) * 1.15, self.a)
        art = fbm(spot * 3 + index * 17.3, high * 4 + index * 5.1)
        kind = (index % 4)[..., None]
        paints = np.where(
            kind < 1, self.a, np.where(kind < 2, self.b, np.where(kind < 3, self.white, self.a * 0.5 + self.b * 0.5))
        )
        shapes = np.where(
            index % 3 == 0,
            np.sin(art * 26),
            np.where(index % 3 == 1, np.cos(np.hypot(spot, high) * 24 + index), np.sin(spot * 14 + art * 9)),
        )
        c.glow(wall * fog * (inside < 0.92) * (0.18 + 0.55 * ss(0.0, 0.6, shapes)) * lamp, paints)
        across = dx * z
        boards = np.exp(-((((across * 4) % 1 - 0.5) / 0.06) ** 2)) * (z < 5)
        c.glow(
            ground * fog * (0.13 + 0.42 * lamp * np.exp(-((across / 0.7) ** 2))) * (1 - 0.5 * boards), self.a * 0.8 + self.b * 0.2
        )
        c.glow(roof * fog * (0.05 + 0.55 * np.exp(-(((spot) / 0.10) ** 2)) * (np.abs(across) < 0.35)), self.white)
        for edge in (np.abs(to_wall - to_flat) / np.maximum(z, 0.2),):
            c.glow(~end * np.exp(-((edge / 0.03) ** 2)) * fog * 0.35, self.a)
        c.glow(
            end * (0.10 + 0.22 * np.exp(-(((c.y / lens * to_end + 0.2) / 0.5) ** 2))) * min(1, 3.5 / to_end),
            self.a * 0.6 + self.b * 0.3,
        )
        lit, u, v = c.word(self.name, y=-0.05 * c.tall, wide=0.60 * min(1, 1.55 / to_end), tall=0.28 * min(1, 1.55 / to_end))
        c.cover(lit * end * 0.9, np.zeros(3, np.float32))
        c.glow(lit * end * (0.65 + 0.6 * np.exp(-(((u - (t - 3.2) * 1.3) / 0.08) ** 2))), self.a * 0.7 + self.white * 0.45)


class Gathering(Film):
    seconds = 4.0
    line_at = 0.20

    def __init__(self, colours, name, line, facts=list, streams=()):
        self.streams = [tone(colour) for colour in streams] or None
        super().__init__(colours, name, line, facts)

    def setup(self, rng):
        from .light import lettering

        dots = lettering(self.name)
        row, column = np.nonzero(dots)
        fine = 6
        spread = rng.random((len(row) * fine * fine, 2))
        self.home = np.column_stack(
            [np.repeat(column, fine * fine) + spread[:, 0] - dots.shape[1] / 2, np.repeat(row, fine * fine) + spread[:, 1] - 3.5]
        ).astype(np.float32)
        count = len(self.home)
        streams = self.streams or [self.a, self.b]
        self.owner = np.argsort(np.argsort(self.home[:, 0] + rng.random(count) * 0.5)) * len(streams) // count
        self.colour = np.stack([streams[i] for i in self.owner])
        self.late = rng.random(count).astype(np.float32)
        self.angle = (self.owner / len(streams) * tau + rng.normal(0, 0.10, count)).astype(np.float32)
        self.far = (0.55 + 0.35 * rng.random(count)).astype(np.float32)

    def paint(self, c, t):
        size = min(c.width * 0.62 / 35, c.tall * 0.34 / 7)
        k = np.clip((t - 0.45 - self.late * 0.9) / 1.15, 0, 1)
        k = k * k * (3 - 2 * k)
        turned = self.angle + t * 1.5 + (1 - k) * 2.2
        reach = self.far * c.tall * 0.55 * (1 - 0.15 * np.sin(t * 3 + self.owner))
        ring = np.column_stack([np.cos(turned) * reach * 1.5, np.sin(turned) * reach * 0.8])
        goal = self.home * size
        goal[:, 1] -= 0.04 * c.tall
        swirl = (1 - k)[:, None]
        place = ring * swirl + goal * (1 - swirl)
        settled = k > 0.985
        glow = np.where(settled, 0.17, 0.30 * ease(t / 0.4))[:, None]
        c.dots(place[:, 0], place[:, 1], self.colour * glow)
        burst = t - 2.45
        if burst > 0:
            ring = np.hypot(c.x / 1.6, c.y + 0.04 * c.tall)
            c.glow(np.exp(-(((ring - burst * 1.1 * c.tall) / 2.4) ** 2)) * np.exp(-burst * 2.2) * 0.75, self.white)
            lit, u, _ = c.word(self.name, y=-0.04 * c.tall, wide=size * 35 / c.width, tall=1)
            sweep = np.exp(-(((u - burst * 0.95) / 0.06) ** 2))
            c.glow(lit * (0.12 + 0.8 * sweep), self.white)


FILMS = {
    "studio": Gathering,
    "laboratory": Reaction,
    "atlas": Globe,
    "blueprint": Draughting,
    "archive": Needle,
    "frequencies": Tuning,
    "composer": Strings,
    "timeline": Horizon,
    "museum": Corridor,
}
