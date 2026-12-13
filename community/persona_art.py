"""Original persona artwork, drawn from Actualic's own star mark and wordmark.

Nothing here uses third-party art: each persona recolours the brand mark and
draws its own background, so the result can be regenerated and reviewed as code.
Output is PNG bytes: a 512 px avatar and a 1360 × 480 banner (Discord's 17:6).
"""

import math
import random
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

ASSETS = Path(__file__).resolve().parent.parent / "web" / "brand" / "assets"
AVATAR = 512
BANNER = (1360, 480)


def _shape(name, height):
    """The brand artwork's alpha channel, scaled to a height."""
    with Image.open(ASSETS / name) as image:
        alpha = image.convert("RGBA").getchannel("A")
        alpha = alpha.crop(alpha.getbbox())
    width = round(alpha.width * height / alpha.height)
    return alpha.resize((width, height), Image.LANCZOS)


def _gradient(size, stops, *, vertical=True, angle=None):
    """A smooth multi-stop gradient. stops: [(position 0–1, (r, g, b)), ...]."""
    width, height = size
    span = height if vertical else width
    line = Image.new("RGB", (1, span) if vertical else (span, 1))
    pixels = line.load()
    for i in range(span):
        t = i / max(1, span - 1)
        for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
            if p0 <= t <= p1:
                k = (t - p0) / max(1e-6, p1 - p0)
                colour = tuple(round(a + (b - a) * k) for a, b in zip(c0, c1))
                break
        pixels[(0, i) if vertical else (i, 0)] = colour
    image = line.resize(size, Image.BILINEAR)
    if angle:
        big = line.resize((int(math.hypot(*size)) + 2,) * 2, Image.BILINEAR).rotate(angle, Image.BILINEAR)
        image = big.crop(((big.width - width) // 2, (big.height - height) // 2,
                          (big.width + width) // 2, (big.height + height) // 2))
    return image.convert("RGBA")


def _fill(mask, fill):
    layer = (fill if isinstance(fill, Image.Image) else Image.new("RGBA", mask.size, fill)).copy()
    layer.putalpha(ImageChops.multiply(mask, layer.getchannel("A")))
    return layer


def _glow(canvas, mask, at, colour, radius, strength=1.0):
    halo = Image.new("L", canvas.size, 0)
    halo.paste(mask, at)
    halo = halo.filter(ImageFilter.GaussianBlur(radius)).point(lambda v: min(255, int(v * strength)))
    canvas.alpha_composite(_fill(halo, colour))


def _sparkle(draw, x, y, size, colour):
    """A four-point sparkle."""
    s, w = size, max(1, size // 5)
    draw.polygon([(x, y - s), (x + w, y - w), (x + s, y), (x + w, y + w),
                  (x, y + s), (x - w, y + w), (x - s, y), (x - w, y - w)], fill=colour)


def _heart(draw, x, y, size, colour):
    r = size / 2
    draw.ellipse((x - size, y - r, x, y + r), fill=colour)
    draw.ellipse((x, y - r, x + size, y + r), fill=colour)
    draw.polygon([(x - size + 1, y + r * 0.35), (x + size - 1, y + r * 0.35), (x, y + size * 1.25)], fill=colour)


def _scatter(size, count, seed, margin=0, avoid=None):
    rng = random.Random(seed)
    points = []
    while len(points) < count:
        x, y = rng.uniform(margin, size[0] - margin), rng.uniform(margin, size[1] - margin)
        if avoid and avoid[0] < x < avoid[2] and avoid[1] < y < avoid[3]:
            continue
        points.append((x, y, rng.random()))
    return points


def _png(image):
    out = BytesIO()
    image.convert("RGBA").save(out, "PNG", optimize=True)
    return out.getvalue()


# Themes ------------------------------------------------------------------------

def _cute(size, mark, at, *, banner):
    canvas = _gradient(size, [(0, (255, 214, 232)), (0.55, (240, 206, 255)), (1, (205, 190, 255))], angle=-25)
    draw = ImageDraw.Draw(canvas)
    area = (at[0] - 30, at[1] - 30, at[0] + mark.width + 30, at[1] + mark.height + 30)
    for i, (x, y, r) in enumerate(_scatter(size, 34 if banner else 16, 11, 20, area)):
        colour = (255, 255, 255, 150 + int(80 * r)) if i % 3 else (255, 150, 196, 190)
        (_heart if i % 2 else _sparkle)(draw, x, y, 7 + int(r * (16 if banner else 12)), colour)
    shadow = Image.new("L", size, 0)
    shadow.paste(mark, (at[0] + 6, at[1] + 10))
    canvas.alpha_composite(_fill(shadow.filter(ImageFilter.GaussianBlur(10)), (226, 110, 165, 150)))
    _glow(canvas, mark, at, (255, 255, 255, 255), 12, 0.5)
    canvas.alpha_composite(_fill(mark.filter(ImageFilter.MaxFilter(5)), (240, 130, 186, 230)), at)
    canvas.alpha_composite(_fill(mark, (255, 255, 255, 255)), at)
    return canvas


def _dark(size, mark, at, *, banner):
    canvas = _gradient(size, [(0, (8, 7, 14)), (0.6, (15, 11, 28)), (1, (24, 14, 44))])
    glow = Image.new("L", size, 0)
    cx, cy = at[0] + mark.width // 2, at[1] + mark.height // 2
    radius = int(max(mark.size) * 0.75)
    ImageDraw.Draw(glow).ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=140)
    canvas.alpha_composite(_fill(glow.filter(ImageFilter.GaussianBlur(radius // 2)), (110, 60, 210, 255)))
    draw = ImageDraw.Draw(canvas)
    for x, y, r in _scatter(size, 90 if banner else 40, 7):
        dot = 1 + int(r * 2.2)
        draw.ellipse((x, y, x + dot, y + dot), fill=(214, 200, 255, 60 + int(140 * r)))
    _glow(canvas, mark, at, (150, 100, 255, 255), 20, 0.9)
    _glow(canvas, mark, at, (190, 160, 255, 255), 6, 0.8)
    face = _gradient(mark.size, [(0, (238, 232, 255)), (1, (178, 150, 255))])
    canvas.alpha_composite(_fill(mark, face), at)
    return canvas


def _y2k(size, mark, at, *, banner):
    canvas = _gradient(size, [(0, (140, 236, 255)), (0.45, (206, 176, 255)), (1, (255, 184, 232))], angle=35)
    width, height = size
    grid = Image.new("RGBA", size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    horizon = int(height * 0.62)
    for i in range(1, 14):  # Receding horizontal lines.
        y = horizon + (height - horizon) * (i / 13) ** 1.8
        gd.line((0, y, width, y), fill=(255, 255, 255, 120), width=2)
    for i in range(-14, 15):  # Lines converging on a vanishing point.
        gd.line((width / 2 + i * 24, horizon, width / 2 + i * width / 9, height), fill=(255, 255, 255, 110), width=2)
    canvas.alpha_composite(grid)
    draw = ImageDraw.Draw(canvas)
    area = (at[0] - 20, at[1] - 20, at[0] + mark.width + 20, at[1] + mark.height + 20)
    for x, y, r in _scatter((width, horizon), 18 if banner else 9, 3, 16, area):
        _sparkle(draw, x, y, 8 + int(r * (22 if banner else 14)), (255, 255, 255, 235))
    outline = mark.filter(ImageFilter.MaxFilter(9))
    pad = Image.new("L", size, 0)
    pad.paste(outline, at)
    canvas.alpha_composite(_fill(pad, (58, 40, 110, 255)))
    chrome = _gradient(mark.size, [(0, (255, 255, 255)), (0.38, (196, 206, 228)), (0.5, (120, 128, 160)),
                                   (0.56, (235, 240, 255)), (1, (170, 196, 255))])
    canvas.alpha_composite(_fill(mark, chrome), at)
    shine = Image.new("L", mark.size, 0)
    ImageDraw.Draw(shine).polygon([(0, mark.height * 0.1), (mark.width * 0.55, 0), (mark.width * 0.3, mark.height * 0.42),
                                   (0, mark.height * 0.5)], fill=110)
    canvas.alpha_composite(_fill(ImageChops.multiply(shine, mark), (255, 255, 255, 255)), at)
    return canvas


def _snowflake(draw, x, y, size, colour):
    for k in range(6):
        angle = math.pi / 3 * k
        ex, ey = x + math.cos(angle) * size, y + math.sin(angle) * size
        draw.line((x, y, ex, ey), fill=colour, width=max(1, size // 6))
        for f in (0.55,):  # One pair of small branches per arm.
            bx, by = x + math.cos(angle) * size * f, y + math.sin(angle) * size * f
            for turn in (-0.6, 0.6):
                draw.line((bx, by, bx + math.cos(angle + turn) * size * 0.35, by + math.sin(angle + turn) * size * 0.35),
                          fill=colour, width=max(1, size // 8))


def _bat(draw, x, y, size, colour):
    s = size
    draw.polygon([(x - s, y - s * 0.2), (x - s * 0.6, y - s * 0.05), (x - s * 0.45, y + s * 0.25), (x - s * 0.25, y + s * 0.05),
                  (x, y + s * 0.3), (x + s * 0.25, y + s * 0.05), (x + s * 0.45, y + s * 0.25), (x + s * 0.6, y - s * 0.05),
                  (x + s, y - s * 0.2), (x + s * 0.3, y - s * 0.1), (x + s * 0.12, y - s * 0.3), (x, y - s * 0.12),
                  (x - s * 0.12, y - s * 0.3), (x - s * 0.3, y - s * 0.1)], fill=colour)


def _burst(draw, x, y, size, colour):
    """A firework: rays with a dot at each tip."""
    for k in range(14):
        angle = math.tau * k / 14
        ex, ey = x + math.cos(angle) * size, y + math.sin(angle) * size
        draw.line((x + math.cos(angle) * size * 0.3, y + math.sin(angle) * size * 0.3, ex, ey), fill=colour, width=2)
        draw.ellipse((ex - 2.5, ey - 2.5, ex + 2.5, ey + 2.5), fill=colour)


def _christmas(size, mark, at, *, banner):
    canvas = _gradient(size, [(0, (12, 32, 58)), (0.7, (18, 52, 70)), (1, (28, 74, 72))])
    width, height = size
    draw = ImageDraw.Draw(canvas)
    area = (at[0] - 24, at[1] - 24, at[0] + mark.width + 24, at[1] + mark.height + 24)
    for i, (x, y, r) in enumerate(_scatter(size, 40 if banner else 18, 25, 10, area)):
        if i % 3 == 0:
            _snowflake(draw, x, y, 6 + int(r * (14 if banner else 10)), (230, 244, 255, 170 + int(70 * r)))
        else:
            dot = 2 + int(r * 3)
            draw.ellipse((x, y, x + dot, y + dot), fill=(255, 255, 255, 140 + int(100 * r)))
    snow = Image.new("L", size, 0)  # Rolling snowdrifts along the bottom.
    sd = ImageDraw.Draw(snow)
    for k, cx in enumerate(range(-width // 6, width + width // 6, max(1, width // 4))):
        rise = height * (0.1 + 0.05 * (k % 2))
        sd.ellipse((cx - width // 4, height - rise, cx + width // 4, height + rise), fill=255)
    canvas.alpha_composite(_fill(snow.filter(ImageFilter.GaussianBlur(2)), (236, 244, 252, 255)))
    _glow(canvas, mark, at, (214, 48, 64, 255), 18, 1.0)
    face = _gradient(mark.size, [(0, (255, 244, 214)), (1, (236, 190, 110))])
    canvas.alpha_composite(_fill(mark.filter(ImageFilter.MaxFilter(5)), (170, 24, 44, 255)), at)
    canvas.alpha_composite(_fill(mark, face), at)
    return canvas


def _halloween(size, mark, at, *, banner):
    canvas = _gradient(size, [(0, (22, 10, 36)), (0.65, (58, 22, 52)), (1, (150, 60, 24))])
    width, height = size
    draw = ImageDraw.Draw(canvas)
    moon = int(min(size) * (0.32 if banner else 0.26))
    mx, my = (int(width * 0.82), int(height * 0.3)) if banner else (int(width * 0.8), int(height * 0.2))
    halo = Image.new("L", size, 0)
    ImageDraw.Draw(halo).ellipse((mx - moon, my - moon, mx + moon, my + moon), fill=120)
    canvas.alpha_composite(_fill(halo.filter(ImageFilter.GaussianBlur(moon // 2)), (255, 196, 120, 255)))
    draw.ellipse((mx - moon // 2, my - moon // 2, mx + moon // 2, my + moon // 2), fill=(255, 226, 170, 255))
    area = (at[0] - 30, at[1] - 30, at[0] + mark.width + 30, at[1] + mark.height + 30)
    for x, y, r in _scatter(size, 9 if banner else 4, 31, 30, area):
        _bat(draw, x, y, 26 + int(r * (30 if banner else 16)), (14, 6, 22, 240))
    _glow(canvas, mark, at, (255, 120, 20, 255), 22, 1.0)
    face = _gradient(mark.size, [(0, (255, 196, 92)), (1, (240, 104, 24))])
    canvas.alpha_composite(_fill(mark.filter(ImageFilter.MaxFilter(5)), (40, 12, 30, 255)), at)
    canvas.alpha_composite(_fill(mark, face), at)
    return canvas


def _newyear(size, mark, at, *, banner):
    canvas = _gradient(size, [(0, (6, 8, 24)), (1, (20, 18, 52))])
    draw = ImageDraw.Draw(canvas)
    area = (at[0] - 30, at[1] - 30, at[0] + mark.width + 30, at[1] + mark.height + 30)
    palette = ((255, 214, 110), (150, 200, 255), (255, 140, 200), (190, 255, 210))
    for i, (x, y, r) in enumerate(_scatter(size, 8 if banner else 4, 41, 40, area)):
        _burst(draw, x, y, 18 + int(r * (34 if banner else 22)), palette[i % 4] + (220,))
    for x, y, r in _scatter(size, 60 if banner else 26, 43):
        draw.ellipse((x, y, x + 2, y + 2), fill=(255, 236, 190, 80 + int(150 * r)))
    _glow(canvas, mark, at, (255, 200, 90, 255), 18, 0.55)
    gold = _gradient(mark.size, [(0, (255, 246, 210)), (0.5, (240, 196, 92)), (1, (200, 140, 40))])
    canvas.alpha_composite(_fill(mark.filter(ImageFilter.MaxFilter(5)), (60, 36, 8, 255)), at)
    canvas.alpha_composite(_fill(mark, gold), at)
    return canvas


def _aprilfools(size, mark, at, *, banner):
    width, height = size
    canvas = Image.new("RGBA", size)
    draw = ImageDraw.Draw(canvas)
    stripes = ((255, 92, 92), (255, 176, 60), (255, 236, 80), (96, 220, 120), (80, 170, 255), (180, 110, 255))
    band = max(1, width // 9)
    for i, x in enumerate(range(-height, width + height, band)):  # Diagonal rainbow stripes.
        draw.polygon([(x, 0), (x + band, 0), (x + band - height, height), (x - height, height)], fill=stripes[i % 6] + (255,))
    for x, y, r in _scatter(size, 50 if banner else 22, 47):
        w = 4 + int(r * 8)
        draw.rectangle((x, y, x + w, y + w // 2), fill=(255, 255, 255, 200))
    flipped = mark.transpose(Image.Transpose.ROTATE_180)  # Upside down, on purpose.
    canvas.alpha_composite(_fill(flipped.filter(ImageFilter.MaxFilter(11)), (20, 20, 30, 255)), at)
    canvas.alpha_composite(_fill(flipped, (255, 255, 255, 255)), at)
    return canvas


THEMES = {
    "cute": _cute, "dark": _dark, "y2k": _y2k,
    "christmas": _christmas, "halloween": _halloween, "newyear": _newyear, "aprilfools": _aprilfools,
}


@lru_cache(maxsize=16)
def render(persona):
    """(avatar PNG, banner PNG) for a persona. Cached: the art is deterministic."""
    theme = THEMES[persona]
    mark = _shape("actualic-mark.png", int(AVATAR * 0.66))
    at = ((AVATAR - mark.width) // 2, (AVATAR - mark.height) // 2)
    avatar = theme((AVATAR, AVATAR), mark, at, banner=False)
    word = _shape("actualic-wordmark-light.png", int(BANNER[1] * 0.42))
    lift = 24 if persona == "y2k" else 40 if persona == "christmas" else 0  # Keep clear of the grid or snow.
    at = ((BANNER[0] - word.width) // 2, (BANNER[1] - word.height) // 2 - lift)
    banner = theme(BANNER, word, at, banner=True)
    return _png(avatar), _png(banner)


def _fit_text(draw, text, size, bold, width):
    from lastfm.wrapped_card import font

    while size > 22 and draw.textlength(text, font=font(size, bold)) > width:
        size -= 2
    face = font(size, bold)
    if draw.textlength(text, font=face) > width:
        while text and draw.textlength(text + "…", font=face) > width:
            text = text[:-1]
        text = text.rstrip() + "…"
    return text, face


def render_album(cover, album, artist):
    """(avatar PNG, banner PNG) from album artwork, with Actualic's mark as a small badge."""
    from lastfm.wrapped_card import font

    with Image.open(BytesIO(cover)) as image:
        art = image.convert("RGB")
    avatar = ImageOps.fit(art, (AVATAR, AVATAR), Image.LANCZOS).convert("RGBA")
    badge = _shape("actualic-mark.png", 92)
    at = (AVATAR - badge.width - 20, AVATAR - badge.height - 20)
    _glow(avatar, badge, at, (0, 0, 0, 255), 8, 1.4)
    avatar.alpha_composite(_fill(badge, (255, 255, 255, 255)), at)

    banner = ImageOps.fit(art, BANNER, Image.LANCZOS).filter(ImageFilter.GaussianBlur(30)).convert("RGBA")
    banner.alpha_composite(Image.new("RGBA", BANNER, (8, 6, 14, 150)))
    side = 340
    thumb = ImageOps.fit(art, (side, side), Image.LANCZOS)
    shadow = Image.new("L", BANNER, 0)
    ImageDraw.Draw(shadow).rectangle((70, 78, 70 + side, 78 + side), fill=200)
    banner.alpha_composite(_fill(shadow.filter(ImageFilter.GaussianBlur(16)), (0, 0, 0, 255)))
    banner.paste(thumb, (64, 70))
    draw = ImageDraw.Draw(banner)
    x, width = 64 + side + 56, BANNER[0] - (64 + side + 56) - 64
    draw.text((x, 120), "TOP ALBUM HERE THIS WEEK", font=font(26, True), fill=(220, 214, 236))
    title, face = _fit_text(draw, album, 64, True, width)
    draw.text((x, 170), title, font=face, fill=(255, 255, 255))
    name, face = _fit_text(draw, artist, 40, False, width)
    draw.text((x, 260), name, font=face, fill=(230, 226, 240))
    draw.text((x, 360), "Cover art via Last.fm", font=font(22), fill=(190, 184, 206))
    return _png(avatar), _png(banner)
