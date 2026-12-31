from dataclasses import dataclass
from functools import lru_cache

from textual.theme import Theme

HOUSE = {
    "studio": ("House", "#0c0b12", "#dcd7e8", "#a68cf0", "#5cc8d6"),
    "laboratory": ("Reagent", "#0b0d08", "#e4e6d2", "#c4e04a", "#f0a03c"),
    "atlas": ("Night chart", "#06121a", "#d8e6e4", "#e8c37a", "#3fb8c4"),
    "blueprint": ("Drafting film", "#0a1a38", "#dbe8ff", "#8fc1ff", "#ffffff"),
    "archive": ("Liner notes", "#160d10", "#f1e2d6", "#f07fa8", "#f2b661"),
    "frequencies": ("Oscilloscope", "#050d0a", "#cfe9dc", "#58f0a7", "#ffb347"),
    "composer": ("Patch bay", "#0e0d17", "#e2e0f4", "#6aa9f0", "#f07a5a"),
    "timeline": ("Dusk", "#140f12", "#f3e3da", "#ee8a63", "#8f7be8"),
    "museum": ("Gallery", "#12100c", "#ece4d4", "#d9b26a", "#c9605f"),
}
SHARED = {
    "phosphor": ("Phosphor", "#020a04", "#a9f5b8", "#3dff7a", "#b6ff5c"),
    "amber": ("Amber CRT", "#0d0700", "#ffcf8a", "#ffae2e", "#ff7a1f"),
    "ice": ("Ice", "#08111a", "#dff1fb", "#7fd4ff", "#b7a6ff"),
    "ember": ("Ember", "#150806", "#f7ddd2", "#ff6b4a", "#ffc04a"),
    "neon": ("Neon", "#0d0618", "#f1e4ff", "#ff5fd2", "#4de8ff"),
    "forest": ("Forest", "#08110c", "#dbe8d6", "#7fcf7a", "#d9b85c"),
    "actualic": ("Actualic purple", "#150b2a", "#eee8fc", "#c3a8ff", "#ff9be0"),
    "black": ("Deep black", "#000000", "#e6e6ea", "#b3a3ea", "#7fd4ff"),
    "mono": ("Mono", "#0c0c0c", "#dddddd", "#ffffff", "#9a9a9a"),
    "paper": ("Paper", "#f4f0e6", "#241f1a", "#7a3fb0", "#a8480f"),
    "contrast": ("High contrast", "#000000", "#ffffff", "#ffff00", "#00ffff"),
}
ACCENTS = {
    "theme": None,
    "violet": "#a68cf0",
    "teal": "#4fd0c4",
    "blue": "#6aa9f0",
    "green": "#6fd39a",
    "lime": "#c4e04a",
    "gold": "#e8c37a",
    "orange": "#f29a52",
    "red": "#f4778a",
    "pink": "#f07fc0",
}


def rgb(colour):
    return tuple(int(colour[i : i + 2], 16) for i in (1, 3, 5))


def mix(first, second, amount):
    return "#" + "".join(f"{round(a + (b - a) * amount):02x}" for a, b in zip(rgb(first), rgb(second)))


def light(colour):
    parts = [part / 255 for part in rgb(colour)]
    parts = [part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(first, second):
    high, low = sorted((light(first), light(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def readable(colour, surface, least=4.5):
    end = "#ffffff" if light(surface) < 0.18 else "#000000"
    for step in range(21):
        moved = mix(colour, end, step / 20)
        if contrast(moved, surface) >= least:
            return moved
    return end


@dataclass(frozen=True)
class Ink:
    key: str
    name: str
    dark: bool
    bg: str
    panel: str
    raised: str
    line: str
    edge: str
    text: str
    dim: str
    faint: str
    accent: str
    second: str
    ok: str
    warn: str
    bad: str

    def tint(self, colour, amount=0.25):
        return mix(self.bg, colour, amount)

    def on(self, colour):
        return max(("#000000", "#ffffff"), key=lambda ink: contrast(ink, colour))


def names(app):
    return [("house", HOUSE[app][0]), *((key, seed[0]) for key, seed in SHARED.items()), ("custom", "Custom")]


@lru_cache(maxsize=256)
def ink(app, theme="house", accent="theme", custom=()):
    if theme == "custom" and custom:
        name, bg, text, main, second = "Custom", *custom
    else:
        name, bg, text, main, second = SHARED.get(theme) or HOUSE[app]
    main = ACCENTS.get(accent) or main
    dark = light(bg) < 0.18
    panel, raised = mix(bg, text, 0.045), mix(bg, text, 0.10)
    surface = raised

    def safe(colour, least=4.5):
        return readable(colour, surface, least)

    return Ink(
        key=theme if theme in SHARED or theme == "custom" else "house",
        name=name,
        dark=dark,
        bg=bg,
        panel=panel,
        raised=raised,
        line=mix(bg, text, 0.20),
        edge=mix(bg, main, 0.55),
        text=safe(text, 7),
        dim=safe(mix(bg, text, 0.66), 5.5),
        faint=safe(mix(bg, text, 0.45)),
        accent=safe(main),
        second=safe(second),
        ok=safe("#6fd39a" if dark else "#17693a"),
        warn=safe("#e8a547" if dark else "#855000"),
        bad=safe("#f4778a" if dark else "#b3243d"),
    )


def textual_theme(name, colours):
    c = colours
    return Theme(
        name=name,
        dark=c.dark,
        primary=c.accent,
        secondary=c.second,
        accent=c.accent,
        foreground=c.text,
        background=c.bg,
        surface=c.panel,
        panel=c.raised,
        boost=c.raised,
        success=c.ok,
        warning=c.warn,
        error=c.bad,
        variables={
            "border": c.accent,
            "border-blurred": c.line,
            "ink": c.text,
            "dim": c.dim,
            "line": c.line,
            "edge": c.edge,
            "block-cursor-background": mix(c.bg, c.accent, 0.28),
            "block-cursor-foreground": c.text,
            "block-cursor-text-style": "none",
            "block-cursor-blurred-background": mix(c.bg, c.accent, 0.15),
            "block-cursor-blurred-foreground": c.text,
            "block-hover-background": c.raised,
            "scrollbar": c.line,
            "scrollbar-hover": c.edge,
            "scrollbar-active": c.accent,
            "scrollbar-background": c.bg,
            "scrollbar-background-hover": c.bg,
            "scrollbar-background-active": c.bg,
            "scrollbar-corner-color": c.bg,
            "input-cursor-background": c.accent,
            "input-cursor-foreground": c.bg,
            "text-muted": c.dim,
        },
    )
