"""The shapes the eye can take. Each form lights a small 3D scene and returns (picture, coverage).

Every scene shares one key light, a wet cornea that mirrors a window, and an iris that sits below
the cornea, so it slides against the surface as the eye turns. Lengths are in units of half the
eye's width; x runs right and y runs down.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from math import tau

import numpy as np

from .eye_text import fbm, hashed, noise, ss
from .eye_themes import SHADERS, ring

BLACK = np.zeros(3, np.float32)
WHITE = np.array([1.0, 0.98, 1.0], np.float32)
SCAN = np.array([0.72, 0.56, 1.0], np.float32)
KEY = np.array([-0.46, -0.60, 0.65])
KEY = tuple(float(v) for v in KEY / np.linalg.norm(KEY))
IRIS_SCALE = {"sentinel": 0.94, "eclipse": 0.96, "oracle": 1.03, "binary": 1.06}


def rgb(*values):
    return np.array(values, np.float32)


def mix(a, b, k):
    return a + (b - a) * k[..., None]


def wrap(facing, colour=(0.42, 0.28, 0.24)):
    """Light that bleeds a little past the shadow line, reddest first, as it does through skin."""
    soft = np.array(colour, np.float32)
    return np.clip((facing[..., None] + soft) / (1 + soft), 0, 1)


@dataclass(frozen=True)
class Scene:
    """One frame's grid and everything the forms need to light it."""

    X: np.ndarray  # (1, columns) pixel centres, in character widths
    Y: np.ndarray  # (rows, 1)
    width: int
    height: int  # both in character widths, so shapes stay round
    look: object
    t: float
    rim: np.ndarray  # colour of the light from behind, taken from the background

    @property
    def detail(self):
        return self.look.detail


# Eyeball ---------------------------------------------------------------------------------------


def gaze(look, yaw=0.52, pitch=0.40):
    """The direction the eye points, and two axes across its iris."""
    yaw, pitch = float(np.clip(look.gaze_x, -1, 1)) * yaw, float(np.clip(look.gaze_y, -1, 1)) * pitch
    n = (math.sin(yaw) * math.cos(pitch), math.sin(pitch), math.cos(yaw) * math.cos(pitch))
    flat = math.hypot(n[2], n[0])
    e1 = (n[2] / flat, 0.0, -n[0] / flat)
    e2 = (n[1] * e1[2] - n[2] * e1[1], n[2] * e1[0] - n[0] * e1[2], n[0] * e1[1] - n[1] * e1[0])
    return n, e1, e2


def along(p, axis):
    return p[0] * axis[0] + p[1] * axis[1] + p[2] * axis[2]


def sphere(px, py):
    return px, py, np.sqrt(np.clip(1 - px * px - py * py, 0, None))


def theme_value(look, table, default=1.0):
    old = table.get(look.theme_from, default)
    return old + (table.get(look.theme, default) - old) * look.theme_mix


def window(nx, ny, nz, fine):
    """The reflection of a four-pane window, and a small second light, for surfaces facing (nx, ny, nz)."""
    rx, ry = 2 * nz * nx, 2 * nz * ny
    dx, dy = (rx + 0.50) / 0.21, (ry + 0.56) / 0.22
    pane = (1 - ss(0.80, 1.05, np.abs(dx))) * (1 - ss(0.80, 1.05, np.abs(dy)))
    if fine:
        pane = pane * (1 - 0.65 * np.exp(-(dx / 0.12) ** 2)) * (1 - 0.65 * np.exp(-(dy / 0.14) ** 2))
    glint = 0.75 * np.exp(-((rx - 0.52) ** 2 + (ry - 0.50) ** 2) / 0.006)
    return np.clip(pane + glint, 0, 1)


def paint_iris(look, r, phi, u, v, radius, t, slit=0.0):
    """The iris as lit colour. (u, v) runs across it, 1 at the edge; `radius` is its size on screen."""
    colour = _iris_named(look.theme, look, r, phi, u, v, radius, t, slit)
    if look.theme_mix < 1 and look.theme_from != look.theme:
        before = _iris_named(look.theme_from, look, r, phi, u, v, radius, t, slit)
        colour = before * (1 - look.theme_mix) + colour * look.theme_mix
    return colour


def _iris_named(name, look, r, phi, u, v, radius, t, slit):
    paint = SHADERS.get(name)
    if paint is None:
        return _natural_iris(look, r, phi, u, v, radius, slit)
    tone = np.array(look.iris, np.float32)
    pupil = float(np.clip(0.27 * look.pupil, 0.12, 0.57))
    energy = paint(r, phi, u, v, pupil, t, look.detail)
    core = tone ** 0.72
    if name == "crimson":
        core = 0.26 * core + 0.74 * rgb(1.0, 0.04, 0.15)
    edge = ring(r, 0.923, 0.043)
    colour = core * (energy * (0.55 + 0.45 * np.clip(energy, 0, 1)))[..., None]
    accent = tone if look.accent is None else np.array(look.accent, np.float32)
    return colour + accent * ((0.10 if name == "void" else 0.28) * edge)[..., None]


