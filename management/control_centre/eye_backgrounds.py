"""Moving scenes behind the eye. Each returns (light, characters) at one value per character cell.

They stay dim, so the eye and the bot's status colour come first. `characters` is usually None; code
rain uses it to place its own letters.
"""

from __future__ import annotations

import math
from functools import lru_cache
from math import tau

import numpy as np

from .eye_text import fbm, hashed, noise, ss

VIOLET = np.array([0.46, 0.30, 0.86], np.float32)
BLUE = np.array([0.20, 0.42, 0.90], np.float32)
EMBER = np.array([1.0, 0.46, 0.14], np.float32)
PALE = np.array([0.80, 0.82, 1.0], np.float32)


@lru_cache(maxsize=4)
def _grid(width, height, aspect):
    x = (np.arange(width, dtype=np.float32)[None, :] + 0.5 - width / 2)
    y = (np.arange(height, dtype=np.float32)[:, None] + 0.5 - height / 2) * aspect
    return np.broadcast_arrays(x, y)


def _points(width, height, x, y, light, colour):
    """Light single cells. Points off the edge are dropped."""
    picture = np.zeros((height, width, 3), np.float32)
    column, row = np.floor(x).astype(int), np.floor(y).astype(int)
    seen = (column >= 0) & (column < width) & (row >= 0) & (row < height)
    np.maximum.at(picture, (row[seen], column[seen]), (np.asarray(light)[..., None] * colour)[seen])
    return picture


def _sky(width, height, t, count, salt=0):
    """Stars that twinkle in place, in a few sizes and colours."""
    i = np.arange(count)
    size = hashed(i, 3 + salt) ** 3
    twinkle = 0.65 + 0.35 * np.sin(t * (0.6 + 2.2 * hashed(i, 5)) + 40 * hashed(i, 7))
    tint = PALE + (np.array([1.0, 0.72, 0.60], np.float32) - PALE) * (hashed(i, 9) > 0.8)[..., None]
    return _points(width, height, hashed(i, 1 + salt) * width, hashed(i, 2 + salt) * height,
                   (0.12 + 0.55 * size) * twinkle, tint)


