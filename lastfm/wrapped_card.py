"""Pillow artwork for Actualic Wrapped.

The images hold only numbers and fixed English labels; artist, album and track names
go in the embed, where Discord renders every script. That keeps the cards free of
missing-glyph boxes whatever fonts the host has."""

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from lastfm.music_profiles import chart_tile

ROOT = Path(__file__).resolve().parents[1]
MARK = ROOT / "web/brand/assets/actualic-mark-256.png"
# Brand tokens from web/brand/tokens.css (dark theme).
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


def rgb(colour):
    return ((colour >> 16) & 255, (colour >> 8) & 255, colour & 255)


def readable_accent(colour):
    """Lift dark accents so bars stay visible on the dark card (at least ~45% lightness)."""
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
    """A labelled bar chart inside box (left, top, right, bottom)."""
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
    """Shown in place of artwork when no album covers are available."""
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
    """Up to four album covers. Returns False when there was no artwork to show."""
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
    """The Wrapped overview card: total, stat tiles, a timeline and album artwork."""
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
    """Weekday and hour-of-day listening, in UTC."""
    accent = readable_accent(colour)
    image = Image.new("RGB", (1200, 560), BACKGROUND)
    draw = ImageDraw.Draw(image)
    header(image, draw, "Listening patterns", data["label"])
    bars(draw, (48, 136, 452, 512), data["weekdays"], list(WEEKDAYS), accent, title="By weekday")
    bars(draw, (476, 136, 1152, 512), data["hours"], [f"{hour:02d}" for hour in range(24)],
         accent, title="By hour (UTC)", every=3)
    draw.text((1152, 540), "actualic.net", font=font(18), fill=MUTED, anchor="rs")
    return save(image)
