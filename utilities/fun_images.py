from io import BytesIO
import re

from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from lastfm.wrapped_card import font

MAX_PIXELS = 6_000_000
PATS = ((0.00, 3, 0), (0.10, 13, 3), (0.18, 22, 8), (0.14, 18, 6), (0.04, 7, 1))
SKIN, SKIN_SHADE, SLEEVE, HAND_EDGE = "#ffe3cf", "#f3bfa6", "#8b7cf6", "#1d1a24"
FINGERS = (((88, 12), (68, 1), (47, 10), 8, 6.5), ((84, 19), (54, 9), (33, 27), 8.5, 7),
           ((84, 26), (54, 18), (32, 38), 8.5, 7), ((88, 33), (64, 28), (45, 47), 8, 6.5))
THUMB = ((104, 34), (98, 47), (83, 51), 8, 6.5)
ARM = ((102, 22), (122, 12), (150, -34), 17, 15)
SLEEVE_SHAPE = ((114, -16), (150, 6), (190, -60), (154, -82))
NO_GLYPH = re.compile(r"<a?:(\w+):\d+>|[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")


def open_avatar(raw, size):
    with Image.open(BytesIO(raw)) as incoming:
        if not 0 < incoming.width * incoming.height <= MAX_PIXELS:
            raise ValueError("Image exceeds the pixel limit")
        return ImageOps.fit(incoming.convert("RGBA"), (size, size), Image.Resampling.LANCZOS)


def circle(image):
    mask = Image.new("L", (image.width * 4, image.height * 4))
    ImageDraw.Draw(mask).ellipse((0, 0, mask.width - 1, mask.height - 1), fill=255)
    mask = mask.resize(image.size, Image.Resampling.LANCZOS)
    cut = Image.new("RGBA", image.size)
    cut.paste(image, mask=Image.composite(image.getchannel("A"), Image.new("L", image.size), mask))
    return cut


def finish(image, format="PNG", **options):
    output = BytesIO()
    image.save(output, format=format, **options)
    output.seek(0)
    return output


def hand(drop, bend, size, scale=4):
    image = Image.new("RGBA", (size * scale, size * scale))
    draw = ImageDraw.Draw(image)

    def stroke(shape, colour, grow=0, lift=0, down=0):
        (x0, y0), (x1, y1), (x2, y2), start, end = shape
        for step in range(41):
            t = step / 40
            x = (1 - t) ** 2 * x0 + 2 * t * (1 - t) * x1 + t * t * x2
            y = (1 - t) ** 2 * y0 + 2 * t * (1 - t) * y1 + t * t * (y2 - lift) + drop + down
            radius = start + (end - start) * t + grow
            draw.ellipse([value * scale for value in (x - radius, y - radius, x + radius, y + radius)], fill=colour)

    def outlined(shape, colour, lift=0):
        stroke(shape, HAND_EDGE, 2.5, lift)
        stroke(shape, colour, 0, lift)

    palm = ((88, 24), (96, 23), (106, 23), 16, 17)
    outlined(palm, SKIN)
    outlined(ARM, SKIN)
    for finger in FINGERS:
        outlined(finger, SKIN_SHADE, bend)
        stroke(finger, SKIN, -1.5, bend, -1.5)
    outlined(THUMB, SKIN_SHADE)
    stroke(THUMB, SKIN, -1.5, 0, -1.5)
    stroke(palm, SKIN, -1)
    stroke(ARM, SKIN)
    corners = [(x * scale, (y + drop) * scale) for x, y in SLEEVE_SHAPE]
    draw.polygon(corners, fill=SLEEVE)
    draw.line([*corners, *corners[:2]], fill=HAND_EDGE, width=round(2.5 * scale), joint="curve")
    return image.resize((size, size), Image.Resampling.LANCZOS)


