"""ASCII eye renderer for the control centre.

Pure numpy with no terminal, Textual or bot code, so a drawing bug can only blank the picture.
Each character cell is shaded at several points (a 2 x 3 grid, twice over at high detail), then
takes the glyph whose ink falls most like that light, so curves and edges pick matching shapes.
Distances are in cell widths; a cell is `aspect` widths tall.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from .eye_themes import SHADERS, ring

GLYPHS = "".join(chr(code) for code in range(32, 127))
# Ink in each sixth of a Consolas cell (left/right by top/middle/bottom), base 36, one glyph per 6.
_INK = (
    "000000dede66dc0000hiqp55nkrshbrhlq7bmhvvcdab0000bcj2accb1ibakkaa0055mn440055fd0077000055771ee9a0"
    "gjssa9geembdageidb9g8n99ajmq06h9dk98eapl9abkbf71hhqpbahgip97669a7766abfd28id1700ii0092di717hdd73"
    "imxzogefpp66jhqqc9gbn4abkgmmd8i9pbb9i9n760hcnkacdcpo66hhijbb9h4j98hdvg67d0l4aakkrr66mdqv6ahimlaa"
    "jhod60himlfoigom67i9gkbajjfg55dclkaaedlj77dcvv99femm77fejj55cljedbh8h2h8e29e0a7h1h6gcc56000000cc"
    "72000089ksbblaomb98an8998lmobb89rka9imph639csmqolank66gcikab9g4jagf7rk68gffkabdcyyaaaamk669annaa"
    "baoml98bnobk9bna6088ij99kbnb7a55klab65kk7755tt9966mm7765kklb9bjic9dfl9cfegegcdfd8kec00ee00"
)
# Cells with an edge in them take the best-shaped glyph from CHARSET; flat cells take a density
# from RAMP. Letters read as words when they repeat, and horizontal strokes band, so both are kept
# out of the ramp.
CHARSET = " .,:;'`\"^-_~=+*<>!|/\\()#%&@"
RAMP = " `'.^:*;+!cxeoa#%&@"
# How much more overall density counts than shape when picking an edge glyph.
DENSITY_WEIGHT = 3.0
# Contrast inside a cell, absolute and relative to its brightest part, that counts as an edge.
EDGE = (0.14, 0.38)

GLITCH = np.array(list("#%&$/\\|=+<>"))
GLITCH_TINTS = np.array([[255, 60, 90], [80, 225, 255], [235, 235, 245]], np.uint8)
SCLERA = np.array([0.90, 0.86, 0.88], np.float32)
FLESH = np.array([0.88, 0.55, 0.60], np.float32)
VEIN = np.array([0.78, 0.14, 0.20], np.float32)
SKIN = np.array([0.56, 0.47, 0.68], np.float32)
LASH = np.array([0.66, 0.60, 0.78], np.float32)
WHITE = np.array([1.0, 0.98, 1.0], np.float32)
SCAN = np.array([0.72, 0.56, 1.0], np.float32)
LIGHT = np.array([-0.25, -0.55, 0.80], np.float32) / np.linalg.norm([-0.25, -0.55, 0.80])
IRIS_SCALE = {"sentinel": 0.88, "eclipse": 0.92, "oracle": 1.03, "fractured": 0.96,
              "mechanical": 0.96, "binary": 1.08, "crimson": 1.02}
SCLERA_LIGHT = {"sentinel": 1.10, "eclipse": 0.94, "oracle": 1.10, "fractured": 1.09,
                "mechanical": 1.04, "void": 0.10, "binary": 1.08, "crimson": 1.04}


@dataclass(frozen=True)
class Look:
    """Everything the renderer needs for one frame."""

    gaze_x: float = 0.0  # -1 left, 1 right
    gaze_y: float = 0.0  # -1 up, 1 down
    openness: float = 1.0
    squint: float = 0.0
    pupil: float = 1.0
    iris: tuple = (0.40, 0.86, 0.58)
    accent: tuple | None = None  # ring around the iris, used for the beta bot
    glow: float = 0.0  # added iris brightness, for pulsing
    scan: float | None = None  # 0-1 position of a scanning band
    glitch: float = 0.0
    flicker: float = 1.0  # overall brightness
    tint: tuple | None = None  # colour mixed in while flickering
    veins: float = 0.55
    detail: int = 2  # 0 low, 1 medium, 2 high
    seed: int = 0
    theme: str = "original"
    theme_from: str = "original"
    theme_mix: float = 1.0
    still: bool = False


@dataclass(frozen=True)
class Frame:
    chars: np.ndarray  # (height, width) single characters
    rgb: np.ndarray  # (height, width, 3) uint8


def blank(width, height):
    width, height = max(int(width), 0), max(int(height), 0)
    return Frame(np.full((height, width), " "), np.zeros((height, width, 3), np.uint8))


# Noise and tables ------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _lattice():
    return np.random.default_rng(20261212).random((256, 256), dtype=np.float32)


def _noise(u, v, period=256):
    """Smooth value noise, repeating every `period` along u so it can wrap around a circle."""
    grid = _lattice()
    iu, iv = np.floor(u), np.floor(v)
    fu, fv = u - iu, v - iv
    fu = fu * fu * (3 - 2 * fu)
    fv = fv * fv * (3 - 2 * fv)
    iu = iu.astype(np.int64) % period
    iv = iv.astype(np.int64) & 255
    iu1, iv1 = (iu + 1) % period, (iv + 1) & 255
    a, b = grid[iv, iu], grid[iv, iu1]
    c, d = grid[iv1, iu], grid[iv1, iu1]
    return a + (b - a) * fu + (c - a) * fv + (a - b - c + d) * fu * fv


def _hash(index, salt=0):
    index = np.asarray(index, np.int64)
    return _lattice()[(index * 7 + salt * 31) & 255, (index * 13 + salt * 17 + 5) & 255]


def _ss(edge0, edge1, x):
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


@lru_cache(maxsize=4)
def _glyphs(charset):
    every = np.array([[int(_INK[i * 6 + k], 36) / 35 for k in range(6)] for i in range(len(GLYPHS))])
    # Most glyphs leave the descender strip empty, and the eye ignores that gap, so each sixth is
    # measured against what a typical glyph puts there.
    ink = every[[GLYPHS.index(c) for c in charset]] / every.mean(0)
    ink /= ink.mean(1).max()
    ink = np.hstack([ink, DENSITY_WEIGHT * ink.mean(1, keepdims=True)]).astype(np.float32)
    return np.array(list(charset)), ink, (ink * ink).sum(1)


@lru_cache(maxsize=1)
def _ramp():
    density = np.array([sum(int(_INK[GLYPHS.index(c) * 6 + k], 36) for k in range(6)) / 210 for c in RAMP])
    density /= density.max()
    order = np.argsort(density)
    chars, density = np.array(list(RAMP))[order], density[order]
    return chars, (density[1:] + density[:-1]) / 2


@dataclass(frozen=True)
class _Layout:
    shape: tuple
    X: np.ndarray  # (1, W, S)
    Y: np.ndarray  # (H, 1, S)
    grain: np.ndarray  # (H, W, S) fixed random values, for dissolving edges and motes
    skin: np.ndarray  # (H, W, S) fixed skin texture
    dither: np.ndarray  # (H, W, 6)


@lru_cache(maxsize=6)
def _layout(width, height, aspect, per):
    offsets = []
    jitter = ((0.0, 0.0),) if per == 1 else ((-0.11, -0.05), (0.11, 0.05))
    for ry in range(3):
        for rx in range(2):
            for jx, jy in jitter:
                offsets.append(((rx + 0.5) / 2 + jx, (ry + 0.5) / 3 + jy))
    ox = np.array([o[0] for o in offsets], np.float32)
    oy = np.array([o[1] for o in offsets], np.float32)
    X = (np.arange(width, dtype=np.float32)[None, :, None] + ox[None, None, :] - width / 2)
    Y = (np.arange(height, dtype=np.float32)[:, None, None] + oy[None, None, :] - height / 2) * aspect
    shape = (height, width, len(offsets))
    rng = np.random.default_rng(width * 7919 + height * 104729 + per)
    grain = rng.random(shape, dtype=np.float32)
    Xf, Yf = np.broadcast_to(X, shape), np.broadcast_to(Y, shape)
    skin = 0.6 * _noise(Xf * 0.9 + 40, Yf * 0.9 + 40) + 0.4 * _noise(Xf * 2.7 + 90, Yf * 2.7 + 7)
    dither = (rng.random((height, width, 6), dtype=np.float32) - 0.5) * 0.07
    return _Layout(shape, X, Y, grain, skin.astype(np.float32), dither)


# Rendering -------------------------------------------------------------------------------------


def render(width, height, look, t=0.0, aspect=2.0, charset=CHARSET):
    """Draw the eye into a width x height character grid."""
    if width < 12 or height < 6:
        return blank(width, height)
    if look.still:
        t = 0.0
    detail = int(look.detail)
    per = 2 if detail >= 2 else 1
    lay = _layout(int(width), int(height), round(float(aspect), 2), per)
    shape = lay.shape
    X, Y = lay.X, lay.Y
    a = min(0.42 * width, 0.52 * height * aspect)  # half the eye's width
    b = 0.70 * a  # half its open height
    o = float(np.clip(look.openness, 0, 1))
    sq = float(np.clip(look.squint, 0, 1))
    gx, gy = float(np.clip(look.gaze_x, -1, 1)), float(np.clip(look.gaze_y, -1, 1))

    # Lid curves, one value per column of samples. The upper arch peaks towards the inner corner,
    # the lower lid dips towards the outer one, and the outer corner sits a little higher.
    xn = X / a
    s = np.clip(1 - xn * xn, 0, None)
    su = s ** 0.62 * (1 - 0.14 * xn)
    sl = s ** 1.05 * (1 + 0.12 * xn)
    yc = -0.06 * b * xn
    upper_open = yc - b * su
    lower_open = yc + 0.80 * b * sl
    closed = yc + 0.68 * b * sl ** 1.1  # where the lids meet; the lower lid barely moves
    upper = closed + (upper_open - closed) * o + (0.28 * sq + 0.10 * gy * o) * b * su
    lower = closed + (lower_open - closed) * o - (0.22 * sq - 0.04 * gy) * b * sl
    upper = np.minimum(upper, lower)

    Xf, Yf = np.broadcast_to(X, shape), np.broadcast_to(Y, shape)
    up_f, lo_f = np.broadcast_to(upper, shape), np.broadcast_to(lower, shape)
    inside = (np.abs(np.broadcast_to(xn, shape)) < 1) & (Yf > up_f) & (Yf < lo_f)
    lum = np.zeros(shape, np.float32)
    col = np.zeros(shape + (3,), np.float32)

    if inside.any():
        _eyeball(lum, col, inside, Xf, Yf, up_f, lo_f, a, b, o, gx, gy, look, t, detail)
    _surround(lum, col, ~inside, Xf, Yf, up_f, lo_f, np.broadcast_to(upper_open, shape),
              np.broadcast_to(yc, shape), a, b, o, lay, look, t, detail)

    darkness = (look.theme_from == "void") * (1 - look.theme_mix) + (look.theme == "void") * look.theme_mix
    if darkness:
        lum[~inside] *= 1 - 0.70 * darkness

    if look.scan is not None:
        band = np.exp(-(((Yf - (-b + 2 * b * look.scan)) / (b * 0.06)) ** 2)) * inside
        lum += band * 0.28
        col[:] = col * (1 - band[..., None] * 0.6) + SCAN * (band[..., None] * 0.6)
    lum = np.clip(lum * look.flicker, 0, 1)
    if look.tint is not None:
        amount = float(np.clip(1 - look.flicker, 0, 1))
        col[:] = col * (1 - amount) + np.array(look.tint, np.float32) * amount

    chars, rgb = _to_text(lum, col, lay, per, charset)
    if look.glitch > 0:
        _glitch(chars, rgb, look.glitch, t, look.seed)
    return Frame(chars, rgb)


def _eyeball(lum, col, inside, Xf, Yf, up_f, lo_f, a, b, o, gx, gy, look, t, detail):
    x, y = Xf[inside], Yf[inside]
    du, dl = y - up_f[inside], lo_f[inside] - y
    xn = x / a
    R = a * 1.08
    z = np.sqrt(np.clip(R * R - x * x - y * y, 0, None))
    px, py, pz = x / R, y / R, z / R
    lx, ly, lz = (float(v) for v in LIGHT)
    lam = np.clip(px * lx + py * ly + pz * lz, 0, 1)

    # Gaze turns the ball; the iris is a cap on its surface, so it slides and foreshortens
    # naturally while the lids and the shape of the eye stay put.
    yaw, pitch = gx * 0.52, gy * 0.40
    # Plain floats: NumPy scalars would quietly promote every float32 array to float64.
    n = (math.sin(yaw) * math.cos(pitch), math.sin(pitch), math.cos(yaw) * math.cos(pitch))
    norm = math.hypot(n[2], n[0])
    e1 = (n[2] / norm, 0.0, -n[0] / norm)
    e2 = (n[1] * e1[2] - n[2] * e1[1], n[2] * e1[0] - n[0] * e1[2], n[0] * e1[1] - n[1] * e1[0])
    theta = np.arccos(np.clip(px * n[0] + py * n[1] + pz * n[2], -1, 1))
    th_iris = math.asin(min(0.95, 0.44 * a / R))
    old_scale = IRIS_SCALE.get(look.theme_from, 1.0)
    size = old_scale + (IRIS_SCALE.get(look.theme, 1.0) - old_scale) * look.theme_mix
    if size != 1.0:
        th_iris = math.asin(min(0.95, 0.44 * a * size / R))
    r = theta / th_iris
    phi = np.arctan2(px * e2[0] + py * e2[1] + pz * e2[2], px * e1[0] + pz * e1[2])

    # Sclera: lit from the upper left, shadowed by the upper lid, pinker and darker at the corners.
    sl = 0.80 * (0.40 + 0.60 * lam) * (1 - 0.68 * np.abs(xn) ** 2.2)
    sl *= (0.12 + 0.88 * _ss(0, 0.32 * b, du) ** 1.3) * (0.50 + 0.50 * _ss(0, 0.14 * b, dl))
    sl *= 1 - 0.30 * (1 - _ss(1.0, 1.2, r))
    sc = SCLERA + (FLESH - SCLERA) * (0.55 * np.abs(xn) ** 3)[:, None]
    bloom = (0.20 * (1 - _ss(1.0, 1.4, r)))[:, None]
    tone = np.array(look.iris, np.float32)
    sc = sc * (1 - bloom) + tone * bloom
    if detail >= 1 and look.veins > 0:
        u = phi / (2 * math.pi) * 40
        warp = _noise(u * 0.5 + 3, theta * 4, 20)
        ridge = 1 - _ss(0.0, 0.06, np.abs(_noise(u + 2.5 * warp, theta * 9, 40) - 0.5))
        fine = 1 - _ss(0.0, 0.035, np.abs(_noise(u * 2.3, theta * 21 + 50, 92) - 0.5))
        reach = _ss(1.15, 2.2, r) * (0.35 + 0.65 * np.abs(xn) ** 1.5) * look.veins
        vein = np.clip((ridge + 0.6 * fine) * reach, 0, 1)
        sc = sc * (1 - 0.8 * vein[:, None]) + VEIN * (0.8 * vein[:, None])
        sl *= 1 - 0.35 * vein

    # Pink caruncle in the inner corner.
    near = np.flatnonzero(x < -0.8 * a)
    if near.size:
        xs, ys = x[near], y[near]
        blob = ((xs + 0.93 * a) / (0.085 * a)) ** 2 + ((ys - 0.136 * b) / (0.16 * b)) ** 2
        car = (1 - _ss(0.5, 1.0, blob)) * _ss(0, 0.05 * b, du[near])
        sl[near] = sl[near] * (1 - car) + car * (0.42 + 0.14 * _noise(xs * 3, ys * 3 + 70))
        sc[near] = sc[near] * (1 - car[:, None]) + FLESH * car[:, None]

    # Iris and pupil, worked out only where they can appear.
    old_light = SCLERA_LIGHT.get(look.theme_from, 1.0)
    light = old_light + (SCLERA_LIGHT.get(look.theme, 1.0) - old_light) * look.theme_mix
    pale = 0.28 * ((look.theme_from not in {"original", "void"}) * (1 - look.theme_mix)
                   + (look.theme not in {"original", "void"}) * look.theme_mix)
    if light != 1.0:
        sl *= light
    if pale:
        sc += (WHITE - sc) * pale * _ss(0.0, 0.30, sl)[:, None]
    sel = r < 1.03
    if sel.any():
        args = (r[sel], phi[sel], du[sel], lam[sel], b, 0.44 * a, look, tone, t, detail)
        il, ic = _paint_iris(look.theme, *args)
        if look.theme_mix < 1 and look.theme_from != look.theme:
            old_lum, old_col = _paint_iris(look.theme_from, *args)
            il = old_lum * (1 - look.theme_mix) + il * look.theme_mix
            ic = old_col * (1 - look.theme_mix) + ic * look.theme_mix
        k = (1 - _ss(0.965, 1.02, r[sel]))
        sl[sel] = sl[sel] * (1 - k) + il * k
        sc[sel] = sc[sel] * (1 - k[:, None]) + ic * k[:, None]

    # Wet highlights on the cornea: a soft window and a small second glint. They ride with the
    # cornea but lag the iris, which is what sells the curvature.
    rproj = R * math.sin(th_iris)
    ccx, ccy = R * n[0] * 0.75, R * n[1] * 0.75
    hx, hy = ccx - 0.22 * rproj, ccy - 0.27 * rproj  # straddles the pupil's rim
    near = np.flatnonzero((np.abs(x - hx) < 1.6 * rproj) & (np.abs(y - hy) < 1.6 * rproj))
    if near.size and o > 0.2:
        xs, ys, dus = x[near], y[near], du[near]
        dx, dy = (xs - hx) / (0.17 * rproj), (ys - hy) / (0.12 * rproj)
        spec = np.exp(-np.minimum(dx ** 4 + dy ** 4, 60) * 1.3)
        if detail >= 2:
            spec *= (1 - 0.7 * np.exp(-(dx / 0.16) ** 2)) * (1 - 0.6 * np.exp(-(dy / 0.22) ** 2))
        gx2, gy2 = ccx + 0.28 * rproj, ccy + 0.30 * rproj
        spec += 0.8 * np.exp(-((xs - gx2) ** 2 + (ys - gy2) ** 2) / (0.055 * rproj) ** 2)
        spec = np.clip(spec, 0, 1) * _ss(0, 0.06 * b, dus)
        if light < 1.0:
            spec *= 0.4 + 0.6 * light
        sheen = 0.09 * np.exp(-((xs - hx) ** 2 + (ys - hy) ** 2) / (0.8 * rproj) ** 2) * _ss(0, 0.3 * b, dus)
        base = sl[near]
        sl[near] = base * (1 - spec) + spec + sheen * _ss(0.03, 0.15, base)  # never lifts the pupil
        sc[near] = sc[near] * (1 - spec[:, None]) + WHITE * spec[:, None]

    lum[inside] = sl
    col[inside] = sc


def _paint_iris(name, r, phi, du, lam, b, radius, look, tone, t, detail):
    paint = SHADERS.get(name)
    if paint is None:
        return _iris(r, phi, du, lam, b, radius, look, tone, t, detail)
    pupil = float(np.clip(0.27 * look.pupil, 0.12, 0.57))
    energy = paint(r, phi, r * np.cos(phi), r * np.sin(phi), pupil, 0.0 if look.still else t, detail)
    rim = ring(r, 0.923, 0.043)
    light = (0.37 + 0.63 * _ss(0, 0.24 * b, du)) * (0.72 + 0.28 * lam)
    luminance = (energy + (0.10 if name == "void" else 0.21) * rim) * light * (1 + look.glow)
    core = tone ** 0.72
    if name == "crimson":
        core = 0.26 * core + 0.74 * np.array([1.0, 0.04, 0.15], np.float32)
    colour = core * (0.55 + 0.38 * np.clip(energy, 0, 1))[:, None]
    edge_tone = np.asarray(look.accent) if look.accent is not None else tone
    colour = colour * (1 - rim[:, None]) + edge_tone * rim[:, None]
    if look.scan is not None:
        beam = ring((phi - 2.2 * t + math.pi) % (2 * math.pi) - math.pi, 0, 0.22)
        luminance += 0.15 * beam * _ss(0.05, 0.3, energy)
    return luminance.astype(np.float32), colour.astype(np.float32)


def _iris(r, phi, du, lam, b, radius, look, tone, t, detail):
    rp = float(np.clip(0.30 * look.pupil, 0.13, 0.62))
    turn = phi / (2 * math.pi)
    edge = rp * (1 + 0.07 * (_noise(turn * 24, 3.0, 24) - 0.5))  # pupil margins are never perfect
    rc = rp + (1 - rp) * 0.33 + 0.05 * (_noise(turn * 16, 11.0, 16) - 0.5)  # zigzag collarette
    wavy = turn + 0.012 * np.sin(r * 8 + phi * 3)
    # Fibre counts follow the iris's size on screen, so they resolve instead of turning to noise.
    k1, k2, k3 = (int(np.clip(radius * m, lo, hi)) for m, lo, hi in ((2.4, 24, 160), (1.3, 16, 72), (2.6, 32, 150)))
    fine = _noise(wavy * k1, r * 7, k1)
    coarse = 0.6 * _noise(wavy * k2, r * 3.2 + 5, k2) + 0.4 * _noise(wavy * k3, r * 9 + 9, k3)
    coarse = np.clip(coarse ** 1.5 * 1.45, 0, 1)
    inner = r < rc
    il = np.where(inner, 0.55 + 0.40 * fine, 0.34 + 0.62 * coarse)
    if detail >= 1:
        crypt = _ss(0.64, 0.80, _noise(wavy * 26, r * 4.5 + 2, 26))
        crypt *= _ss(rc + 0.02, rc + 0.10, r) * (1 - _ss(0.80, 0.90, r))
        ring = np.sin((r * 10 + 0.8 * _noise(turn * 12, 4.0, 12)) * math.pi)
        furrow = np.exp(-(ring ** 2) / 0.03) * _ss(0.62, 0.75, r) * (1 - _ss(0.93, 0.98, r))
        il *= (1 - 0.65 * crypt) * (1 - 0.30 * furrow)
    il += 0.30 * np.exp(-(((r - rc) / 0.03) ** 2))
    il *= 1 - 0.85 * _ss(0.84, 1.0, r)  # dark limbal ring
    ruff = (r >= edge) & (r < edge + 0.035)
    il = np.where(ruff, 0.16 + 0.14 * fine, il)
    il *= (0.40 + 0.60 * _ss(0, 0.24 * b, du)) * (0.78 + 0.22 * lam) * (1 + look.glow)

    pale, deep = tone ** 0.55, tone ** 1.6
    zone = _ss(rc + 0.06, rc - 0.04, r)[:, None]
    ic = deep * (1 - zone) + (0.55 * tone + 0.45 * pale) * zone
    ic = ic + ((coarse - 0.5) * 0.30)[:, None] * (pale - deep)
    ic = np.where(ruff[:, None], deep * 0.8, ic)
    if look.accent is not None:
        k = np.exp(-(((r - 0.90) / 0.06) ** 2))
        ic = ic * (1 - 0.9 * k[:, None]) + np.array(look.accent, np.float32) * (0.9 * k[:, None])
        il = np.maximum(il, 0.55 * k * (0.5 + 0.5 * _ss(0, 0.3 * b, du)))
    if look.scan is not None:
        sweep = (phi - t * 2.2 + math.pi) % (2 * math.pi) - math.pi
        beam = np.exp(-(sweep ** 2) / 0.05) * (r > edge) * 0.5
        il = il + beam * 0.35
        ic = ic * (1 - beam[:, None]) + SCAN * beam[:, None]
    # The pupil is black, with only a dim crescent of reflected light in its lower half so it
    # reads as a deep opening rather than a flat disc.
    pupil = r < edge
    inside = r / np.maximum(edge, 1e-3)
    angle = (phi - 0.9 + math.pi) % (2 * math.pi) - math.pi
    crescent = np.exp(-(((inside - 0.78) / 0.08) ** 2) - (angle / 0.45) ** 2) * 0.16
    il = np.where(pupil, crescent, il)
    ic = np.where(pupil[:, None], tone * 0.35 + 0.25, ic)
    return il.astype(np.float32), ic.astype(np.float32)


def _surround(lum, col, out, Xf, Yf, up_f, lo_f, upo_f, yc_f, a, b, o, lay, look, t, detail):
    # Only samples inside the fade-out radius get any shading; beyond it are only a few motes.
    reach_all = np.sqrt((Xf / a) ** 2 + ((Yf - yc_f) / (1.45 * b)) ** 2)
    grain_all = lay.grain
    motes = (grain_all > 0.996) & out & (reach_all < 2.3)
    lum[motes] = 0.09 * (0.5 + 0.5 * np.sin(t * 0.8 + grain_all[motes] * 900)) * _ss(2.3, 1.1, reach_all[motes])
    col[motes] = SKIN
    out = out & (reach_all < 1.56)
    if not out.any():
        return
    x, y = Xf[out], Yf[out]
    up, lo, upo = up_f[out], lo_f[out], upo_f[out]
    reach = reach_all[out]
    xn = x / a
    s = np.clip(1 - xn * xn, 0, None)
    along = _ss(1.04, 0.80, np.abs(xn))  # lid features fade out past the corners
    top = y < (up + lo) / 2
    v = up - y  # height above the upper lid edge
    w = y - lo  # depth below the lower lid edge
    grain = grain_all[out]
    texture = lay.skin[out]

    colour = np.broadcast_to(SKIN, x.shape + (3,)).copy()

    # Upper lid: a lit margin above the lash line, a faint fold and one clean crease highlight.
    crease = upo + (up - upo) * 0.6 - 0.30 * b * s ** 0.5 - 0.04 * b  # sinks as the lid closes
    margin = 0.50 * np.exp(-(((v - 0.95) / 0.70) ** 2)) * along
    fold = 0.06 * np.exp(-np.clip(v - 1.4, 0, None) / (0.12 * b)) * (y > crease) * along
    ridge = 0.20 * np.exp(-(((y - crease + 0.6) / 0.9) ** 2)) * along * s ** 0.4
    upper = margin + fold + ridge
    # Lower lid: a moist pink rim with a glint, then one soft arc under the eye.
    rim = 0.40 * np.exp(-(((w - 0.4) / 0.4) ** 2)) * along
    glint = 0.30 * np.exp(-(((w - 0.12) / 0.14) ** 2)) * along * (_noise(x * 0.7, 3.0) > 0.55)
    under = 0.07 * np.exp(-(((w - 0.24 * b) / 1.6) ** 2)) * s ** 1.5
    lower = 0.06 * np.exp(-w / (0.08 * b)) + rim + glint + under
    sk = np.where(top, upper, lower)
    wet = ~top & (w < 1.0)
    colour[wet] = FLESH

    if detail >= 1 and o > 0.12:
        # Lashes: strands leaving the lid margin and curling outwards, longer in the middle.
        length = b * (0.16 + 0.14 * s)
        tt = np.clip(v / length, 0, 1.5)
        lean = 0.95 * xn
        k = (xn - lean * 0.28 * tt ** 1.4) * 16
        idx = np.floor(k)
        frac = k - idx - 0.5 - (_hash(idx) - 0.5) * 0.5
        dist = np.abs(frac) * (a / 16)
        span = 0.55 + 0.45 * _hash(idx, 3)
        lash = np.exp(-((dist / 0.80) ** 2)) * (tt < span) * (1 - np.clip(tt / span, 0, 1)) ** 0.6
        lash *= (top & (v > 0.35)) * along * min(1.0, o * 3)
        # Sparser, shorter lashes under the lower lid.
        tl = np.clip(w / (0.05 * b), 0, 1.5)
        kl = (xn - 0.95 * xn * 0.05 * tl) * 20
        il = np.floor(kl)
        dl = np.abs(kl - il - 0.5 - (_hash(il, 9) - 0.5) * 0.5) * (a / 20)
        low_lash = np.exp(-((dl / 0.28) ** 2)) * (tl < 1) * (1 - tl) * (~top) * (w > 0.9) * along
        strand = np.clip(lash * 0.90 + low_lash * 0.35, 0, 0.9)
        sk = sk * (1 - strand) + strand
        colour = colour * (1 - strand[:, None]) + LASH * strand[:, None]

    sk = sk * (0.70 + 0.60 * texture)
    sk *= 1 - _ss(0.78, 1.40, reach + 0.30 * (grain - 0.5))  # a ragged fade into the dark
    lum[out] = np.maximum(lum[out], sk)
    col[out] = colour


def _to_text(lum, col, lay, per, charset):
    height, width, _ = lay.shape
    region = lum.reshape(height, width, 6, per).mean(-1)
    level = region.mean(-1)
    ramp_chars, cuts = _ramp()
    # Ordered dither between neighbouring densities hides the steps of a short ramp.
    chars = ramp_chars[np.searchsorted(cuts, level + lay.dither[..., 0] * 1.4 * (level > 0.06))]

    peak, low = region.max(-1), region.min(-1)
    edge = (peak - low > EDGE[0]) & (peak - low > EDGE[1] * peak)
    if edge.any():
        cells = region[edge]
        top = cells.max(-1, keepdims=True)
        cells = top * (cells / np.maximum(top, 1e-4)) ** 1.35  # crisper shapes inside the cell
        cells = np.hstack([cells, DENSITY_WEIGHT * cells.mean(1, keepdims=True)])
        glyph_chars, ink, ink_sq = _glyphs(charset)
        chars[edge] = glyph_chars[(ink_sq[None, :] - 2 * cells @ ink.T).argmin(1)]

    weight = (lum + 0.03).reshape(height, width, -1)
    tint = (col.reshape(height, width, -1, 3) * weight[..., None]).sum(2) / weight.sum(2)[..., None]
    fg = tint * (0.16 + 1.10 * level ** 0.75)[..., None]
    fg /= np.maximum(fg.max(-1, keepdims=True), 1.0)
    return chars, (np.clip(fg, 0, 1) * 255).astype(np.uint8)


def _glitch(chars, rgb, amount, t, seed):
    """Tear rows sideways and split their colours, like a damaged signal."""
    rng = np.random.default_rng(int(t * 14) + seed)
    height, width = chars.shape
    for row in np.nonzero(rng.random(height) < amount * 0.3)[0]:
        shift = int(rng.integers(-9, 10) * amount)
        chars[row] = np.roll(chars[row], shift)
        rgb[row] = np.roll(rgb[row], shift, axis=0)
        if rng.random() < 0.65:
            hit = rng.random(width) < 0.3
            rgb[row][hit] = GLITCH_TINTS[rng.integers(0, len(GLITCH_TINTS))]
        if rng.random() < 0.3:
            start = int(rng.integers(0, width))
            span = slice(start, min(width, start + int(rng.integers(3, 14))))
            chars[row][span] = GLITCH[rng.integers(0, len(GLITCH), span.stop - span.start)]