def _natural_iris(look, r, phi, u, v, radius, slit):
    tone = np.array(look.iris, np.float32)
    open_to = float(np.clip(0.30 * look.pupil, 0.13, 0.62))
    turn = phi / tau
    if slit:  # a cat's or a reptile's pupil: narrow across, tall, and rounder as it widens
        wide = open_to * (0.34 + 0.9 * max(0.0, open_to - 0.30))
        distance = np.sqrt((u / wide) ** 2 + (np.abs(v) / slit) ** 2.6) * open_to
    else:
        distance = r
    edge = open_to * (1 + 0.06 * (noise(turn * 24, 3.0, 24) - 0.5))
    collar = open_to + (1 - open_to) * 0.30 + 0.07 * (noise(turn * 18, 11.0, 18) - 0.5)
    # Fibre counts follow the iris's size on screen, so they resolve instead of turning to noise.
    k1, k2, k3 = (int(np.clip(radius * m, lo, hi)) for m, lo, hi in ((2.2, 22, 130), (1.1, 14, 64), (3.4, 32, 170)))
    bend = turn + 0.010 * np.sin(r * 9 + phi * 3) + 0.012 * (noise(turn * 9, r * 3, 9) - 0.5)
    coarse = noise(bend * k2, r * 2.6 + 5, k2)
    fibre = 0.60 * coarse + 0.40 * noise(bend * k1, r * 5 + 9, k1)
    # Which side of each fibre faces the light: the difference between neighbours around the ring.
    side = noise((bend + 0.35 / k2) * k2, r * 2.6 + 5, k2) - coarse
    relief = side * (np.cos(phi) * KEY[1] - np.sin(phi) * KEY[0]) * 1.6
    light = 0.26 + 0.95 * np.clip(fibre, 0, 1) ** 1.7 + relief
    if look.detail >= 1:
        light = light + 0.22 * (noise(bend * k3, r * 8, k3) - 0.5)
        crypt = ss(0.62, 0.80, noise(bend * 22, r * 4 + 2, 22)) * ss(0.02, 0.10, r - collar) * ss(0.90, 0.78, r)
        furrow = np.exp(-np.sin((r * 9 + 0.8 * noise(turn * 12, 4.0, 12)) * math.pi) ** 2 / 0.04)
        light = light * (1 - 0.70 * crypt) * (1 - 0.22 * furrow * ss(0.60, 0.74, r) * ss(0.97, 0.90, r))
    light = light + 0.34 * np.exp(-((r - collar) / 0.045) ** 2)
    pale, deep = tone ** 0.5, tone ** 1.9
    inner = ss(0.12, -0.06, r - collar)
    colour = mix(0.55 * tone + 0.45 * deep, 0.50 * pale + 0.30 * tone + rgb(0.16, 0.11, 0.02), inner)
    colour = colour * np.clip(light, 0.03, 1.5)[..., None]
    if look.accent is not None:
        colour = mix(colour, np.array(look.accent, np.float32) * 0.85, 0.9 * np.exp(-((r - 0.88) / 0.06) ** 2))
    colour = colour * (1 - 0.88 * ss(0.80, 1.0, r))[..., None]  # the dark ring where iris meets white
    ruff = np.exp(-((distance - edge - 0.02) / 0.025) ** 2)
    colour = colour * (1 - 0.6 * ruff)[..., None]
    return colour * ss(-0.02, 0.03, distance - edge)[..., None]


@dataclass(frozen=True)
class Ball:
    white: tuple = (0.95, 0.90, 0.89)
    pink: tuple = (0.80, 0.34, 0.36)
    iris: float = 0.42  # iris radius as a share of half the eye's width
    size: float = 1.06  # ball radius in the same units
    slit: float = 0.0
    gloss: float = 1.0
    glow: float = 0.0  # light the iris gives off itself


def shade_ball(scene, ball, x, y, scale, shadow, corner=0.0):
    """Light the eyeball at (x, y). `scale` is screen size per unit and `shadow` the light the lids let in."""
    look, t = scene.look, scene.t
    p = sphere(x / ball.size, y / ball.size)
    n, e1, e2 = gaze(look)
    across = math.sin(min(1.2, ball.iris * theme_value(look, IRIS_SCALE) / ball.size))
    q1, q2, front = along(p, e1), along(p, e2), along(p, n)
    r = np.where(front > 0, np.hypot(q1, q2) / across, 9.0)
    phi = np.arctan2(q2, q1)
    facing = along(p, KEY)

    # The white: light bleeds through it, veins gather at the edges, and it darkens as it turns away.
    tone = np.array(look.iris, np.float32)
    white = mix(np.array(ball.white, np.float32), np.array(ball.pink, np.float32), 0.75 * corner)
    if look.detail >= 1 and look.veins > 0:
        turn = phi / tau
        reachs = np.arccos(np.clip(front, -1, 1))
        bend = noise(turn * 20 + 3, reachs * 4, 20)
        main = 1 - ss(0.0, 0.055, np.abs(noise(turn * 34 + 2.5 * bend, reachs * 5, 34) - 0.5))
        fine = 1 - ss(0.0, 0.035, np.abs(noise(turn * 80 + 2 * bend, reachs * 13 + 50, 80) - 0.5))
        vein = np.clip((main + 0.5 * fine) * ss(1.15, 2.3, r) * look.veins, 0, 1)
        white = mix(white, rgb(0.66, 0.10, 0.15), 0.75 * vein)
    white = mix(white, tone, 0.16 * ss(1.45, 1.0, r))
    picture = white * (wrap(facing) * 0.95 + 0.05) * (0.45 + 0.55 * p[2] ** 0.8)[..., None]
    picture = picture * (1 - 0.35 * ss(1.22, 1.0, r))[..., None]

    # The iris lies in a bowl under the cornea. Looking in at an angle shifts it, and light entering
    # from one side gathers on the far side, which is what makes it look deep.
    near = r < 1.06
    if near.any():
        deep = np.clip(1 - r * r, 0, 1)
        u = q1 / across - 0.42 * e1[2] * deep
        v = q2 / across - 0.42 * e2[2] * deep
        iris = paint_iris(look, np.hypot(u, v), np.arctan2(v, u), u, v, ball.iris * scale, t, ball.slit)
        towards = (u * along(KEY, e1) + v * along(KEY, e2))
        bowl = 0.92 - 0.85 * towards + 0.50 * ss(0.15, 0.8, -towards) * ss(1.0, 0.7, r)
        iris = iris * (np.clip(bowl, 0.3, 2.0) * (1 + look.glow))[..., None]
        picture = mix(picture, iris, ss(1.03, 0.96, r))
    light = np.broadcast_to(shadow, r.shape)
    if ball.glow:
        light = np.maximum(light, ball.glow * ss(1.0, 0.7, r))
    picture = picture * light[..., None]

    # The cornea stands out from the ball, so its reflections are smaller and lag behind the gaze.
    lift = 0.95 * ss(1.25, 0.9, r)
    c = [p[i] + (p[i] - n[i]) * lift for i in range(3)]
    size = np.sqrt(c[0] ** 2 + c[1] ** 2 + c[2] ** 2) + 1e-6
    c = [part / size for part in c]
    wet = window(*c, look.detail >= 2) * ss(1.3, 1.0, r)
    sheen = 0.05 * np.clip(-c[1] + 0.2, 0, 1) * ss(1.1, 0.9, r)
    shine = np.exp(-((c[0] + 0.30) ** 2 + (c[1] + 0.36) ** 2) / 0.02) * ss(1.0, 1.3, r) * 0.45
    edge = 0.35 * (1 - p[2]) ** 4
    seen = ss(0.12, 0.55, light) * ball.gloss
    picture = picture + WHITE * ((wet * 0.95 + shine + sheen) * seen)[..., None]
    return picture + scene.rim * (edge * 0.6)[..., None], r


