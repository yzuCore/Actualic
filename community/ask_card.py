import re
import unicodedata
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from lastfm.wrapped_card import BACKGROUND, BORDER, MUTED, SURFACE, TEXT, font, mark
from utilities.fun_images import NO_GLYPH, finish

WIDTH, EDGE, TALLEST = 1000, 44, 1900
MONO = ("C:/Windows/Fonts/consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")
PURPLE = (157, 63, 253)
CODE = (22, 19, 31)
FENCE = re.compile(r"```([\w+#.-]*)[ \t]*\n(.*?)(?:```|\Z)", re.S)
SPECKS = ".:+*'~"
WORDS = ("and as async await break case catch class const continue def do elif else except export extends false finally fn for from "
         "func function if import in is lambda let local new nil none not null or pass print public raise return static struct "
         "switch then this throw true try using var void while with yield").split()
TOKENS = re.compile(r"""(?P<note>(?:\#|//|--\s)[^\n]*)|(?P<text>"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`[^`\n]*`)"""
                    r"|(?P<number>\b\d[\w.]*)|(?P<word>[A-Za-z_]\w*)")
INKS = {"note": MUTED, "text": (126, 214, 165), "number": (255, 178, 107), "word": (197, 148, 255)}


@lru_cache(maxsize=4)
def mono(size):
    for path in MONO:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return font(size)


def pieces(reply):
    found, at = [], 0
    for block in FENCE.finditer(reply):
        found += [("words", "", reply[at:block.start()]), ("code", block[1], block[2].expandtabs(4).rstrip())]
        at = block.end()
    found.append(("words", "", reply[at:]))
    return [part for part in found if part[2].strip()]


def readable(text):
    return all(char.isascii() or not char.isalpha() or unicodedata.name(char, "").startswith(("LATIN", "GREEK", "CYRILLIC"))
               for char in unicodedata.normalize("NFC", text))


def plain(text):
    text = re.sub(r"(\*\*|__|~~|`)(.+?)\1", r"\2", NO_GLYPH.sub("", text))
    return re.sub(r"(?m)^\s*(?:#{1,3}|>)\s+", "", re.sub(r"(?m)^\s*[*-]\s+", "• ", text))


def lines_of(text, face, width, *, spaces=False):
    lines = []
    for row in text.split("\n"):
        line = ""
        for word in re.findall(r"\s+|\S+", row) if spaces else row.split():
            joined = line + word if spaces or not line else f"{line} {word}"
            if face.getlength(joined) <= width:
                line = joined
                continue
            if line.strip():
                lines.append(line)
            while face.getlength(word) > width:
                cut = next(n for n in range(len(word), 0, -1) if n == 1 or face.getlength(word[:n]) <= width)
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        lines.append(line)
    return lines


def backdrop(height):
    small = Image.new("RGB", (WIDTH // 10, max(1, height // 10)), BACKGROUND)
    ImageDraw.Draw(small).ellipse((-30, -26, 46, 22), fill=(52, 24, 84))
    image = small.filter(ImageFilter.GaussianBlur(13)).resize((WIDTH, height), Image.Resampling.BICUBIC)
    draw, seed = ImageDraw.Draw(image), 7
    for _ in range(height // 14):
        seed = (seed * 1103515245 + 12345) % 2**31
        draw.text((seed // 7 % WIDTH, seed // 11 % height), SPECKS[seed // 13 % len(SPECKS)], font=mono(17),
                  fill=(58, 45, 82) if seed // 17 % 3 else (92, 60, 140))
    return image


def coloured(draw, x, y, line, face):
    at = 0
    for token in [*TOKENS.finditer(line), None]:
        plain_until = token.start() if token else len(line)
        draw.text((x + face.getlength(line[:at]), y), line[at:plain_until], font=face, fill=TEXT)
        if token:
            known = token.lastgroup != "word" or token[0].casefold() in WORDS
            draw.text((x + face.getlength(line[:token.start()]), y), token[0], font=face,
                      fill=INKS[token.lastgroup] if known else TEXT)
            at = token.end()


def draw_chat(question, reply):
    parts = pieces(reply)
    if not readable(question + reply) or not any(plain(text).strip() for _, _, text in parts):
        return None
    big, code, small = font(28), mono(23), font(20)
    asked = lines_of(plain(question).strip() or "...", big, 560)
    if len(asked) > 5:
        asked = [*asked[:5]]
        asked[-1] = asked[-1][:-1].rstrip() + "…"
    left, room = EDGE + 62, WIDTH - 2 * EDGE - 62
    blocks = [(kind, language, lines_of(text, code, room - 48, spaces=True) if kind == "code" else
               lines_of(re.sub(r"\n{3,}", "\n\n", plain(text).strip()), big, room)) for kind, language, text in parts]
    asked_height = 38 * len(asked) + 36
    height = EDGE + asked_height + 34 + 40 + sum(
        (32 * len(lines) + 86 if kind == "code" else 40 * len(lines) + 16) for kind, _, lines in blocks) + EDGE - 16
    if height > TALLEST:
        return None
    image = backdrop(height)
    draw = ImageDraw.Draw(image)
    wide = max(big.getlength(line) for line in asked) + 52
    draw.rounded_rectangle((WIDTH - EDGE - wide, EDGE, WIDTH - EDGE, EDGE + asked_height), 26, fill=(94, 38, 158))
    for index, line in enumerate(asked):
        draw.text((WIDTH - EDGE - wide + 26, EDGE + 15 + 38 * index), line, font=big, fill="#ffffff")
    y = EDGE + asked_height + 34
    if (logo := mark(44)) is not None:
        image.paste(logo, (EDGE, y - 4), logo)
    draw.text((left, y + 2), "Actualic", font=font(22, True), fill=(197, 148, 255))
    y += 40
    for kind, language, lines in blocks:
        if kind == "words":
            for index, line in enumerate(lines):
                draw.text((left, y + 40 * index), line, font=big, fill=TEXT)
            y += 40 * len(lines) + 16
            continue
        bottom = y + 32 * len(lines) + 66
        draw.rounded_rectangle((left, y, WIDTH - EDGE, bottom), 16, fill=CODE, outline=BORDER, width=2)
        draw.rounded_rectangle((left, y, WIDTH - EDGE, y + 40), 16, fill=SURFACE, outline=BORDER, width=2, corners=(True, True, False, False))
        draw.rectangle((left + 18, y + 14, left + 30, y + 26), fill=PURPLE)
        draw.text((left + 42, y + 8), (language or "code")[:20].lower(), font=small, fill=MUTED)
        for index, line in enumerate(lines):
            coloured(draw, left + 24, y + 52 + 32 * index, line, code)
        y = bottom + 20
    return finish(image, optimize=True)