def stars(width, height, aspect, t, tone):
    picture = _sky(width, height, t, max(20, width * height // 34))
    x, y = _grid(width, height, aspect)
    drift = fbm(x / 34 + t * 0.010 + 5, y / 34 + 9, 3)
    picture = picture + VIOLET * (0.13 * ss(0.48, 0.85, drift))[..., None]
    # A shooting star every few seconds, always on a new path.
    number = math.floor(t / 7)
    life = (t - number * 7) / 0.9
    if life < 1:
        start_x, start_y = float(hashed(number, 11)) * width * 0.8, float(hashed(number, 12)) * height * 0.4
        trail = np.linspace(0, 1, 26)
        picture = np.maximum(picture, _points(
            width, height, start_x + (life + 0.35 * trail - 0.35) * width * 0.4,
            start_y + (life + 0.35 * trail - 0.35) * height * 0.35, 0.85 * trail ** 2 * math.sin(life * math.pi), PALE))
    return picture, None


def warp(width, height, aspect, t, tone):
    """Flying forwards through stars, which stretch as they pass."""
    i = np.arange(max(60, width * height // 22))
    angle, spread = hashed(i, 1) * tau, 0.15 + hashed(i, 2)
    speed = 0.22 + 0.10 * hashed(i, 4)
    picture = np.zeros((height, width, 3), np.float32)
    for lag in (0.0, 0.012, 0.024, 0.036):
        depth = 1.02 - (t * speed + hashed(i, 3) - lag) % 1
        far = spread / depth * width * 0.16
        picture = np.maximum(picture, _points(
            width, height, width / 2 + np.cos(angle) * far, height / 2 + np.sin(angle) * far / aspect,
            np.clip(1.05 - depth, 0, 1) ** 2 * (0.75 - 14 * lag), PALE * 0.75 + tone * 0.25))
    return picture, None


def nebula(width, height, aspect, t, tone):
    x, y = _grid(width, height, aspect)
    u, v = x / 30 + 20, y / 30 + 20
    bend = fbm(u + t * 0.035, v - t * 0.02, 3)
    cloud = fbm(u + 2.4 * bend, v + 1.9 * bend + t * 0.03, 4)
    glow = ss(0.40, 0.80, cloud)
    hue = ss(0.35, 0.65, bend)[..., None]
    picture = (VIOLET * (1 - hue) + (0.5 * tone + 0.5 * BLUE) * hue) * (0.52 * glow ** 1.3)[..., None]
    return picture + _sky(width, height, t, width * height // 60) * (1 - 0.6 * glow[..., None]), None


def aurora(width, height, aspect, t, tone):
    x, y = _grid(width, height, aspect)
    picture = _sky(width, height, t, width * height // 50) * 0.8
    top = y / (height * aspect) + 0.5  # 0 at the top, 1 at the bottom
    for i, colour in enumerate((0.75 * tone + np.array([0.02, 0.22, 0.10], np.float32), VIOLET, 0.5 * tone + 0.5 * BLUE)):
        fold = 0.34 + 0.15 * i + 0.11 * np.sin(x / 19 + t * (0.28 + 0.07 * i) + i * 2) + 0.06 * np.sin(x / 8 - t * 0.4 + i)
        rays = 0.45 + 0.55 * noise(x / 1.7 + 9 * i + 50 + 2 * np.sin(t * 0.3 + x / 30), np.full_like(x, t * 0.25 + i))
        above = fold - top
        curtain = np.where(above > 0, np.exp(-above / 0.16), np.exp(above / 0.018))
        picture = picture + colour * (0.46 * curtain * rays)[..., None]
    return picture, None


CODE = np.array(list("01<>[]{}/\\|=+*:;.%#$&@?!^~abcdefxyz"))


def rain(width, height, aspect, t, tone):
    """Falling code, in the bot's status colour."""
    column = np.arange(width)
    row = np.arange(height)[:, None]
    picture = np.zeros((height, width, 3), np.float32)
    for layer in (0, 1):
        used = hashed(column, 20 + layer) > 0.45
        speed, length = 4 + 9 * hashed(column, 21 + layer), 6 + 16 * hashed(column, 22 + layer)
        cycle = height + length + 12 * hashed(column, 23 + layer)
        behind = (t * speed + 97 * hashed(column, 24 + layer)) % cycle - row
        tail = np.where((behind >= 0) & (behind < length), 1 - behind / length, 0) * used
        head = (behind >= 0) & (behind < 1) & used
        picture = np.maximum(picture, tone * (0.50 * tail ** 1.4)[..., None] + (0.45 * head)[..., None])
    picks = (hashed(column + row * 61, 30) * 997 + np.floor(t * 2.5 + 9 * hashed(column + row * 17, 31))).astype(int)
    return picture, CODE[picks % len(CODE)]


def embers(width, height, aspect, t, tone):
    x, y = _grid(width, height, aspect)
    low = y / (height * aspect) + 0.5
    heat = fbm(x / 14 + 7, y / 12 + t * 0.9, 3) * ss(0.45, 1.15, low)
    picture = np.array([0.80, 0.18, 0.06], np.float32) * (0.60 * heat)[..., None]
    i = np.arange(max(24, width * height // 40))
    age = (t * (0.07 + 0.11 * hashed(i, 1)) + hashed(i, 2)) % 1
    sway = np.sin(t * (0.8 + hashed(i, 4)) + 30 * hashed(i, 5)) * 3 * (0.3 + age)
    spark = _points(width, height, hashed(i, 3) * width + sway, (1.05 - 1.1 * age) * height,
                    (1 - age) ** 0.7 * (0.35 + 0.55 * hashed(i + np.floor(t * 6).astype(int), 6)), EMBER)
    return np.maximum(picture, spark), None


def grid(width, height, aspect, t, tone):
    """A neon floor running to the horizon under a low, banded sun."""
    x, y = _grid(width, height, aspect)
    y = y / (height * aspect / 2)
    x = x / (height * aspect / 2)
    horizon = 0.18
    picture = _sky(width, height, t, width * height // 45) * (y < horizon)[..., None]
    sun = ss(1.02, 0.98, np.hypot(x, y - horizon + 0.30) / 0.80) * (y < horizon)
    sun = sun * (np.sin((y - horizon) * 38 * (1.4 + y)) > -0.35 - 1.2 * (horizon - y))
    picture = picture + (np.array([0.95, 0.30, 0.55], np.float32) * 0.30 * sun[..., None]) * (0.7 + 0.5 * (horizon - y))[..., None]
    depth = 0.20 / np.maximum(y - horizon, 0.012)
    floor = y > horizon
    blur = np.clip(depth * 0.10, 0.03, 0.5)
    across = np.abs((x * depth * 2.2 + 0.5) % 1 - 0.5)
    along = np.abs((depth * 2.2 + t * 0.9 + 0.5) % 1 - 0.5)
    lines = np.maximum(np.exp(-(across / blur) ** 2), np.exp(-(along / blur) ** 2)) * floor * np.exp(-depth * 0.16)
    picture = picture + (0.5 * tone + 0.5 * VIOLET) * (0.62 * lines)[..., None]
    return picture + VIOLET * (0.45 * np.exp(-((y - horizon) / 0.035) ** 2))[..., None], None


def tunnel(width, height, aspect, t, tone):
    """A spiral tunnel, brighter at its walls than at its far end."""
    x, y = _grid(width, height, aspect)
    far = np.hypot(x, y) + 1
    depth, angle = 26 / far, np.arctan2(y, x) / tau
    wall = noise(angle * 14 + 0, depth * 2.6 + t * 1.3, 14) * 0.6 + 0.4 * noise(angle * 30, depth * 6 + t * 2.2, 30)
    twist = 0.5 + 0.5 * np.sin(tau * (3 * angle + depth * 0.9 + t * 0.22))
    light = 0.55 * ss(0.30, 0.85, wall) * (0.35 + 0.65 * twist) * ss(0.0, 1.0, far / (0.45 * width))
    return (VIOLET * (1 - twist[..., None]) + (0.6 * tone + 0.4 * BLUE) * twist[..., None]) * light[..., None], None


def flash(t):
    """Lightning: how bright the storm's sky is now. The eye is lit by it too."""
    number = math.floor(t / 3.7)
    since = t - number * 3.7 - 2.4 * float(hashed(number, 40))
    if since < 0 or since > 0.7 or hashed(number, 41) < 0.35:
        return 0.0
    return math.exp(-since * 7) * (0.6 + 0.4 * math.cos(since * 55))


def storm(width, height, aspect, t, tone):
    x, y = _grid(width, height, aspect)
    top = y / (height * aspect) + 0.5
    cloud = fbm(x / 22 + t * 0.12 + 30, y / 13 + 11 + 1.4 * fbm(x / 30 - t * 0.05, y / 30, 2), 4)
    bright = flash(t)
    picture = np.array([0.34, 0.36, 0.56], np.float32) * ((0.40 + 1.3 * bright) * ss(0.32, 0.85, cloud) * ss(1.1, 0.1, top))[..., None]
    if bright > 0.12:
        number = math.floor(t / 3.7)
        rows = np.arange(int(height * 0.9))
        path = (0.12 + 0.76 * float(hashed(number, 42))) * width + np.cumsum((hashed(rows + number * 13, 43) - 0.5) * 4.2)
        bolt = _points(width, height, path, rows, np.full(rows.size, min(1.0, 1.3 * bright)), PALE)
        picture = np.maximum(picture, bolt)
    column, row = np.arange(width), np.arange(height)[:, None]
    fall = (row + 0.0 - t * (26 + 14 * hashed(column, 44)) + 80 * hashed(column, 45)) % (9 + 14 * hashed(column, 46))
    drop = (fall < 1.6) * (hashed(column, 47) > 0.35)
    return picture + np.array([0.40, 0.48, 0.70], np.float32) * (0.24 * drop)[..., None], None


def ripples(width, height, aspect, t, tone):
    """Rings spreading from the eye, like a signal going out."""
    x, y = _grid(width, height, aspect)
    far = np.hypot(x, y * 1.15) / (0.5 * width)
    wave = np.exp(-(((far * 2.6 - t * 0.45) % 1 - 0.5) / 0.055) ** 2)
    fine = 0.35 * np.exp(-(((far * 7.8 - t * 0.45) % 1 - 0.5) / 0.14) ** 2)
    grainy = 0.55 + 0.45 * noise(np.arctan2(y, x) / tau * 60, far * 8 - t * 0.6, 60)
    return (0.75 * tone + 0.25 * VIOLET) * (0.42 * (wave + fine) * grainy * ss(1.5, 0.35, far))[..., None], None


BACKGROUNDS = {fn.__name__: fn for fn in (stars, warp, nebula, aurora, rain, embers, grid, tunnel, storm, ripples)}
# Light each scene throws on the edges of the eye.
RIM = {"stars": VIOLET * 0.8, "warp": PALE * 0.5, "nebula": VIOLET, "aurora": np.array([0.2, 0.8, 0.6], np.float32),
       "embers": EMBER, "grid": np.array([0.9, 0.3, 0.6], np.float32), "tunnel": VIOLET, "storm": PALE * 0.6}


# The quieter scenes are lifted so they read on a dim screen.
GAIN = {"stars": 1.5, "warp": 1.5, "nebula": 1.5, "aurora": 1.25, "tunnel": 1.7, "storm": 1.6, "grid": 1.35, "ripples": 1.3}


def draw(name, width, height, aspect, t, tone):
    picture, letters = BACKGROUNDS[name](width, height, aspect, t, np.array(tone, np.float32))
    return picture * GAIN.get(name, 1.0), letters


def rim_light(name, tone):
    return RIM.get(name, 0.5 * np.array(tone, np.float32) + 0.35 * VIOLET)
