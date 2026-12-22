"""The look a server owner makes for Actualic in their own server: name, name style, bio, picture and banner.

Pictures are decoded within fixed limits, cropped to Discord's sizes and saved again, so nothing hidden in an
uploaded file is kept. They stay in the database because a seasonal look has to be able to switch back.
"""

import json
import re
import time
import unicodedata
from io import BytesIO

from core.command_ui import UsageError
from database.storage import _connection, add_column

NAME_LIMIT = 32
BIO_LIMIT = 190
MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000
SIZES = {"avatar": (512, 512), "banner": (1360, 480)}
FIELDS = ("nick", "bio", "avatar", "banner", "style")
# Discord's own numbers and names for name styles. They aren't in its documentation; checked on beta in December 2026.
FONTS = {11: "gg sans", 3: "Sakura", 4: "Jellybean", 6: "Modern", 7: "Medieval", 8: "8Bit", 10: "Vampyre",
         12: "Tempo", 13: "Monkey Bars", 14: "Mainframe", 15: "Headbang", 16: "Journal"}
EFFECTS = {1: "Solid", 2: "Gradient", 3: "Neon", 4: "Toon", 5: "Pop"}
GRADIENT = 2


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS persona_custom (
        guild INTEGER PRIMARY KEY, nick TEXT, bio TEXT, avatar BLOB, banner BLOB, updated INTEGER NOT NULL)""")
    add_column(db, "persona_custom", "style", "TEXT")


def _read(db, guild):
    row = db.execute("SELECT nick,bio,avatar,banner,style,updated FROM persona_custom WHERE guild=?", (guild,)).fetchone()
    if not row or not any(row[:-1]):
        return None
    look = dict(zip((*FIELDS, "updated"), row))
    look["style"] = json.loads(look["style"]) if look["style"] else None
    return look


def load(root, guild):
    """The saved look, or None when there is nothing in it."""
    with _connection(root) as db:
        prepare(db)
        return _read(db, guild)


def change(root, guild, fields):
    """Save some parts of the look and leave the rest. Returns the whole look, or None if it's now empty."""
    if not set(fields) <= set(FIELDS):
        raise ValueError("Unknown persona field")
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        look = _read(db, guild) or dict.fromkeys(FIELDS)
        # Always moves on, so an edit can be told apart from the version in use.
        updated = max(int(time.time() * 1000), look.get("updated", 0) + 1)
        look.update(fields)
        look["style"] = json.dumps(look["style"]) if look["style"] else None
        db.execute("INSERT OR REPLACE INTO persona_custom(guild,nick,bio,avatar,banner,style,updated) VALUES (?,?,?,?,?,?,?)",
                   (guild, *(look[key] for key in FIELDS), updated))
        return _read(db, guild)


def forget_guild(root, guild):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM persona_custom WHERE guild=?", (guild,))


def clean_text(text, limit, label, *, lines=False):
    """Tidy owner-written text; empty means Actualic's usual one."""
    kept = "".join(c for c in (text or "") if c == "\n" or unicodedata.category(c) not in ("Cc", "Cs"))
    kept = "\n".join(" ".join(line.split()) for line in kept.split("\n")).strip()
    if not lines:
        kept = " ".join(kept.split())
    if len(kept) > limit:
        raise UsageError(f"Keep the {label} to {limit} characters. That one has {len(kept)}.")
    return kept or None


def clean_style(font, effect, colours):
    """A name style from what the owner typed or picked. No effect means Discord's plain name."""
    if not effect:
        return None
    try:
        font, effect = int(11 if font is None else font), int(effect)
    except (TypeError, ValueError):
        raise UsageError("Choose a font and an effect from the lists.") from None
    if font not in FONTS or effect not in EFFECTS:
        raise UsageError("Choose a font and an effect from the lists.")
    found = [int(code, 16) for code in re.findall(r"(?<![0-9a-zA-Z])#?([0-9a-fA-F]{6})(?![0-9a-zA-Z])", colours or "")]
    wanted = 2 if effect == GRADIENT else 1
    if len(found) < wanted:
        raise UsageError("A gradient needs two colours, such as `#FFB3D4 #C9A7FF`." if wanted == 2
                         else "Add a colour, such as `#FFB3D4`.")
    return {"font": font, "effect": effect, "colours": found[:wanted]}


def style_text(style):
    """A style in words: Sakura · Gradient · #FFB3D4 to #C9A7FF."""
    return f"{FONTS[style['font']]} · {EFFECTS[style['effect']]} · {' to '.join(f'#{c:06X}' for c in style['colours'])}"


def picture_type(data):
    return "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"


def fit(raw, kind):
    """Crop an uploaded picture to Discord's size and save it as a new PNG or JPEG. Animated ones keep one frame."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    what = "picture" if kind == "avatar" else "banner"
    if len(raw) > MAX_BYTES:
        raise UsageError(f"That {what} is over 8 MB. Choose a smaller one.")
    try:
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP", "GIF")) as incoming:
            if not 0 < incoming.width * incoming.height <= MAX_PIXELS:
                raise UsageError(f"That {what} has too many pixels. Choose a smaller one.")
            incoming.seek(0)
            image = ImageOps.exif_transpose(incoming).convert("RGBA")
    except UsageError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError, EOFError):
        raise UsageError(f"Actualic couldn't open that {what}. Use a PNG, JPEG, WebP or GIF.") from None
    image = ImageOps.fit(image, SIZES[kind], Image.Resampling.LANCZOS)
    output = BytesIO()
    if image.getchannel("A").getextrema()[0] < 255:
        image.save(output, "PNG", optimize=True)
    else:
        image.convert("RGB").save(output, "JPEG", quality=92, optimize=True)
    return output.getvalue()
