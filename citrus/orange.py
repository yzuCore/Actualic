"""The Citrus orange: a lit, turning ASCII orange with a leaf, a face and moods. Needs numpy and rich."""

import math

import numpy as np
from rich.text import Text

RAMP = " .,:;=+*oO#@"
RADIUS = 0.74
LIGHT = np.array([-0.45, 0.55, 0.75]) / np.linalg.norm([-0.45, 0.55, 0.75])
PEEL, SHADOW, SHINE = np.array([255, 146, 28]), np.array([110, 38, 4]), np.array([255, 236, 190])
LEAF, LEAF_DARK, STEM = np.array([118, 214, 88]), np.array([38, 110, 40]), np.array([120, 78, 40])
FACE, JUICE, SPARK, BLUSH = np.array([52, 22, 6]), np.array([255, 196, 48]), np.array([255, 245, 150]), np.array([255, 96, 70])
MOOD_SECONDS = {"happy": 1.6, "oops": 2.6, "wink": 1.0, "busy": 999.0}


class Orange:
    """Keeps the orange's mood. draw() returns one rich Text per row."""

    def __init__(self, reduced_motion=False):
        self.reduced_motion = reduced_motion
        self.mood, self.since = "idle", 0.0

    def feel(self, mood, now):
        self.mood, self.since = mood, now

    def current(self, now):
        if self.mood != "idle" and now - self.since > MOOD_SECONDS.get(self.mood, 0):
            self.mood = "idle"
        return self.mood, now - self.since

    def draw(self, width, height, now, aspect=2.0):
        mood, age = self.current(now)
        return draw(width, height, now, mood, age, aspect, self.reduced_motion)


def draw(width, height, t, mood="idle", age=0.0, aspect=2.0, still=False):
    width, height = max(width, 4), max(height, 4)
    chars = np.full((height, width), " ", dtype="<U1")
    rgb = np.zeros((height, width, 3))
    cols, rows = np.meshgrid(np.arange(width), np.arange(height))
    x = (cols - width / 2 + 0.5) * (2 / height) / aspect
    y = (height / 2 - rows - 0.5) * (2 / height)

    # How the body moves: a bob when idle, a springy squish when happy, a shake when something went wrong.
    sx = sy = 1.0
    dx = dy = 0.0
    if not still:
        dy = 0.03 * math.sin(t * 1.6) - 0.06
        if mood == "happy":
            spring = 0.16 * math.sin(age * 15) * math.exp(-age * 2.6)
            sx, sy = 1 + spring, 1 - spring
        elif mood == "oops":
            dx = 0.035 * math.sin(age * 45) * math.exp(-age * 3)
    bx, by = (x - dx) / sx, (y - dy) / (sy * 0.95)  # a little wider than tall, like a real orange
    r2 = bx ** 2 + by ** 2
    body = r2 <= RADIUS ** 2

    z = np.sqrt(np.clip(RADIUS ** 2 - r2, 0, None))
    nx, ny, nz = bx / RADIUS, by / RADIUS, z / RADIUS
    spin = 0.0 if still else t * (2.4 if mood == "busy" else 0.5)
    tx, tz = nx * math.cos(spin) + nz * math.sin(spin), -nx * math.sin(spin) + nz * math.cos(spin)
    lon, lat = np.arctan2(tx, tz), np.arcsin(np.clip(ny, -1, 1))
    dimples = np.sin(lon * 23 + np.sin(lat * 7)) * np.sin(lat * 29) + 0.5 * np.sin(lon * 41 + lat * 13)
    light = np.clip(nx * LIGHT[0] + ny * LIGHT[1] + nz * LIGHT[2], 0, 1)
    shine = np.clip(2 * light * nz - LIGHT[2], 0, 1) ** 24
    level = np.clip(0.16 + 0.78 * light + 0.07 * dimples, 0, 1)
    colour = SHADOW + (PEEL - SHADOW) * level[..., None] + (SHINE - PEEL) * (shine[..., None] * 0.85)
    index = np.clip((level * (len(RAMP) - 2)).astype(int) + 1, 1, len(RAMP) - 1)
    lit = np.array(list(RAMP))[index]
    lit[shine > 0.35] = "@"
    chars[body], rgb[body] = lit[body], colour[body]

    _leaf(chars, rgb, x, y, dx, dy, sy, t, still)
    _face(chars, rgb, bx, by, body, mood, age, t, still)
    if mood == "oops" and not still:
        _juice(chars, rgb, x, y, dx, dy, sy, age)
    if mood == "happy" and not still:
        _sparkles(chars, rgb, x, y, age)
    return _texts(chars, rgb)