# Eyes with lids --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Lids:
    upper: float = 0.54
    lower: float = 0.34
    tilt: float = 0.06  # how far the outer corner sits above the inner one
    skew: float = 0.14
    round: float = 0.66
    crease: float = 0.17
    skin: tuple = (0.62, 0.48, 0.60)
    warm: tuple = (0.80, 0.42, 0.46)
    cover: str = "skin"
    liner: float = 0.55  # darkness of the lid's edge
    lashes: float = 1.0


def _curves(x, look, lids):
    o, squint = float(np.clip(look.openness, 0, 1)), float(np.clip(look.squint, 0, 1))
    gy = float(np.clip(look.gaze_y, -1, 1))
    s = np.clip(1 - x * x, 0, None)
    su = s ** lids.round * (1 - lids.skew * x)
    sl = s ** 1.02 * (1 + 0.12 * x)
    mid = -lids.tilt * x
    top, low, shut = mid - lids.upper * su, mid + lids.lower * sl, mid + 0.60 * lids.lower * sl
    upper = shut + (top - shut) * o + (0.26 * squint + 0.10 * gy * o) * lids.upper * su
    lower = shut + (low - shut) * o - (0.24 * squint - 0.05 * gy) * lids.lower * sl
    return np.minimum(upper, lower), lower, s, o


def _relief(x, y, above, below, s, o, lids, fine):
    """Height of the face around the eye: lids draped over the ball, a brow, a socket and a cheek."""
    ball = np.sqrt(np.clip(1.16 - x * x - 1.25 * y * y, 0, None))
    brow = 0.46 * np.exp(-((y + 0.98 - 0.10 * x + 0.10 * x * x) / 0.26) ** 2)
    nose = 0.55 * ss(-0.95, -1.9, x)
    cheek = 0.30 * ss(0.50, 1.15, y)
    face = 0.30 + brow + nose + cheek - 0.10 * x * x
    height = np.maximum(ball * 0.92, face) + 0.10 * np.exp(-((ball * 0.92 - face) / 0.16) ** 2)
    fold = lids.crease * (0.45 + 0.55 * o) * (0.35 + 0.65 * s ** 0.5)
    height = height + 0.075 * ss(-0.015, 0.035, above - fold) * ss(1.25, 0.9, np.abs(x))  # skin folding over the lid
    height = height - 0.07 * np.exp(-np.clip(above, 0, None) / 0.022) - 0.05 * np.exp(-np.clip(below, 0, None) / 0.022)
    height = height - 0.035 * np.exp(-((below - 0.20 * (0.4 + 0.6 * s)) / 0.045) ** 2) * s  # under the eye
    return height + fine, fold


def _cover(lids, x, y, detail, t):
    """Surface detail: pores, fur or scales. Returns (height, colour multiplier)."""
    if lids.cover == "fur":
        angle, far = np.arctan2(y * 1.25, x), np.hypot(x, y * 1.25)
        lean = angle * 46 + 3.5 * noise(x * 2.2 + 9, y * 2.2 + 9)
        hair = noise(lean, far * 5 + 3 * noise(lean * 0.4, 1.0))
        stripe = ss(0.46, 0.60, noise(angle * 5 + 40, far * 1.1 + 2))
        return 0.05 * hair, (0.42 + 0.95 * hair) * (1 - 0.55 * stripe * ss(0.9, 1.3, far))
    if lids.cover == "scales":
        angle, far = np.arctan2(y * 1.30, x) / tau, np.log(np.hypot(x, y * 1.30) + 0.12)
        row = far * 7.5
        line = np.floor(row)
        column = angle * 22 + 0.5 * (line % 2) + 0.15 * hashed(line, 4)
        lu, lv = (column - np.floor(column) - 0.5) * 2, (row - line - 0.5) * 2
        dome = np.clip(1 - np.abs(lu) ** 2.2 - 0.75 * np.abs(lv) ** 2.2, 0, 1) ** 0.5
        shade = 0.75 + 0.5 * hashed(np.floor(column) + 31 * line, 2)
        return 0.085 * dome + 0.02 * lv * dome, shade * (0.35 + 0.65 * ss(0.05, 0.5, dome))
    pores = noise(x * 26 + 40, y * 26 + 40) if detail >= 2 else 0.5
    return 0.006 * pores + 0.012 * noise(x * 9, y * 9 + 7), 0.90 + 0.20 * fbm(x * 3 + 5, y * 3 + 5, 2)


