from functools import lru_cache
from io import BytesIO
from pathlib import Path
import unicodedata

from PIL import Image, ImageDraw, ImageFont, ImageOps

from lastfm.profile_cards import chart_tile

ROOT = Path(__file__).resolve().parents[1]
MARK = ROOT / "web/brand/assets/actualic-mark-256.png"
BACKGROUND = (14, 13, 19)
SURFACE = (20, 18, 26)
RAISED = (27, 25, 35)
BORDER = (43, 39, 54)
TEXT = (243, 240, 248)
SECONDARY = (182, 175, 196)
MUTED = (143, 136, 159)
FONTS = {
    False: ("C:/Windows/Fonts/segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    True: ("C:/Windows/Fonts/segoeuib.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
}
MONO = ("C:/Windows/Fonts/consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_fonts = {}


def font(size, bold=False):
    key = (size, bold)
    if key not in _fonts:
        for path in FONTS[bold]:
            try:
                _fonts[key] = ImageFont.truetype(path, size)
                break
            except OSError:
                continue
        else:
            _fonts[key] = ImageFont.load_default(size)
    return _fonts[key]


@lru_cache(maxsize=8)
def mono(size):
    for path in MONO:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return font(size)


def rgb(colour):
    return ((colour >> 16) & 255, (colour >> 8) & 255, colour & 255)


def readable_accent(colour):
    red, green, blue = rgb(colour)
    light = (max(red, green, blue) + min(red, green, blue)) / 510
    if light >= 0.45:
        return red, green, blue
    mix = (0.45 - light) / (1 - light)
    return tuple(round(value + (255 - value) * mix) for value in (red, green, blue))


def mark(size):
    try:
        with Image.open(MARK) as image:
            return ImageOps.contain(image.convert("RGBA"), (size, size))
    except (OSError, ValueError):
        return None


def header(image, draw, title, subtitle):
    logo = mark(56)
    left = 48
    if logo is not None:
        image.paste(logo, (48, 36), logo)
        left = 120
    draw.text((left, 34), title, font=font(34, True), fill=TEXT)
    draw.text((left, 80), subtitle, font=font(22), fill=SECONDARY)


def bars(draw, box, values, labels, accent, *, title=None, every=1):
    left, top, right, bottom = box
    draw.rounded_rectangle(box, radius=18, fill=SURFACE, outline=BORDER)
    if title:
        draw.text((left + 24, top + 18), title, font=font(20, True), fill=TEXT)
        top += 46
    count = max(1, len(values))
    peak = max(values or [0]) or 1
    inner_left, inner_right = left + 24, right - 24
    base = bottom - 44
    height = base - top - 16
    slot = (inner_right - inner_left) / count
    width = max(3, slot * 0.68)
    for index, value in enumerate(values):
        x = inner_left + index * slot + (slot - width) / 2
        level = height * value / peak
        if value:
            draw.rounded_rectangle(
                (x, base - max(level, 4), x + width, base), radius=min(6, width / 2), fill=accent
            )
        else:
            draw.line((x, base, x + width, base), fill=BORDER, width=2)
        if labels and index % every == 0:
            draw.text((x + width / 2, base + 12), labels[index], font=font(16), fill=MUTED, anchor="ma")


def stat(draw, box, value, label, accent):
    left, top, right, bottom = box
    draw.rounded_rectangle(box, radius=16, fill=RAISED, outline=BORDER)
    draw.rectangle((left + 1, top + 18, left + 5, bottom - 18), fill=accent)
    draw.text((left + 22, top + 14), value, font=font(32, True), fill=TEXT)
    draw.text((left + 22, bottom - 34), label, font=font(17), fill=SECONDARY)


def compact(value):
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 100_000:
        return f"{value / 1000:.0f}K"
    return f"{value:,}"


def highlights(draw, box, data, accent):
    left, top, right, bottom = box
    draw.rounded_rectangle(box, radius=22, fill=SURFACE, outline=BORDER)
    rows = [(f"{data['daily_average']:,.1f}", "plays a day on average")]
    if data.get("busiest"):
        from datetime import datetime, timedelta, timezone

        day = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(days=data["busiest"][0])
        rows.append((f"{data['busiest'][1]:,}", f"plays on {day.day} {day:%b %Y}, the busiest day"))
    artists = data["top"]["artists"]
    if artists and data["total"]:
        rows.append((f"{artists[0][-1] / data['total']:.0%}", "of plays went to the top artist"))
    step = (bottom - top - 48) / max(1, len(rows))
    for index, (value, label) in enumerate(rows):
        y = top + 32 + index * step
        draw.text((left + 32, y), value, font=font(44, True), fill=accent)
        draw.text((left + 32, y + 58), label, font=font(19), fill=SECONDARY)


def covers_mosaic(image, draw, box, covers, accent, data=None):
    left, top, right, bottom = box
    tiles = [tile for tile in (chart_tile(data) for data in covers[:4]) if tile is not None]
    if not tiles:
        return False
    gap = 10
    size = (right - left - gap) // 2 if len(tiles) > 1 else right - left
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=16, fill=255)
    for index, tile in enumerate(tiles):
        x = left + (index % 2) * (size + gap)
        y = top + (index // 2) * (size + gap)
        image.paste(tile.resize((size, size)), (x, y), mask)
    return True


def save(image):
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    output.seek(0)
    return output


def overview(data, colour, covers=()):
    accent = readable_accent(colour)
    image = Image.new("RGB", (1200, 675), BACKGROUND)
    draw = ImageDraw.Draw(image)
    header(image, draw, "Actualic Wrapped", data["label"])
    draw.text((48, 130), f"{data['total']:,}", font=font(92, True), fill=TEXT)
    draw.text((52, 238), "scrobbles" if data["total"] != 1 else "scrobble", font=font(26), fill=SECONDARY)
    tiles = [
        (compact(data["unique"]["artists"]), "Artists"),
        (compact(data["unique"]["albums"]), "Albums"),
        (compact(data["unique"]["tracks"]), "Tracks"),
    ]
    discoveries = data.get("discoveries")
    tiles.append(
        (compact(discoveries["artists"]), "New artists") if discoveries
        else (f"{data['daily_average']:,.1f}", "Per day")
    )
    for index, (value, label) in enumerate(tiles):
        x = 48 + index * 170
        stat(draw, (x, 290, x + 158, 386), value, label, accent)
    timeline = data["timeline"]
    every = max(1, (len(timeline) + 11) // 12)
    bars(draw, (48, 410, 718, 627), [v for _, v in timeline], [k for k, _ in timeline], accent,
         title="Listening over time", every=every)
    if covers_mosaic(image, draw, (760, 130, 1152, 522), list(covers), accent):
        draw.text((760, 540), "Top albums", font=font(20, True), fill=TEXT)
    else:
        highlights(draw, (760, 130, 1152, 522), data, accent)
    draw.text((1152, 627), "actualic.net", font=font(18), fill=MUTED, anchor="rs")
    return save(image)


def patterns(data, colour):
    accent = readable_accent(colour)
    image = Image.new("RGB", (1200, 560), BACKGROUND)
    draw = ImageDraw.Draw(image)
    header(image, draw, "Listening patterns", data["label"])
    bars(draw, (48, 136, 452, 512), data["weekdays"], list(WEEKDAYS), accent, title="By weekday")
    bars(draw, (476, 136, 1152, 512), data["hours"], [f"{hour:02d}" for hour in range(24)],
         accent, title="By hour (UTC)", every=3)
    draw.text((1152, 540), "actualic.net", font=font(18), fill=MUTED, anchor="rs")
    return save(image)


def cover_strip(covers):
    tiles = [tile for tile in map(chart_tile, covers[:5]) if tile is not None]
    if not tiles:
        return None
    size, gap = tiles[0].width, 12
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=18, fill=255)
    image = Image.new("RGBA", (5 * size + 4 * gap, size))
    for index, tile in enumerate(tiles):
        image.paste(tile, (index * (size + gap), 0), mask)
    return save(image)


def printable(text, face):
    missing, kept = bytes(face.getmask("\U0010ffff")), []
    for letter in unicodedata.normalize("NFC", text):
        if letter.isspace():
            kept.append(" ")
        elif unicodedata.bidirectional(letter) in ("R", "AL") or bytes(face.getmask(letter)) == missing:
            if unicodedata.category(letter)[0] in "LMN":
                return None
        elif unicodedata.category(letter)[0] != "C":
            kept.append(letter)
    return " ".join("".join(kept).split()) or None


PAPER, INK, FADED = (244, 241, 232), (38, 35, 33), (112, 106, 98)


def receipt(items, period, username, total, when):
    width, edge, small, normal, big = 640, 46, mono(20), mono(24), mono(46)
    rows, unprinted = [], []
    for number, (song, artist, plays) in enumerate(items, 1):
        names = [printable(name, face) or printable(name.split(" (")[0], face)
                 for name, face in ((song, normal), (artist, small))]
        if None in names:
            unprinted.append(number)
            names = f"SONG {number:02}", "name below the receipt"
        rows.append((f"{number:02}", names[0].upper(), names[1], f"{plays:,}"))
    height = 650 + 64 * len(rows)
    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    teeth = [(x, 14 if index % 2 else 0) for index, x in enumerate(range(0, width + 1, 16))]
    draw.polygon(teeth + [(x, height - 1 - y) for x, y in reversed(teeth)], fill=PAPER)

    def fit(text, face, room):
        while text and face.getlength(text) > room:
            text = text[:-2].rstrip() + "…" if len(text) > 2 else ""
        return text

    def pair(y, left, right, face=normal, fill=INK):
        draw.text((edge, y), left, font=face, fill=fill)
        draw.text((width - edge, y), right, font=face, fill=fill, anchor="ra")

    def rule(y):
        for x in range(edge, width - edge, 14):
            draw.line((x, y, min(x + 7, width - edge), y), fill=FADED, width=2)

    middle = width // 2
    draw.text((middle, 48), "ACTUALIC", font=big, fill=INK, anchor="ma")
    draw.text((middle, 112), period.upper(), font=normal, fill=INK, anchor="ma")
    pair(170, "FOR", fit(username, small, 380), small, FADED)
    pair(200, "DATE", f"{when.day} {when:%b %Y}".upper(), small, FADED)
    rule(244)
    pair(258, "    ITEM", "PLAYS", small, FADED)
    rule(296)
    y = 314
    for number, song, artist, plays in rows:
        room = width - 2 * edge - 56 - normal.getlength(plays) - 20
        draw.text((edge, y), number, font=normal, fill=FADED)
        draw.text((edge + 56, y), fit(song, normal, room), font=normal, fill=INK)
        draw.text((edge + 56, y + 29), fit(artist, small, room), font=small, fill=FADED)
        draw.text((width - edge, y), plays, font=normal, fill=INK, anchor="ra")
        y += 64
    rule(y + 6)
    pair(y + 24, "THESE SONGS", f"{sum(item[2] for item in items):,}")
    if total:
        pair(y + 58, "ALL SCROBBLES", f"{total:,}")
    rule(y + 104)
    draw.text((middle, y + 128), "THANK YOU FOR LISTENING", font=normal, fill=INK, anchor="ma")
    x, seed = edge + 60, sum(map(ord, username)) * 7919 + sum(item[2] for item in items)
    while x < width - edge - 60:
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        bar = 2 + (seed >> 16) % 4
        draw.rectangle((x, y + 180, x + bar - 1, y + 250), fill=INK)
        x += bar + 2 + (seed >> 20) % 4
    draw.text((middle, y + 264), "actualic.net", font=small, fill=FADED, anchor="ma")
    return save(image), unprinted
