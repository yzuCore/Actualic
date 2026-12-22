"""Profile pictures: 8×8 pixel art, drawn in half-block characters as four rows of eight.

A picture is either a preset's name or {"pixels": [eight rows of eight "rrggbb" or "------"]}, made from
any image with `from_image`. Both are small enough to travel with every message.
"""

from pathlib import Path
import re

from rich.text import Text

SIZE = 8
EMPTY = "------"
HEX = re.compile(r"[0-9a-f]{6}|-{6}")
MAX_IMAGE_BYTES = 10 * 1024 * 1024

# Each preset: a label, its colours and the drawing. "." is see-through.
PRESETS = {
    "citrus": ("Citrus", {"g": "6fd08c", "o": "ff9a2e", "h": "ffd9a0"},
               ("....gg..", "...gg...", ".oooooo.", "oohooooo", "oooooooo", "oooooooo", ".oooooo.", "..oooo..")),
    "eye": ("The eye", {"w": "d4cfe0", "p": "9d8cd6", "k": "0b0a0f"},
            ("........", "..wwww..", ".wwppww.", "wwpkkpww", "wwpkkpww", ".wwppww.", "..wwww..", "........")),
    "station": ("Station", {"r": "ef5a6f", "a": "857d9b"},
                ("...rr...", "...aa...", "..a..a..", "..aaaa..", ".a.aa.a.", ".aaaaaa.", "a..aa..a", "aaaaaaaa")),
    "ghost": ("Ghost", {"w": "e8e4f0", "k": "0b0a0f"},
              ("..wwww..", ".wwwwww.", "wwkwwkww", "wwwwwwww", "wwwwwwww", "wwwwwwww", "wwwwwwww", "w.ww.ww.")),
    "bell": ("Bell", {"a": "e8a547", "d": "a8742c"},
             ("...dd...", "..aaaa..", ".aaaaaa.", ".aaaaaa.", ".aaaaaa.", "aaaaaaaa", "...dd...", "........")),
    "robot": ("Robot", {"c": "5ec8d8", "g": "857d9b", "k": "0b0a0f"},
              ("...cc...", ".gggggg.", ".gcggcg.", ".gggggg.", ".gkkkkg.", "..gggg..", ".gggggg.", ".g....g.")),
    "moon": ("Moon", {"y": "f2e3a0"},
             ("..yyy...", ".yyy....", "yyy.....", "yyy.....", "yyy.....", "yyyy....", ".yyyyyy.", "..yyyy..")),
    "cat": ("Cat", {"d": "6e5e9c", "g": "6fd08c", "p": "ef5a6f"},
            ("d......d", "dd....dd", "dddddddd", "dgddddgd", "dddddddd", "dddpdddd", ".dddddd.", "..dddd..")),
}
DEFAULT = "eye"


def preset_pixels(name):
    _, colours, rows = PRESETS[name]
    return [[colours[c] if c in colours else EMPTY for c in row] for row in rows]


def clean_avatar(value):
    """A preset name, or a custom picture with exactly eight rows of eight colours. Anything else is the default."""
    if isinstance(value, str) and value in PRESETS:
        return value
    if isinstance(value, dict) and isinstance(value.get("pixels"), list) and len(value["pixels"]) == SIZE:
        rows = value["pixels"]
        if all(isinstance(row, str) and len(row) == SIZE * 6 and len(HEX.findall(row)) == SIZE for row in rows):
            return {"pixels": list(rows)}
    return DEFAULT


def pixels(avatar):
    """Eight rows of eight colours ("rrggbb" or EMPTY)."""
    avatar = clean_avatar(avatar)
    if isinstance(avatar, str):
        return preset_pixels(avatar)
    return [HEX.findall(row) for row in avatar["pixels"]]


def render(avatar, background="100e16"):
    """Four lines of eight half-blocks: each character is a pixel above another."""
    grid = pixels(avatar)
    text = Text(no_wrap=True, end="")
    for top, bottom in zip(grid[0::2], grid[1::2]):
        for upper, lower in zip(top, bottom):
            upper = upper if upper != EMPTY else background
            lower = lower if lower != EMPTY else background
            text.append("▀", style=f"#{upper} on #{lower}")
        text.append("\n")
    text.rstrip()
    return text


def label(avatar):
    avatar = clean_avatar(avatar)
    return PRESETS[avatar][0] if isinstance(avatar, str) else "Your picture"


def from_image(path):
    """Shrink any picture to 8×8: the middle square, with see-through kept. Raises ValueError with plain words."""
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:
        raise ValueError("Pictures need Pillow: py -m pip install pillow") from None
    path = Path(path).expanduser()
    try:
        if path.stat().st_size > MAX_IMAGE_BYTES:
            raise ValueError("That picture is over 10 MB.")
        with Image.open(path) as image:
            if image.width * image.height > 50_000_000:
                raise ValueError("That picture is too big.")
            image.draft("RGB", (64, 64))
            image = image.convert("RGBA")
    except FileNotFoundError:
        raise ValueError(f"There's no picture at {path}.") from None
    except (UnidentifiedImageError, Image.DecompressionBombError):
        raise ValueError("That file isn't a picture Pillow can read.") from None
    except OSError as error:
        raise ValueError(f"Couldn't read that picture ({error.strerror or type(error).__name__}).") from None
    side = min(image.size)
    left, top = (image.width - side) // 2, (image.height - side) // 2
    small = image.crop((left, top, left + side, top + side)).resize((SIZE, SIZE), Image.Resampling.LANCZOS)
    rows = []
    for y in range(SIZE):
        row = ""
        for x in range(SIZE):
            r, g, b, a = small.getpixel((x, y))
            row += EMPTY if a < 128 else f"{r:02x}{g:02x}{b:02x}"
        rows.append(row)
    return {"pixels": rows}