_skins = {}  # surfaces already worked out, by size: they never move, so once is enough


def _skin(scene, lids, x, y):
    """(height, colour, ragged outline, eyebrow) of the skin around the eye."""
    key = (lids.cover, scene.detail, scene.width, scene.height, x.shape)
    if key not in _skins:
        if len(_skins) >= 4:
            _skins.clear()
        brow = _eyebrow(x, y) if lids.cover == "skin" and scene.detail >= 1 else None
        _skins[key] = (*_cover(lids, x, y, scene.detail, 0), 0.10 * (noise(x * 5 + 3, y * 5) - 0.5), brow)
    return _skins[key]


def lidded(scene, lids, ball):
    look = scene.look
    a = min(0.385 * scene.width, 0.60 * scene.height)
    x, y = scene.X / a, scene.Y / a + 0.02
    upper, lower, s, o = _curves(x, look, lids)
    above, below = upper - y, y - lower
    pixel = 0.45 / a

    # Skin, as a lit surface.
    x2, y2 = np.broadcast_arrays(x, y)
    bumps, stain, ragged, brow = _skin(scene, lids, x2, y2)
    surface, fold = _relief(x2, y2, above, below, s, o, lids, bumps)
    slope_y, slope_x = np.gradient(surface, float(y[1, 0] - y[0, 0]), float(x[0, 1] - x[0, 0]))
    size = 1 / np.sqrt(1 + slope_x ** 2 + slope_y ** 2)
    normal = (-slope_x * size, -slope_y * size, size)
    facing = along(normal, KEY)
    skin = mix(np.array(lids.skin, np.float32), np.array(lids.warm, np.float32),
               np.exp(-np.minimum(np.abs(above), np.abs(below)) / 0.10) * 0.55)
    hollow = 1 - 0.50 * np.exp(-((above - fold + 0.012) / 0.028) ** 2) * ss(1.2, 0.8, np.abs(x))
    hollow = hollow * (1 - 0.30 * np.exp(-((y + 0.72) / 0.16) ** 2) * (1 - o * 0.3))
    skin = skin * wrap(facing * 0.95 - 0.10) * (hollow * stain * 0.86)[..., None]
    half = (normal[0] * -0.27 + normal[1] * -0.36 + normal[2] * 0.89)
    skin = skin + (0.16 * np.clip(half, 0, 1) ** 26)[..., None] * rgb(0.95, 0.88, 1.0)
    skin = skin + scene.rim * (0.5 * np.clip(normal[0] * 0.8 + normal[1] * 0.35 - 0.12, 0, 1))[..., None]

    # The edges of the lids: a dark line above, a wet pink shelf below.
    span = ss(1.06, 0.92, np.abs(x))
    skin = skin * (1 - lids.liner * np.exp(-((above - 0.012) / 0.022) ** 2) * span)[..., None]
    shelf = np.exp(-((below - 0.014) / 0.016) ** 2) * span
    skin = mix(skin, np.array(lids.warm, np.float32) * 0.85, 0.75 * shelf * (above < 0))
    if brow is not None:
        skin = skin * (1 - 0.72 * brow)[..., None]

    # Fade into the dark (or the background) with a ragged edge.
    reach = np.sqrt((x2 / 1.36) ** 2 + ((y2 + 0.10) / 1.08) ** 2)
    cover = 1 - ss(0.66, 1.02, reach + ragged)
    picture = skin * cover[..., None]

    inside = ss(-pixel, pixel, y - upper) * ss(-pixel, pixel, lower - y) * (np.abs(x) < 1)
    rows, columns = np.flatnonzero(inside.any(1)), np.flatnonzero(inside.any(0))
    if rows.size and columns.size:
        box = np.s_[rows[0]:rows[-1] + 1, columns[0]:columns[-1] + 1]
        bx, by, du, dl = x2[box], y2[box], -above[box], -below[box]
        # The upper lid and its lashes throw a soft shadow across the top of the ball.
        light = (0.16 + 0.84 * ss(-0.01, 0.20, du)) * (0.55 + 0.45 * ss(0, 0.07, dl))
        light = light * (1 - 0.45 * np.abs(bx) ** 3)
        eye, _ = shade_ball(scene, ball, bx, by, a, light, np.abs(bx) ** 4)
        # The pink corner by the nose, and the line of tears along the lower lid.
        blob = ((bx + 0.93) / 0.10) ** 2 + ((by - 0.02 - lids.tilt * 0.9) / 0.085) ** 2
        corner = ss(1.1, 0.5, blob)
        eye = mix(eye, np.array(ball.pink, np.float32) * (0.75 - 0.25 * blob)[..., None].clip(0.2, 1), corner * 0.9)
        tears = np.exp(-((dl - 0.018) / 0.013) ** 2) * (0.25 + 0.55 * (noise(bx * 9, 3.0) > 0.52)) * ss(1.0, 0.8, np.abs(bx))
        eye = eye + WHITE * (tears * 0.6)[..., None]
        picture[box] = mix(picture[box], eye, inside[box])

    if lids.lashes and look.detail >= 1:
        lash = _lashes(x2, above, below, s, o, a) * lids.lashes
        picture = picture * (1 - 0.90 * lash)[..., None] + rgb(0.05, 0.04, 0.08) * lash[..., None]
    if look.scan is not None:
        band = np.exp(-((y2 + lids.upper - (lids.upper + lids.lower) * look.scan) / 0.045) ** 2) * inside
        picture = mix(picture, SCAN * 0.9, 0.55 * band)
    return picture, np.maximum(cover, inside)