def petpet(raw):
    size, canvas = 112, 150
    face, frames = circle(open_avatar(raw, size)), []
    for squash, drop, bend in PATS:
        width, height = round(size * (1 + squash * 0.7)), round(size * (1 - squash))
        frame = Image.new("RGBA", (canvas, canvas))
        frame.alpha_composite(face.resize((width, height), Image.Resampling.LANCZOS),
                              (max(0, (canvas - width) // 2 + 6), canvas - height - 2))
        frame.alpha_composite(hand(drop, bend, canvas))
        frame.putalpha(frame.getchannel("A").point(lambda alpha: 255 if alpha >= 128 else 0))
        frames.append(frame)
    return finish(frames[0], "GIF", save_all=True, append_images=frames[1:], duration=60, loop=0, disposal=2)


def wrapped(text, face, width, limit):
    lines, line = [], ""
    for word in text.split():
        while face.getlength(word) > width:
            cut = next(n for n in range(len(word), 0, -1) if n == 1 or face.getlength(word[:n]) <= width)
            if line:
                lines.append(line)
                line = ""
            lines.append(word[:cut])
            word = word[cut:]
        joined = f"{line} {word}" if line else word
        if face.getlength(joined) <= width:
            line = joined
        else:
            lines.append(line)
            line = word
    lines += [line] if line else []
    return lines if len(lines) <= limit else None


def drawable(text):
    return " ".join(NO_GLYPH.sub(lambda found: f":{found[1]}:" if found[1] else "", text).split())


def quote_picture(raw, text, name, handle):
    width, height = 1200, 630
    picture = Image.new("RGB", (width, height), "#000000")
    face = ImageEnhance.Contrast(open_avatar(raw, height).convert("L")).enhance(1.15)
    fade = Image.new("L", (height, 1))
    fade.putdata([round(255 * min(1, max(0, (height - x) / (height * 0.75))) ** 1.4) for x in range(height)])
    picture.paste(face.convert("RGB"), (0, 0), fade.resize((height, height)))
    draw = ImageDraw.Draw(picture)
    left, room = 590, width - 590 - 50
    for size in (58, 50, 42, 36, 30, 26):
        lines = wrapped(drawable(text), font(size), room, (height - 190) // round(size * 1.3))
        if lines is not None:
            break
    else:
        raise ValueError("The quote is too long")
    step = round(size * 1.3)
    top = (height - step * len(lines) - 96) // 2
    middle = left + room // 2
    for index, line in enumerate(lines):
        draw.text((middle, top + index * step), line, font=font(size), fill="#ffffff", anchor="ma")
    below = top + step * len(lines) + 26
    draw.text((middle, below), f"– {drawable(name) or handle}"[:40], font=font(30, True), fill="#ffffff", anchor="ma")
    draw.text((middle, below + 42), f"@{handle}"[:40], font=font(20), fill="#8a8a8a", anchor="ma")
    return finish(picture)


def ship_card(first, second, score):
    width, height, size = 760, 300, 200
    picture = Image.new("RGB", (width, height), "#14121a")
    for raw, x in ((first, 50), (second, width - size - 50)):
        face = circle(open_avatar(raw, size))
        picture.paste(face, (x, 30), face)
    heart = Image.new("RGBA", (480, 440))
    draw = ImageDraw.Draw(heart)
    colour = "#ff5c8a" if score >= 50 else "#8f889f"
    draw.ellipse((20, 20, 250, 250), fill=colour)
    draw.ellipse((230, 20, 460, 250), fill=colour)
    draw.polygon(((46, 206), (240, 110), (434, 206), (240, 425)), fill=colour)
    heart = heart.resize((150, 138), Image.Resampling.LANCZOS)
    picture.paste(heart, ((width - 150) // 2, 62), heart)
    draw = ImageDraw.Draw(picture)
    draw.text((width // 2, 124), f"{score}%", font=font(38, True), fill="#ffffff", anchor="mm")
    draw.rounded_rectangle((50, 256, width - 50, 274), 9, fill="#2b2736")
    if score:
        draw.rounded_rectangle((50, 256, 50 + max(18, round((width - 100) * score / 100)), 274), 9, fill=colour)
    return finish(picture)


def swatches(colours):
    picture = Image.new("RGB", (200 * len(colours), 200), "#14121a")
    draw = ImageDraw.Draw(picture)
    for index, colour in enumerate(colours):
        x = index * 200
        draw.rounded_rectangle((x + 10, 10, x + 190, 190), 22, fill=f"#{colour:06x}")
        bright = (colour >> 16) * 0.299 + (colour >> 8 & 255) * 0.587 + (colour & 255) * 0.114 > 140
        draw.text((x + 100, 100), str(index + 1), font=font(60, True), fill="#000000" if bright else "#ffffff", anchor="mm")
    return finish(picture)