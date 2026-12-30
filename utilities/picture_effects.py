import math
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from utilities import billboard

SCENE = (800, 560)
MOVES = 20


class NeedsNumpy(Exception):
    pass


def warp(image, source, cells=28):
    width, height = image.size

    def point(column, row):
        x, y = source(column / cells, row / cells)
        return min(max(x, 0), 1) * width, min(max(y, 0), 1) * height

    mesh = []
    for row in range(cells):
        for column in range(cells):
            box = (column * width // cells, row * height // cells, (column + 1) * width // cells, (row + 1) * height // cells)
            if box[0] < box[2] and box[1] < box[3]:
                corners = point(column, row), point(column, row + 1), point(column + 1, row + 1), point(column + 1, row)
                mesh.append((box, [value for corner in corners for value in corner]))
    return image.transform(image.size, Image.Transform.MESH, mesh, Image.Resampling.BICUBIC)


def fisheye(image):
    def source(x, y):
        dx, dy = x * 2 - 1, y * 2 - 1
        pull = min(1, math.hypot(dx, dy)) ** 0.9
        return (dx * pull + 1) / 2, (dy * pull + 1) / 2
    return warp(image, source)


def swirl(image, turn=4.2):
    def source(x, y):
        dx, dy = x * 2 - 1, y * 2 - 1
        angle = turn * max(0, 1 - math.hypot(dx, dy)) ** 1.4
        return ((dx * math.cos(angle) - dy * math.sin(angle) + 1) / 2, (dx * math.sin(angle) + dy * math.cos(angle) + 1) / 2)
    return warp(image, source, 48)


def carve(pixels, count, at_once):
    import numpy as np

    goal = pixels.shape[1] - count
    while pixels.shape[1] > goal:
        height, width = pixels.shape[:2]
        grey = pixels.sum(axis=2, dtype=np.int32)
        cost = np.abs(np.diff(grey, axis=1, append=grey[:, -1:])) + np.abs(np.diff(grey, axis=0, append=grey[-1:]))
        padded = np.full(width + 2, 1 << 30, dtype=np.int32)
        for y in range(1, height):
            padded[1:-1] = cost[y - 1]
            cost[y] += np.minimum(np.minimum(padded[:-2], padded[1:-1]), padded[2:])
        keep = np.ones((height, width), dtype=bool)
        rows, taken = np.arange(height), 0
        at = np.argsort(cost[-1])[:at_once * 6]
        paths = np.empty((height, len(at)), dtype=np.intp)
        paths[-1] = at
        walled = np.pad(cost, ((0, 0), (1, 1)), constant_values=1 << 30)
        for y in range(height - 2, -1, -1):
            row = walled[y]
            left, middle, right = row[at], row[at + 1], row[at + 2]
            at = at + np.where(left < middle, np.where(left <= right, -1, 1), np.where(right < middle, 1, 0))
            paths[y] = at
        for path in paths.T:
            if keep[rows, path].all():
                keep[rows, path] = False
                taken += 1
                if taken == min(at_once, width - goal):
                    break
        pixels = pixels[keep].reshape(height, width - taken, 3)
    return pixels


def magik(image, side=260, at_once=2):
    try:
        import numpy as np
    except ImportError:
        raise NeedsNumpy from None

    small = image.copy()
    small.thumbnail((side, side), Image.Resampling.LANCZOS)
    pixels = np.asarray(small)
    pixels = carve(pixels, int(pixels.shape[1] * 0.45), at_once)
    pixels = carve(pixels.transpose(1, 0, 2), int(pixels.shape[0] * 0.45), at_once).transpose(1, 0, 2)
    return Image.fromarray(pixels.copy()).resize(image.size, Image.Resampling.BICUBIC)


def neon(image):
    lines = image.filter(ImageFilter.GaussianBlur(1.2)).filter(ImageFilter.FIND_EDGES).convert("L")
    ImageDraw.Draw(lines).rectangle((0, 0, image.width - 1, image.height - 1), outline=0, width=3)
    lines = ImageOps.autocontrast(lines, cutoff=(0, 1)).point(lambda value: min(255, int(value * 1.7)))
    hue, colour, _ = image.filter(ImageFilter.GaussianBlur(4)).convert("HSV").split()
    lit = Image.merge("HSV", (hue, colour.point(lambda value: max(170, value)), lines)).convert("RGB")
    glow = lit.filter(ImageFilter.GaussianBlur(max(3, image.width // 90))).point(lambda value: min(255, int(value * 1.6)))
    return ImageChops.screen(lit, glow)


def rainbow(image, step):
    hue, colour, light = image.convert("HSV").split()
    return Image.merge("HSV", (hue.point(lambda value: int(value + step * 256) % 256),
                               colour.point(lambda value: max(140, value)), light)).convert("RGB")


def spin(image, step):
    side = min(320, *image.size)
    disc = ImageOps.fit(image, (side, side), Image.Resampling.LANCZOS).rotate(-360 * step, Image.Resampling.BICUBIC)
    shape = Image.new("L", (side * 2, side * 2))
    ImageDraw.Draw(shape).ellipse((2, 2, side * 2 - 3, side * 2 - 3), fill=255)
    disc.putalpha(shape.resize((side, side)).point(lambda value: 255 * (value > 127)))
    return disc


def speech_bubble(image):
    width, height = image.size
    shape = Image.new("L", image.size, 255)
    draw = ImageDraw.Draw(shape)
    draw.ellipse((-width * 0.12, -height * 0.32, width * 1.12, height * 0.17), fill=0)
    draw.polygon([(width * 0.6, height * 0.14), (width * 0.75, height * 0.12), (width * 0.56, height * 0.31)], fill=0)
    image = image.convert("RGBA")
    image.putalpha(shape)
    return image


def seen_from(corners, size):
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = corners
    dx1, dx2, dx3 = x1 - x2, x3 - x2, x0 - x1 + x2 - x3
    dy1, dy2, dy3 = y1 - y2, y3 - y2, y0 - y1 + y2 - y3
    area = dx1 * dy2 - dx2 * dy1
    g, h = (dx3 * dy2 - dx2 * dy3) / area, (dx1 * dy3 - dx3 * dy1) / area
    a, b, c = x1 - x0 + g * x1, x3 - x0 + h * x3, x0
    d, e, f = y1 - y0 + g * y1, y3 - y0 + h * y3, y0
    back = (e - f * h, c * h - b, b * f - c * e, f * g - d, a - c * g, c * d - a * f, d * h - e * g, b * g - a * h, a * e - b * d)
    width, height = size
    return [value / back[8] * scale for value, scale in zip(back[:8], (width,) * 3 + (height,) * 3 + (1, 1))]


def fade(size, top, bottom):
    mask = Image.linear_gradient("L").resize(size)
    return Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), mask)


BOARD = (92, 92), (700, 44), (700, 352), (92, 338)
CHIP = (254, 134), (546, 134), (546, 426), (254, 426)


def scaled(points, by=2):
    return [(x * by, y * by) for x, y in points]


@lru_cache(maxsize=1)
def billboard_scene():
    width, height = SCENE[0] * 2, SCENE[1] * 2
    scene, rng = fade((width, height), (21, 14, 46), (196, 92, 134)), random.Random(7)
    draw = ImageDraw.Draw(scene)
    for _ in range(130):
        x, y, size = rng.randrange(width), rng.randrange(height // 2), rng.choice((1, 1, 2, 3))
        draw.ellipse((x, y, x + size, y + size), fill=(225, 215, 250))
    for colour, low, high, lit in (((62, 36, 86), 260, 470, 0.12), ((31, 20, 50), 130, 330, 0.3)):
        x = -20
        while x < width:
            wide, tall = rng.randrange(90, 190), rng.randrange(low, high)
            top = height - tall
            draw.rectangle((x, top, x + wide, height), fill=colour)
            if rng.random() < 0.4:
                draw.line((x + wide // 2, top - 46, x + wide // 2, top), fill=colour, width=5)
            for wx in range(x + 14, x + wide - 18, 26):
                for wy in range(top + 18, height - 14, 34):
                    if rng.random() < lit:
                        draw.rectangle((wx, wy, wx + 11, wy + 16), fill=rng.choice(((255, 210, 128), (255, 178, 104), (196, 170, 255))))
            x += wide + rng.randrange(0, 16)
    left, right = (260, 300), (1190, 1238)
    for post in (left, right):
        draw.rectangle((post[0], 640, post[1], height), fill=(24, 20, 34))
        draw.rectangle((post[0] + 6, 640, post[0] + 14, height), fill=(74, 64, 98))
    for start in range(700, height, 120):
        draw.line((left[1], start, right[0], start + 90), fill=(24, 20, 34), width=9)
        draw.line((left[1], start + 90, right[0], start), fill=(24, 20, 34), width=9)
    corners = scaled(BOARD)
    outer = [(x + ox, y + oy) for (x, y), (ox, oy) in zip(corners, ((-24, -22), (26, -26), (26, 26), (-24, 22)))]
    draw.polygon(outer, fill=(20, 17, 30))
    draw.line([*outer, outer[0]], fill=(108, 96, 140), width=5)
    draw.polygon([(136, 704), (1450, 734), (1450, 756), (136, 726)], fill=(42, 36, 58))
    glow = Image.new("RGB", scene.size)
    for index in range(5):
        x = 250 + index * 270
        y = 700 + x * 0.022
        draw.line((x, y, x, y + 34), fill=(20, 17, 30), width=9)
        draw.rounded_rectangle((x - 32, y - 8, x + 32, y + 10), 7, fill=(255, 238, 200))
        ImageDraw.Draw(glow).ellipse((x - 110, y - 150, x + 110, y + 60), fill=(120, 96, 62))
    return ImageChops.screen(scene, glow.filter(ImageFilter.GaussianBlur(60))).resize(SCENE, Image.Resampling.LANCZOS)


def traces(draw, rng, width, height):
    for _ in range(95):
        x, y = rng.randrange(0, width, 20), rng.randrange(0, height, 20)
        colour = rng.choice(((36, 122, 82), (30, 106, 72), (48, 140, 94)))
        path, (dx, dy) = [(x, y)], rng.choice(((1, 0), (-1, 0), (0, 1), (0, -1)))
        for _ in range(3):
            run, bend = rng.randrange(60, 260, 20), rng.choice((-1, 1)) * rng.randrange(20, 80, 20)
            x, y = x + dx * run, y + dy * run
            path.append((x, y))
            x, y = (x + abs(bend) * dx, y + bend) if dx else (x + bend, y + abs(bend) * dy)
            path.append((x, y))
        draw.line(path, fill=colour, width=5, joint="curve")
        for px, py in (path[0], path[-1]):
            draw.ellipse((px - 9, py - 9, px + 9, py + 9), fill=(214, 178, 92))
            draw.ellipse((px - 4, py - 4, px + 4, py + 4), fill=(10, 34, 24))


def small_chip(draw, x, y, wide, tall):
    for px in range(x + 10, x + wide - 8, 18):
        draw.rectangle((px, y - 9, px + 8, y + tall + 9), fill=(196, 200, 206))
    draw.rounded_rectangle((x, y, x + wide, y + tall), 5, fill=(24, 25, 29), outline=(58, 60, 68), width=2)
    draw.ellipse((x + 10, y + 10, x + 20, y + 20), fill=(66, 68, 76))


@lru_cache(maxsize=1)
def motherboard_scene():
    from lastfm.wrapped_card import font

    width, height = SCENE[0] * 2, SCENE[1] * 2
    scene, rng = fade((width, height), (14, 74, 50), (7, 44, 32)), random.Random(11)
    draw = ImageDraw.Draw(scene)
    traces(draw, rng, width, height)
    for index in range(4):
        x = 1250 + index * 74
        draw.rounded_rectangle((x, 70, x + 48, 850), 8, fill=(22, 24, 30) if index % 2 else (72, 34, 128), outline=(6, 10, 10), width=3)
        draw.rectangle((x + 19, 92, x + 29, 828), fill=(8, 9, 12))
        for y in range(100, 824, 14):
            draw.line((x + 15, y, x + 33, y), fill=(206, 170, 86), width=3)
        for y in (56, 838):
            draw.rounded_rectangle((x + 4, y, x + 44, y + 26), 5, fill=(214, 216, 222))
    for y, long in ((950, 1080), (1034, 700)):
        draw.rounded_rectangle((100, y, 100 + long, y + 38), 7, fill=(20, 22, 27), outline=(5, 8, 8), width=3)
        for x in range(120, 84 + long, 13):
            draw.line((x, y + 10, x, y + 28), fill=(206, 170, 86), width=3)
    for x, y in ((90, 110), (90, 210), (90, 310), (190, 110), (190, 210), (330, 90), (430, 90), (90, 760), (180, 760), (90, 850), (180, 850)):
        draw.ellipse((x + 6, y + 8, x + 80, y + 82), fill=(4, 26, 18))
        draw.ellipse((x, y, x + 74, y + 74), fill=(36, 38, 48))
        draw.ellipse((x + 7, y + 7, x + 67, y + 67), fill=(188, 192, 202))
        draw.chord((x + 7, y + 7, x + 67, y + 67), 110, 250, fill=(96, 48, 172))
        draw.line((x + 37, y + 18, x + 37, y + 56), fill=(134, 138, 150), width=3)
    for chip in ((110, 480, 150, 90), (110, 620, 130, 66), (660, 74, 190, 82), (930, 74, 130, 82), (900, 1034, 190, 52)):
        small_chip(draw, *chip)
    left, top, right, bottom = CHIP[0][0] * 2, CHIP[0][1] * 2, CHIP[2][0] * 2, CHIP[2][1] * 2
    draw.rounded_rectangle((left - 62, top - 62, right + 76, bottom + 76), 22, fill=(3, 22, 15))
    draw.rounded_rectangle((left - 70, top - 70, right + 70, bottom + 70), 20, fill=(38, 40, 48), outline=(92, 95, 108), width=4)
    for at in range(left - 44, right + 46, 17):
        for edge in (top - 56, top - 40, bottom + 32, bottom + 48):
            draw.rectangle((at, edge, at + 8, edge + 8), fill=(222, 184, 92))
    for at in range(top - 44, bottom + 46, 17):
        for edge in (left - 56, left - 40, right + 32, right + 48):
            draw.rectangle((edge, at, edge + 8, at + 8), fill=(222, 184, 92))
    draw.rounded_rectangle((left - 22, top - 22, right + 22, bottom + 22), 12, fill=(172, 176, 186), outline=(226, 229, 236), width=4)
    draw.text((width - 40, height - 40), "ACTUALIC  A-01", font=font(34, bold=True), fill=(190, 226, 206), anchor="rs")
    return scene.resize(SCENE, Image.Resampling.LANCZOS)


SCENES = {"billboard": (billboard_scene, BOARD, (760, 390)), "motherboard": (motherboard_scene, CHIP, (420, 420))}


def placed(frames, effect):
    draw_scene, corners, shape = SCENES[effect]
    scale = 1 if len(frames) == 1 else 0.6
    size = tuple(round(side * scale) for side in SCENE)
    scene = draw_scene().resize(size, Image.Resampling.LANCZOS) if scale != 1 else draw_scene()
    mask = Image.new("L", (size[0] * 4, size[1] * 4))
    ImageDraw.Draw(mask).polygon(scaled(corners, scale * 4), fill=255)
    mask = mask.resize(size, Image.Resampling.BOX)
    numbers = seen_from(scaled(corners, scale), shape)
    finished = []
    for frame in frames:
        picture = ImageOps.fit(frame, shape, Image.Resampling.LANCZOS)
        picture = picture.transform(size, Image.Transform.PERSPECTIVE, numbers, Image.Resampling.BICUBIC)
        finished.append(Image.composite(picture, scene, mask))
    return finished


def poster(frames, words):
    from lastfm.wrapped_card import font
    from utilities.message_effects import wrap_caption

    title, _, line = (part.strip() for part in words.partition("|"))
    width = 720 if len(frames) == 1 else 440
    tall = min(width, round(width * 0.8 * frames[0].height / frames[0].width))
    inner = (round(width * 0.8), max(width // 5, tall))
    rows, y = [], inner[1] + round(width * 0.17)
    for text, size, bold, colour in ((title.upper(), width // 12, True, "#ffffff"), (line, width // 26, False, "#d8d2e6")):
        face = font(size, bold=bold)
        for row in wrap_caption(text, face, 0, width * 0.88)[:3]:
            rows.append((row, y, face, colour))
            y += round(size * 1.3)
    base = Image.new("RGB", (width, y + width // 22), "#08070b")
    draw, edge = ImageDraw.Draw(base), round(width * 0.1)
    draw.rectangle((edge - 9, edge - 9, edge + inner[0] + 8, edge + inner[1] + 8), outline="#ffffff", width=3)
    for row, at, face, colour in rows:
        draw.text((width / 2, at), row, font=face, fill=colour, anchor="ma")
    finished = []
    for frame in frames:
        canvas = base.copy()
        canvas.paste(ImageOps.fit(frame, inner, Image.Resampling.LANCZOS), (edge, edge))
        finished.append(canvas)
    return finished


STILL = {
    "fisheye": fisheye, "swirl": swirl, "neon": neon, "speechbubble": speech_bubble,
    "grayscale": lambda image: ImageOps.grayscale(image).convert("RGB"),
}
MOVING = {"spin": spin, "rainbow": rainbow}
EFFECTS = (*STILL, *MOVING, *SCENES, "blur", "magik", "motivate")
MOST = {"magik": 24, "billboard": 60, "motherboard": 60}


def thinned(frames, durations, most):
    if len(frames) <= most:
        return frames, durations
    starts = [index * len(frames) // most for index in range(most)]
    return [frames[at] for at in starts], [sum(durations[at:end]) for at, end in zip(starts, [*starts[1:], len(frames)])]


def apply(effect, frames, durations, words=""):
    if effect == "billboard" and billboard.installed():
        return billboard.drive_past(frames)
    frames, durations = thinned(frames, durations, MOST.get(effect, 80))
    if effect in SCENES:
        return placed(frames, effect), durations
    if effect == "motivate":
        return poster(frames, words), durations
    if effect == "blur":
        amount = max(frames[0].size) / 600 * int(words or 5) ** 1.35
        return [frame.filter(ImageFilter.GaussianBlur(max(1, amount))) for frame in frames], durations
    if effect == "magik":
        return [magik(frames[0])] if len(frames) == 1 else [magik(frame, 130, 8) for frame in frames], durations
    if effect in MOVING:
        if len(frames) == 1:
            frames[0].thumbnail((360, 360), Image.Resampling.LANCZOS)
            frames, durations = frames * MOVES, [60] * MOVES
        return [MOVING[effect](frame, index / len(frames)) for index, frame in enumerate(frames)], durations
    return [STILL[effect](frame) for frame in frames], durations