def _lashes(x, above, below, s, o, a):
    """Dark strands leaving the lids and curling outwards."""
    def strands(gap, length, count, lean, width, salt):
        up = np.clip(gap / length, 0, 1.5)
        k = (x - lean * x * up ** 1.5) * count
        index = np.floor(k)
        offset = np.abs(k - index - 0.5 - (hashed(index, salt) - 0.5) * 0.5) / count
        tall = 0.60 + 0.40 * hashed(index, salt + 3)
        return np.exp(-(offset * a / width) ** 2) * (up < tall) * (gap > 0) * (1 - up / tall).clip(0, 1) ** 0.4
    count = float(np.clip(a * 0.42, 9, 22))
    top = strands(above, 0.17 + 0.13 * s, count, 0.30, 0.62, 0)
    low = strands(below - 0.02, 0.07 + 0.04 * s, count * 1.1, 0.16, 0.45, 9) * 0.65
    return np.clip(top + low, 0, 1) * ss(1.06, 0.90, np.abs(x)) * (0.55 + 0.45 * o)


def _eyebrow(x, y):
    arch = -1.02 + 0.12 * x + 0.20 * x * x * (0.5 + 0.5 * ss(-0.2, 1.0, x))
    thick = 0.105 * ss(-1.10, -0.70, x) * ss(1.35, 0.10, x) + 0.012
    hair = noise(x * 17 + (y - arch) * 24, (y - arch) * 4 + x * 2)
    return ss(1.3, 0.5, np.abs(y - arch) / thick) * ss(0.22, 0.62, hair) * ss(-1.15, -0.9, x) * ss(1.35, 1.05, x)


def human(scene):
    return lidded(scene, Lids(), Ball())


def feline(scene):
    tone = np.array(scene.look.iris, np.float32)
    fur = tuple(float(v) for v in 0.16 * tone + rgb(0.52, 0.44, 0.46))
    lids = Lids(upper=0.62, lower=0.46, tilt=0.20, skew=0.05, round=0.72, crease=0.10, skin=fur, warm=(0.16, 0.12, 0.15),
                cover="fur", liner=0.95, lashes=0.0)
    return lidded(scene, lids, Ball(white=(0.60, 0.62, 0.52), iris=0.66, slit=0.86, glow=0.35))


def dragon(scene):
    tone = np.array(scene.look.iris, np.float32)
    hide = tuple(float(v) for v in 0.34 * tone + rgb(0.22, 0.18, 0.24))
    lids = Lids(upper=0.50, lower=0.40, tilt=0.17, skew=-0.10, round=0.60, crease=0.14, skin=hide, warm=(0.22, 0.12, 0.14),
                cover="scales", liner=0.9, lashes=0.0)
    return lidded(scene, lids, Ball(white=(0.34, 0.27, 0.20), pink=(0.36, 0.12, 0.10), iris=0.60, slit=0.95, glow=0.75))


# Floating globes -------------------------------------------------------------------------------


def _globe(scene, share=0.43, bob=0.012):
    """Grid in units of the globe's radius, with a slow bob, and its soft outline."""
    a = min(0.36 * scene.width, share * scene.height)
    drop = 0.0 if scene.look.still else bob * math.sin(scene.t * 1.1) * 2
    x, y = np.broadcast_arrays(scene.X / a, scene.Y / a + drop)
    far = np.hypot(x, y)
    return a, x, y, far, ss(1 + 0.6 / a, 1 - 0.6 / a, far)


def _shells(x, y, openness, squint=0.0):
    """Two domes that close over a globe. Returns (how covered, distance from the edge)."""
    closed = 1 - float(np.clip(openness * (1 - 0.35 * squint), 0, 1))
    z = np.sqrt(np.clip(1 - x * x - y * y, 0, None))
    lift = np.arctan2(y, z + 1e-4)
    top, low = -1.72 + 1.84 * closed, 1.72 - 1.60 * closed
    gap = np.maximum(top - lift, lift - low)
    return ss(-0.02, 0.02, gap), gap


def _lid_dome(scene, x, y, colour, gap):
    p = sphere(x, y)
    light = wrap(along(p, KEY)) * (0.5 + 0.5 * p[2])[..., None]
    edge = np.exp(-(gap / 0.05) ** 2)
    return np.array(colour, np.float32) * light * (0.95 - 0.4 * edge)[..., None] + (0.22 * edge * p[2])[..., None] * WHITE


def orb(scene):
    """A bare eyeball, adrift, with its nerve trailing below."""
    look, t = scene.look, scene.t
    a, x, y, far, solid = _globe(scene, 0.40)
    cover, gap = _shells(x, y, look.openness, look.squint)
    shade = np.ones_like(x) * (1 - 0.5 * np.exp(-np.clip(-gap, 0, None) / 0.12))
    ball = Ball(iris=0.46, size=1.0)
    eye, _ = shade_ball(scene, ball, x, y, a, shade, 0.55 * far ** 5)
    eye = mix(eye, _lid_dome(scene, x, y, (0.66, 0.46, 0.56), gap), cover)
    # Nerve strands, hanging behind the ball and swaying more towards their ends.
    below = np.clip(y - 0.80, 0, None)
    strands = np.zeros_like(x)
    for i in range(7 if look.detail else 4):
        root = -0.36 + 0.12 * i
        sway = (0.10 + 0.05 * i % 0.13) * below * np.sin(below * 4 - t * (0.9 + 0.1 * i) + i * 1.9)
        width = (0.045 - 0.022 * below) * (1.3 - 0.12 * abs(i - 3))
        length = 0.55 + 0.5 * float(hashed(i, 5))
        strands = np.maximum(strands, np.exp(-((x - root * (1 - 0.35 * below) - sway) / np.maximum(width, 0.012)) ** 2)
                             * ss(length, length * 0.6, below) * (y > 0.78))
    tail = rgb(0.62, 0.16, 0.22) * (strands * (0.95 - 0.5 * below))[..., None]
    return eye * solid[..., None] + tail * (1 - solid)[..., None], np.maximum(solid, strands)