def _leaf(chars, rgb, x, y, dx, dy, sy, t, still):
    top = dy + RADIUS * 0.95 * sy
    stem = (np.abs(x - dx) < 0.03) & (y > top - 0.02) & (y < top + 0.1)
    chars[stem], rgb[stem] = "|", STEM
    sway = 0.0 if still else 0.12 * math.sin(t * 2.1)
    angle = 0.42 + sway
    lx, ly = x - (dx + 0.2), y - (top + 0.1)
    u = lx * math.cos(angle) + ly * math.sin(angle)
    v = -lx * math.sin(angle) + ly * math.cos(angle)
    leaf = (u / 0.22) ** 2 + (v / 0.075) ** 2 <= 1
    vein = leaf & (np.abs(v) < 0.018)
    chars[leaf], rgb[leaf] = "%", LEAF
    chars[vein], rgb[vein] = "~", LEAF_DARK


def _face(chars, rgb, bx, by, body, mood, age, t, still):
    blink = not still and (t % 4.3) < 0.14
    for side in (-1, 1):
        ex, ey = bx - side * 0.22, by - 0.08
        eye = body & ((ex / 0.075) ** 2 + (ey / 0.12) ** 2 <= 1)
        if mood == "happy" or (mood == "wink" and side == 1):
            arc = body & (np.abs(ey + 3.5 * ex ** 2 - 0.03) < 0.05) & (np.abs(ex) < 0.1)
            chars[arc], rgb[arc] = "^", FACE
        elif mood == "oops":
            cross = body & (np.abs(ex) < 0.09) & (np.abs(ey) < 0.1) & (
                (np.abs(ex - ey * 0.8) < 0.04) | (np.abs(ex + ey * 0.8) < 0.04))
            chars[cross], rgb[cross] = "x", FACE
        elif blink:
            line = body & (np.abs(ey) < 0.05) & (np.abs(ex) < 0.09)
            chars[line], rgb[line] = "-", FACE
        else:
            chars[eye], rgb[eye] = "█", FACE
            glint = eye & (ex < -0.015) & (ey > 0.04)
            chars[glint], rgb[glint] = "'", SHINE
        cheek = body & (((bx - side * 0.4) / 0.1) ** 2 + ((by + 0.2) / 0.06) ** 2 <= 1)
        chars[cheek], rgb[cheek] = ":", BLUSH
    mx, my = bx, by + 0.28
    if mood == "busy":
        mouth = body & ((mx / 0.09) ** 2 + (my / 0.11) ** 2 <= 1)
        chars[mouth], rgb[mouth] = "o", FACE
        return
    width, curve = {"happy": (0.24, 3.2), "oops": (0.16, -3.0)}.get(mood, (0.17, 2.6))
    mouth = body & (np.abs(mx) < width) & (np.abs(my - curve * mx ** 2 + (0.03 if curve > 0 else -0.06)) < 0.06)
    chars[mouth], rgb[mouth] = "▀" if mood == "oops" else "▄", FACE


def _juice(chars, rgb, x, y, dx, dy, sy, age):
    bottom = dy - RADIUS * 0.95 * sy
    for offset, delay in ((-0.18, 0.0), (0.06, 0.35), (0.22, 0.8), (-0.05, 1.2)):
        fall = age - delay
        if fall < 0:
            continue
        cy = bottom - 0.05 - 0.9 * fall ** 2
        drop = ((x - dx - offset) / 0.03) ** 2 + ((y - cy) / 0.06) ** 2 <= 1
        chars[drop], rgb[drop] = "o", JUICE


def _sparkles(chars, rgb, x, y, age):
    for i in range(7):
        angle = i * 0.9 + age * 1.5
        reach = 0.82 + 0.25 * age
        spot = (np.abs(x - math.cos(angle) * reach) < 0.025) & (np.abs(y - math.sin(angle) * reach * 0.9) < 0.05)
        chars[spot], rgb[spot] = "*", SPARK


def _texts(chars, rgb):
    out = []
    colours = rgb.astype(int)
    for row in range(chars.shape[0]):
        text, run, style = Text(), "", None
        for col in range(chars.shape[1]):
            char = chars[row, col]
            here = None if char == " " else "#{:02x}{:02x}{:02x}".format(*colours[row, col])
            if here != style and run:
                text.append(run, style=style)
                run = ""
            style = here
            run += char
        if run:
            text.append(run, style=style)
        out.append(text)
    return out
