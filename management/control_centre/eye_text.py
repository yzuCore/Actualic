from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np

GLYPHS = "".join(chr(code) for code in range(32, 127))
_INK = (
    "000000dede66dc0000hiqp55nkrshbrhlq7bmhvvcdab0000bcj2accb1ibakkaa0055mn440055fd0077000055771ee9a0"
    "gjssa9geembdageidb9g8n99ajmq06h9dk98eapl9abkbf71hhqpbahgip97669a7766abfd28id1700ii0092di717hdd73"
    "imxzogefpp66jhqqc9gbn4abkgmmd8i9pbb9i9n760hcnkacdcpo66hhijbb9h4j98hdvg67d0l4aakkrr66mdqv6ahimlaa"
    "jhod60himlfoigom67i9gkbajjfg55dclkaaedlj77dcvv99femm77fejj55cljedbh8h2h8e29e0a7h1h6gcc56000000cc"
    "72000089ksbblaomb98an8998lmobb89rka9imph639csmqolank66gcikab9g4jagf7rk68gffkabdcyyaaaamk669annaa"
    "baoml98bnobk9bna6088ij99kbnb7a55klab65kk7755tt9966mm7765kklb9bjic9dfl9cfegegcdfd8kec00ee00"
)
CHARSET = " .,:;'`\"^-_~=+*<>!|/\\()#%&@"
RAMP = " `'.^:*;+!cxeoa#%&@"
DENSITY_WEIGHT = 3.0
EDGE = (0.14, 0.38)

GLITCH = np.array(list("#%&$/\\|=+<>"))
GLITCH_TINTS = np.array([[255, 60, 90], [80, 225, 255], [235, 235, 245]], np.uint8)


@dataclass(frozen=True)
class Frame:
    chars: np.ndarray
    rgb: np.ndarray
    bg: np.ndarray | None = None


def blank(width, height):
    width, height = max(int(width), 0), max(int(height), 0)
    return Frame(np.full((height, width), " "), np.zeros((height, width, 3), np.uint8))


@lru_cache(maxsize=1)
def _lattice():
    return np.random.default_rng(20261212).random((256, 256), dtype=np.float32)


@lru_cache(maxsize=1)
def _rows():
    return np.vstack([_lattice(), _lattice()[:1]]).ravel()


def noise(u, v, period=256):
    cells = _rows()
    u, v = np.asarray(u, np.float32), np.asarray(v, np.float32)
    iu, iv = np.floor(u), np.floor(v)
    fu, fv = u - iu, v - iv
    fu = fu * fu * (3 - 2 * fu)
    fv = fv * fv * (3 - 2 * fv)
    iu = iu.astype(np.int64) % period
    beside = (iu + 1) % period
    row = (iv.astype(np.int64) & 255) << 8
    a = cells.take(row + iu)
    a = a + (cells.take(row + beside) - a) * fu
    row = row + 256
    b = cells.take(row + iu)
    b = b + (cells.take(row + beside) - b) * fu
    return a + (b - a) * fv


def hashed(index, salt=0):
    index = np.asarray(index, np.int64)
    return _lattice()[(index * 7 + salt * 31) & 255, (index * 13 + salt * 17 + 5) & 255]


def ss(edge0, edge1, x):
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def fbm(u, v, octaves=3):
    total, size = 0.0, 0.5
    for i in range(octaves):
        total = total + size * noise(u * 2 ** i + 17 * i, v * 2 ** i + 31 * i)
        size *= 0.5
    return total / (1 - 0.5 ** octaves)


@lru_cache(maxsize=4)
def _glyphs(charset):
    every = np.array([[int(_INK[i * 6 + k], 36) / 35 for k in range(6)] for i in range(len(GLYPHS))])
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


@lru_cache(maxsize=6)
def _dither(width, height):
    rng = np.random.default_rng(width * 7919 + height * 104729)
    return (rng.random((height, width), dtype=np.float32) - 0.5) * 0.09


def to_frame(image, shade=0.0, charset=CHARSET):
    height, width = image.shape[0] // 3, image.shape[1] // 2
    image = np.clip(image, 0, 1)
    peak = image.max(-1)
    lum = 0.55 * peak + 0.45 * (image @ np.array([0.30, 0.59, 0.11], np.float32))
    region = lum.reshape(height, 3, width, 2).transpose(0, 2, 1, 3).reshape(height, width, 6)
    colour = image.reshape(height, 3, width, 2, 3).mean((1, 3))
    level = region.mean(-1)
    ramp_chars, cuts = _ramp()
    chars = ramp_chars[np.searchsorted(cuts, level + _dither(width, height) * (level > 0.06))]

    high, low = region.max(-1), region.min(-1)
    edge = (high - low > EDGE[0]) & (high - low > EDGE[1] * high)
    behind = np.ones_like(level)
    if edge.any():
        behind[edge] = np.clip(1.3 * low[edge] / np.maximum(level[edge], 1e-4), 0, 1)
        level = np.where(edge, 0.45 * level + 0.55 * high, level)
        cells = region[edge]
        top = cells.max(-1, keepdims=True)
        cells = top * (cells / np.maximum(top, 1e-4)) ** 1.35
        cells = np.hstack([cells, DENSITY_WEIGHT * cells.mean(1, keepdims=True)])
        glyph_chars, ink, ink_sq = _glyphs(charset)
        chars[edge] = glyph_chars[(ink_sq[None, :] - 2 * cells @ ink.T).argmin(1)]

    tint = colour / np.maximum(colour.max(-1, keepdims=True), 1e-3)
    fg = tint * np.clip(0.12 + 1.08 * level ** 0.72, 0, 1)[..., None]
    shade = np.asarray(shade, np.float32) * behind
    bg = (np.clip(colour * shade[..., None], 0, 1) * 255).astype(np.uint8) if shade.any() else None
    return Frame(chars, (np.clip(fg, 0, 1) * 255).astype(np.uint8), bg)


def tear(chars, rgb, amount, t, seed):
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