def lens(scene):
    """A camera: a knurled barrel, stepped rings, coated glass, and blades that close like a shutter."""
    look, t = scene.look, scene.t
    a = min(0.40 * scene.width, 0.47 * scene.height)
    gx, gy = float(np.clip(look.gaze_x, -1, 1)), float(np.clip(look.gaze_y, -1, 1))
    tone = np.array(look.iris, np.float32)
    x, y = np.broadcast_arrays(scene.X / a, scene.Y / a)

    def layer(depth):  # parts further in slide towards where the lens points
        return x - gx * depth, y - gy * depth * 0.8

    def metal(u, v, tilt, base):
        """Turned metal catches the light in two opposite wedges."""
        angle = np.arctan2(v, u)
        streak = np.abs(np.cos(angle - 2.25)) ** 10 + 0.45 * np.abs(np.cos(angle - 0.75)) ** 18
        return base * (0.30 + 0.9 * streak + tilt * (-0.45 * np.cos(angle) - 0.6 * np.sin(angle)))

    u, v = layer(0.0)
    rho, angle = np.hypot(u, v), np.arctan2(v, u)
    solid = ss(1 + 0.6 / a, 1 - 0.6 / a, rho)
    value = metal(u, v, 0.25, 0.42)
    grip = 0.55 + 0.45 * ss(-0.3, 0.3, np.sin(angle * 72))
    value = np.where(rho > 0.90, value * grip, value)
    value = value * (1 - 0.75 * np.exp(-((rho - 0.895) / 0.016) ** 2)) + 0.35 * np.exp(-((rho - 0.865) / 0.012) ** 2)
    ticks = (np.abs((angle / tau * 36) % 1 - 0.5) > 0.42) & (rho > 0.79) & (rho < 0.83)
    value = np.where(ticks, 0.75, value)
    picture = value[..., None] * rgb(0.80, 0.78, 0.92)
    # A status light on the ring, in the bot's colour.
    lamp = np.exp(-((u - 0.60) ** 2 + (v + 0.57) ** 2) / 0.0012)
    picture = picture + tone * lamp[..., None] * 1.2 + tone * (0.22 * np.exp(-((u - 0.60) ** 2 + (v + 0.57) ** 2) / 0.012))[..., None]
    for depth, outer in ((0.03, 0.75), (0.06, 0.69), (0.09, 0.63)):
        u, v = layer(depth)
        rho = np.hypot(u, v)
        step = metal(u, v, -0.45, 0.15) + 0.40 * np.exp(-((rho - outer + 0.012) / 0.010) ** 2) * ss(0.2, -0.6, (u * KEY[0] + v * KEY[1]) / outer)
        picture = mix(picture, step[..., None] * rgb(0.72, 0.70, 0.90), ss(outer + 0.012, outer - 0.012, rho))

    glass = 0.57
    u, v = layer(0.12)
    rho = np.hypot(u, v) / glass
    deep = layer(0.20)
    iu, iv = deep[0] / (glass * 0.92), deep[1] / (glass * 0.92)
    r, phi = np.hypot(iu, iv), np.arctan2(iv, iu)
    inner = paint_iris(look, r, phi, iu, iv, a * glass, t)
    bowl = 0.85 - 0.75 * (iu * KEY[0] + iv * KEY[1])
    inner = inner * (np.clip(bowl, 0.25, 1.8) * ss(1.05, 0.85, r) * (1 + look.glow))[..., None]
    # Shutter blades: seven straight edges that turn as they close.
    o = float(np.clip(look.openness * (1 - 0.45 * look.squint), 0, 1))
    blades, spin = 7, 1.1 * (1 - o)
    sector = (phi + spin) % (tau / blades) - tau / (2 * blades)
    hole = 1.12 * o * math.cos(math.pi / blades)
    rim = r * np.cos(sector) - hole
    blade = ((phi + spin + 0.9 * r) * blades / tau) % 1
    steel = (0.12 + 0.30 * blade + 0.45 * np.exp(-(blade / 0.05) ** 2) + 0.35 * np.exp(-(rim / 0.03) ** 2))[..., None] * rgb(0.70, 0.68, 0.86)
    inner = mix(inner, steel, ss(-0.015, 0.015, rim))
    # Coated glass: the window again, plus green and violet ghosts.
    ball = sphere(u / glass * 0.80, v / glass * 0.80)
    inner = inner + WHITE * (0.85 * window(*ball, look.detail >= 2))[..., None]
    ghost = np.exp(-((np.hypot(u - 0.16, v - 0.18) / 0.34 - 1) / 0.07) ** 2) * ss(-0.1, 0.4, u + v)
    inner = inner + rgb(0.20, 0.55, 0.42) * (0.40 * ghost)[..., None]
    inner = inner + rgb(0.45, 0.26, 0.85) * (0.40 * ss(0.55, 1.0, rho) * ss(0.0, 0.9, (u + v) / glass))[..., None]
    picture = mix(picture, inner, ss(1.02, 0.97, rho))
    return picture * solid[..., None], solid


def _hexes(u, v):
    """Nearest point of a honeycomb: (column, row, offset across, offset down)."""
    row = np.round(v / 0.866)
    shift = 0.5 * (row % 2)
    best = [np.round(u - shift) + shift, row]
    distance = (u - best[0]) ** 2 + (v - best[1] * 0.866) ** 2
    for step in (-1, 1):
        other = row + step
        shift = 0.5 * (other % 2)
        column = np.round(u - shift) + shift
        d = (u - column) ** 2 + (v - other * 0.866) ** 2
        closer = d < distance
        best = [np.where(closer, column, best[0]), np.where(closer, other, best[1])]
        distance = np.where(closer, d, distance)
    return best[0], best[1], u - best[0], v - best[1] * 0.866


