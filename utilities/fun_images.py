"""Pictures for the fun commands: petpet, quote pictures, ship cards and colour swatches. No Discord code."""

from io import BytesIO
import re

from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from lastfm.wrapped_card import font

MAX_PIXELS = 6_000_000
# How far the avatar squashes and where the hand sits in each petpet frame.
PATS = ((0.00, 0), (0.10, 9), (0.18, 17), (0.14, 12), (0.04, 3))
HAND_ABOVE = 20  # Spare arm above the picture, so it never detaches from the top edge.
# The built-in fonts have no emoji, so these would come out as empty boxes.
NO_GLYPH = re.compile(r"<a?:(\w+):\d+>|[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")


def open_avatar(raw, size):
    with Image.open(BytesIO(raw)) as incoming:
        if not 0 < incoming.width * incoming.height <= MAX_PIXELS:
            raise ValueError("Image exceeds the pixel limit")
        return ImageOps.fit(incoming.convert("RGBA"), (size, size), Image.Resampling.LANCZOS)


def circle(image):
    """The image cut to a circle, with smooth edges."""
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


def hand(scale=4):
    """A cartoon hand reaching in from the top right, drawn large and shrunk so its outline is smooth."""
    width, height = 140, 84 + HAND_ABOVE
    image = Image.new("RGBA", (width * scale, height * scale))
    draw = ImageDraw.Draw(image)

    def blob(box, radius, outline=True):
        x0, y0, x1, y1 = (value * scale for value in (box[0], box[1] + HAND_ABOVE, box[2], box[3] + HAND_ABOVE))
        edge = 3 * scale
        if outline:
            draw.rounded_rectangle((x0 - edge, y0 - edge, x1 + edge, y1 + edge), radius * scale + edge, fill="#1d1a24")
        draw.rounded_rectangle((x0, y0, x1, y1), radius * scale, fill="#fdf1e3")

    blob((92, -30, 126, 36), 14)  # arm
    blob((80, 34, 96, 74), 8)  # thumb
    for finger in ((22, 16, 84, 29), (10, 28, 84, 41), (14, 40, 84, 53), (28, 52, 82, 64)):
        blob(finger, 6.5)
    blob((66, 13, 124, 60), 18)  # palm
    blob((95, -30, 123, 36), 10, outline=False)
    for y in (16, 28, 40):  # Join the fingers to the palm by hiding its outline where they meet.
        blob((56, y + 1, 92, y + 11), 4, outline=False)
    return image.resize((width, height), Image.Resampling.LANCZOS)


def petpet(raw):
    """A looping GIF of a hand patting an avatar."""
    size, canvas = 112, 150
    face, palm, frames = circle(open_avatar(raw, size)), hand(), []
    for squash, drop in PATS:
        width, height = round(size * (1 + squash * 0.7)), round(size * (1 - squash))
        frame = Image.new("RGBA", (canvas, canvas))
        frame.alpha_composite(face.resize((width, height), Image.Resampling.LANCZOS),
                              (max(0, (canvas - width) // 2 + 6), canvas - height - 2))
        frame.alpha_composite(palm, (2, 0), (0, HAND_ABOVE - drop))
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
    """Text the fonts can draw: custom emojis become :name:, and other emojis are left out."""
    return " ".join(NO_GLYPH.sub(lambda found: f":{found[1]}:" if found[1] else "", text).split())


def quote_picture(raw, text, name, handle):
    """A black and white picture: the avatar fading into the dark, with the quote beside it."""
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
    """Two avatars with their score between them."""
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
    """Numbered colour blocks for the colour guessing game."""
    picture = Image.new("RGB", (200 * len(colours), 200), "#14121a")
    draw = ImageDraw.Draw(picture)
    for index, colour in enumerate(colours):
        x = index * 200
        draw.rounded_rectangle((x + 10, 10, x + 190, 190), 22, fill=f"#{colour:06x}")
        bright = (colour >> 16) * 0.299 + (colour >> 8 & 255) * 0.587 + (colour & 255) * 0.114 > 140
        draw.text((x + 100, 100), str(index + 1), font=font(60, True), fill="#000000" if bright else "#ffffff", anchor="mm")
    return finish(picture)