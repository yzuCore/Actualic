from rich.text import Text
from textual.theme import Theme

from management.control_centre.widgets import (
    AMBER_HEX,
    BG,
    DIM,
    FAINT,
    LINE,
    LINE_HI,
    PANEL,
    PURPLE,
    RED,
    RULE,
    TEXT,
)
from management.control_centre.palette import RAISED
from management.control_centre.widgets import mood_colour
from management.control_centre.status import Mood

GREEN = mood_colour(Mood.ONLINE)
SPARK = "▁▂▃▄▅▆▇█"
SHADES = "░▒▓█"

def tint(colour, amount, base=PANEL):
    from textual.color import Color

    return Color.parse(base).blend(Color.parse(colour), amount).hex


def spark(values, width=None, colour=None):
    values = list(values)[-width:] if width else list(values)
    peak = max(values, default=0)
    text = Text()
    for value in values:
        glyph = SPARK[min(7, int(value * 8 / peak))] if peak > 0 and value > 0 else "▁"
        text.append(glyph, style=(colour or FAINT) if value > 0 else RULE)
    return text


def columns(values, height, colour, gap=0, width=1):
    values = list(values)
    peak = max(values, default=0)
    eighths = [round(value * height * 8 / peak) if peak > 0 else 0 for value in values]
    text = Text()
    for row in range(height, 0, -1):
        for i, filled in enumerate(eighths):
            part = filled - (row - 1) * 8
            if part >= 8:
                text.append("█" * width, style=colour)
            elif part > 0:
                text.append(" ▁▂▃▄▅▆▇"[part] * width, style=colour)
            else:
                text.append(("▁" if row == 1 and values[i] == 0 else " ") * width, style=RULE)
            if gap and i + 1 < len(eighths):
                text.append(" " * gap)
        if row > 1:
            text.append("\n")
    return text


def short_number(value):
    for size, unit in ((1_000_000, "M"), (1_000, "k")):
        if value >= size:
            figure = value / size
            return f"{figure:.1f}".rstrip("0").rstrip(".") + unit if figure < 100 else f"{figure:.0f}{unit}"
    return str(value)


def theme(key, accent):
    return Theme(
        name=f"studio-{key}", primary=accent, secondary=accent, accent=accent, foreground=TEXT,
        background=BG, surface=PANEL, panel=RAISED, boost=RAISED, warning=AMBER_HEX, error=RED,
        success=GREEN, dark=True,
        variables={
            "border": accent, "border-blurred": LINE, "block-cursor-background": tint(accent, 0.30),
            "block-cursor-foreground": TEXT, "block-cursor-text-style": "bold",
            "block-cursor-blurred-background": tint(accent, 0.14), "block-cursor-blurred-foreground": TEXT,
            "block-cursor-blurred-text-style": "none",
            "block-hover-background": RAISED, "scrollbar": LINE, "scrollbar-hover": LINE_HI,
            "scrollbar-active": accent, "scrollbar-background": BG, "scrollbar-corner-color": BG,
            "footer-background": BG, "input-cursor-background": accent, "input-cursor-foreground": BG,
        },
    )


def shades(accent, steps=4):
    from textual.color import Color

    base, top = Color.parse(PANEL), Color.parse(accent)
    return [base.blend(top, (i + 1) / steps).hex for i in range(steps)]


def plural(count, word, many=None):
    return f"{count:,} {word if count == 1 else many or word + 's'}"


def bar(value, peak, width, colour, rest=RULE):
    width = max(1, width)
    fill = 0 if peak <= 0 else round(width * min(value, peak) / peak)
    if value and not fill:
        fill = 1
    text = Text("━" * fill, style=colour)
    text.append("─" * (width - fill), style=rest)
    return text


def chip(label, colour):
    return Text(f"● {label}", style=f"bold {colour}")


def badge(label, colour):
    return Text(f" {label} ", style=f"bold {BG} on {colour}")


def pairs(rows, width=None, value_style=TEXT):
    width = width or max((len(label) for label, _ in rows), default=0) + 2
    text = Text()
    for i, (label, value) in enumerate(rows):
        text.append(f"{label:<{width}}", style=DIM)
        text.append_text(value if isinstance(value, Text) else Text(str(value), style=value_style))
        if i + 1 < len(rows):
            text.append("\n")
    return text