def insect(scene):
    """A compound eye. Each facet catches its own light, and a dark spot among them follows you."""
    look, t = scene.look, scene.t
    a, x, y, far, solid = _globe(scene, 0.44, bob=0.0)
    tone = np.array(look.iris, np.float32)
    n, _, _ = gaze(look, 0.75, 0.6)
    density = float(np.clip(a / 4.2, 3.5, 9.5))
    bend = np.arcsin(np.clip(far, 0, 0.9999)) / np.maximum(far, 1e-3)  # facets shrink towards the edge
    column, row, du, dv = _hexes(x * bend * density, y * bend * density)
    cx, cy = column / density, row * 0.866 / density
    angle = np.hypot(cx, cy)
    flat = np.sin(np.minimum(angle, 1.57)) / np.maximum(angle, 1e-3)
    centre = sphere(cx * flat, cy * flat)
    domed = [centre[0] + 0.42 * du, centre[1] + 0.42 * dv, centre[2]]
    size = np.sqrt(sum(part ** 2 for part in domed)) + 1e-6
    domed = [part / size for part in domed]
    light = np.clip(along(domed, KEY), 0, 1)
    sheen = 0.5 + 0.5 * np.cos(tau * (0.9 * centre[2] + 0.18 * hashed(column * 2 + 57 * row, 1))[..., None]
                              + rgb(0.0, 2.0, 4.1) + (0.0 if look.still else 0.25 * math.sin(t * 0.5)))
    colour = (0.62 * tone + 0.38 * sheen) * (0.10 + 0.85 * light ** 1.3)[..., None]
    toward = along(centre, n)
    spot = ss(0.90, 0.985, toward) + 0.40 * ss(0.05, 0.0, np.abs(toward - 0.80)) * (np.cos(6 * np.arctan2(cy - n[1], cx - n[0])) > 0.5)
    colour = colour * (1 - 0.92 * np.clip(spot, 0, 1))[..., None]
    if look.theme != "original":
        glow = SHADERS[look.theme](1.15 * angle, np.arctan2(cy - n[1], cx - n[0]), (cx - n[0]) * 1.1, (cy - n[1]) * 1.1, 0.25, t, look.detail)
        colour = colour * (0.35 + 1.1 * np.clip(glow, 0, 1) * look.theme_mix + 0.65 * (1 - look.theme_mix))[..., None]
    half = np.clip(domed[0] * -0.27 + domed[1] * -0.36 + domed[2] * 0.89, 0, 1)
    colour = colour * (1 + look.glow) + WHITE * (0.65 * half ** 60 + 0.12 * half ** 12)[..., None]
    seam = ss(0.36, 0.47, np.maximum(np.abs(du), np.abs(du) * 0.5 + np.abs(dv) * 0.866))
    colour = colour * (1 - 0.80 * seam)[..., None]
    colour = colour + scene.rim * (0.5 * (1 - centre[2]) ** 3)[..., None] + tone * (0.25 * ss(0.85, 1.0, far))[..., None]
    cover, gap = _shells(x, y, look.openness, look.squint)
    colour = mix(colour, _lid_dome(scene, x, y, (0.30, 0.22, 0.34), gap), cover)
    # Bristles around the rim.
    around = np.arctan2(y, x) / tau * 130
    index = np.floor(around)
    hair = np.exp(-((around - index - 0.5) / 0.28) ** 2) * ss(1.05 + 0.16 * hashed(index % 130, 8), 1.0, far) * (far > 0.985)
    fuzz = rgb(0.50, 0.42, 0.62) * (0.65 * hair)[..., None]
    return colour * solid[..., None] + fuzz * (1 - solid)[..., None], np.maximum(solid, hair * 0.8)


def planet(scene):
    """A gas giant whose great storm is the iris, with a ring around it."""
    look, t = scene.look, scene.t
    a = min(0.25 * scene.width, 0.40 * scene.height)
    tone = np.array(look.iris, np.float32)
    x, y = np.broadcast_arrays(scene.X / a, scene.Y / a)
    far = np.hypot(x, y)
    solid = ss(1 + 0.6 / a, 1 - 0.6 / a, far)
    p = sphere(x, y)
    n, e1, e2 = gaze(look, 0.6, 0.45)
    lean = 0.30
    latitude = y * math.cos(lean) + x * math.sin(lean)
    longitude = np.arctan2(x * math.cos(lean) - y * math.sin(lean), p[2] + 1e-3) + t * 0.10
    q1, q2 = along(p, e1), along(p, e2)
    r = np.where(along(p, n) > 0, np.hypot(q1, q2) / 0.46, 9.0)
    swirl = 0.22 * np.exp(-(r / 1.5) ** 2)  # cloud bands part around the storm
    warp = fbm(longitude * 2.4 + 8, latitude * 5 + 3, 3)
    band = noise(np.full_like(x, 4.0), (latitude + swirl * np.sign(q2)) * 7.5 + 1.6 * (warp - 0.5) + 20)
    streak = fbm(longitude * 5 + 2 * warp, latitude * 24 + 40, 2)
    pale, deep = 0.55 * tone ** 0.5 + 0.40, 0.75 * tone ** 1.4 + rgb(0.10, 0.05, 0.14)
    ground = mix(deep, pale, np.clip(0.15 + 1.1 * (band - 0.25) + 0.45 * (streak - 0.5), 0, 1))
    near = r < 1.2
    if near.any():
        storm = paint_iris(look, r, np.arctan2(q2, q1) + 1.2 * np.clip(1 - r, 0, 1), q1 / 0.46, q2 / 0.46, a * 0.46, t)
        ground = mix(ground, storm * 1.25 * (1 + look.glow), ss(1.10, 0.86, r))
    sun = np.clip(along(p, KEY) * 1.15 + 0.12, 0, 1)
    body = ground * (0.03 + 1.0 * sun ** 0.9)[..., None]
    # The ring: a flat disc, tipped towards us and leaning with the bands.
    rx = x * math.cos(lean) - y * math.sin(lean)
    ry = (x * math.sin(lean) + y * math.cos(lean)) / 0.24
    rho = np.hypot(rx, ry)
    gaps = 0.45 + 0.55 * noise(rho * 22 + 3, np.full_like(x, 9.0))
    ringed = ss(1.28, 1.36, rho) * ss(2.10, 1.98, rho) * (1 - 0.9 * np.exp(-((rho - 1.74) / 0.030) ** 2)) * gaps
    shadow = np.where(ry < 0, ss(0.9, 1.15, np.hypot(rx - 0.55, (ry + 0.2) * 0.24)), 1.0)
    dust = mix(rgb(0.74, 0.68, 0.84), pale, np.full_like(x, 0.5)) * (ringed * (0.35 + 0.65 * shadow) * 0.85)[..., None]
    cast = np.exp(-((ry + 1.15) / 0.42) ** 2) * (ry < 0)
    body = body * (1 - 0.55 * cast)[..., None]
    closed = 1 - float(np.clip(look.openness * (1 - 0.3 * look.squint), 0, 1))
    if closed > 0.01:  # it blinks by falling into eclipse
        night = ss(-0.25, 0.10, closed * 2.5 - 1.15 - y)
        body = body * (1 - 0.96 * night)[..., None] + tone * (0.35 * np.exp(-((closed * 2.5 - 1.15 - y) / 0.06) ** 2))[..., None]
    air = np.clip(1 - p[2], 0, 1) ** 3 * sun
    body = body + (0.55 * tone + scene.rim * 0.35) * (0.8 * air)[..., None]
    haze = np.exp(-np.clip(far - 1, 0, None) / 0.05) * ss(0.4, -0.7, x * -KEY[0] + y * -KEY[1]) * 0.35
    picture = body * solid[..., None] + (tone * haze[..., None]) * (1 - solid)[..., None]
    front = np.where(ry > 0, 1.0, 1 - solid) * ringed
    return picture * (1 - 0.8 * front)[..., None] + dust * np.where(ry > 0, 1.0, 1 - solid)[..., None], np.maximum(solid, np.clip(front, 0, 1))


def hologram(scene):
    """A projected eye: a glowing wire globe you can see through, with the far side showing faintly."""
    look, t = scene.look, scene.t
    a, x, y, far, solid = _globe(scene, 0.44)
    tone = np.array(look.iris, np.float32)
    o = max(0.02, float(np.clip(look.openness * (1 - 0.4 * look.squint), 0, 1)))
    y = y / o  # it blinks by folding flat
    far = np.hypot(x, y)
    solid = ss(1 + 0.8 / a, 1 - 0.8 / a, far)
    n, e1, e2 = gaze(look)
    px, py, pz = sphere(x, y)
    thin = 0.55 / a

    def wires(side):
        p = (px, py, pz * side)
        f1, f2, f3 = along(p, e1), along(p, e2), along(p, n)
        lon, lat = np.arctan2(f2, f1) / tau * 18 + t * 0.12, np.arccos(np.clip(f3, -1, 1)) / math.pi * 12
        spread = np.sqrt(np.clip(1 - f3 ** 2, 1e-4, 1))
        edge = np.maximum(np.abs(pz), 0.22)
        around = np.abs((lon + 0.5) % 1 - 0.5) * tau / 18 * spread * edge
        up = np.abs((lat + 0.5) % 1 - 0.5) * math.pi / 12 * edge
        return np.exp(-(around / thin) ** 2) + np.exp(-(up / thin) ** 2), f1, f2, f3
    front, f1, f2, f3 = wires(1)
    back = wires(-1)[0]
    r = np.where(f3 > 0, np.hypot(f1, f2) / 0.44, 9.0)
    light = (0.50 * front * ss(0.9, 1.1, r) + 0.14 * back) * (0.45 + 0.55 * pz)
    light = light + 0.75 * np.exp(-((far - 1) / (2.2 * thin)) ** 2) + 0.07
    picture = (0.65 * tone + 0.35 * tone ** 0.5) * light[..., None]
    iris = paint_iris(look, r, np.arctan2(f2, f1), f1 / 0.44, f2 / 0.44, a * 0.44, t)
    picture = picture + iris * (0.95 * ss(1.02, 0.95, r) * (1 + look.glow))[..., None]
    picture = picture + tone ** 0.5 * (0.6 * np.exp(-((r - 1.0) / 0.04) ** 2))[..., None]
    lines = 0.72 + 0.28 * np.sin((scene.Y * 2.1 + (0 if look.still else t * 5)))
    sweep = np.exp(-((scene.Y / (0.5 * scene.height) - ((t * 0.35) % 2.6 - 1.3)) / 0.06) ** 2)
    picture = picture * (lines * (1 + 0.9 * sweep))[..., None]
    # The beam from a projector below.
    ground = np.broadcast_to(scene.Y / a, x.shape)
    beam = ss(0.55 + 0.35 * (1.25 - ground), 0.0, np.abs(x)) * ss(0.2, 1.2, ground) * 0.16
    return (picture * solid[..., None] + tone * (beam * (1 - solid) * lines)[..., None]), solid * 0.75


FORMS = {fn.__name__: fn for fn in (human, feline, dragon, orb, lens, insect, planet, hologram)}
