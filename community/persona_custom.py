import json
import re
import time
import unicodedata
from io import BytesIO

from core.command_ui import UsageError
from database.storage import _connection, add_column

NAME_LIMIT = 32
BIO_LIMIT = 190
MAX_BYTES = 25 * 1024 * 1024
MAX_PIXELS = 40_000_000
SIZES = {"avatar": (512, 512), "banner": (1360, 480)}
GIF_SIZES = {"avatar": ((320, 320), (240, 240), (160, 160)), "banner": ((680, 240), (510, 180), (340, 120))}
MAX_GIF_BYTES = 4_500_000
MAX_FRAMES, KEPT_FRAMES = 600, 120
MAX_TOTAL_PIXELS = 250_000_000
FIELDS = ("nick", "bio", "avatar", "banner", "style")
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
    with _connection(root) as db:
        prepare(db)
        return _read(db, guild)


def change(root, guild, fields):
    if not set(fields) <= set(FIELDS):
        raise ValueError("Unknown persona field")
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        look = _read(db, guild) or dict.fromkeys(FIELDS)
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
    kept = "".join(c for c in (text or "") if c == "\n" or unicodedata.category(c) not in ("Cc", "Cs"))
    kept = "\n".join(" ".join(line.split()) for line in kept.split("\n")).strip()
    if not lines:
        kept = " ".join(kept.split())
    if len(kept) > limit:
        raise UsageError(f"Keep the {label} to {limit} characters. That one has {len(kept)}.")
    return kept or None


def clean_style(font, effect, colours):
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
    return f"{FONTS[style['font']]} · {EFFECTS[style['effect']]} · {' to '.join(f'#{c:06X}' for c in style['colours'])}"


def picture_type(data):
    if data.startswith(b"GIF8"):
        return "image/gif"
    return "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"


def moving_picture(incoming, kind, what):
    from PIL import Image, ImageOps

    count = incoming.n_frames
    if count > MAX_FRAMES or incoming.width * incoming.height * count > MAX_TOTAL_PIXELS:
        raise UsageError(f"That moving {what} is too long or too large. Try a shorter or smaller one.")
    step, frames, durations = -(-count // KEPT_FRAMES), [], []
    for index in range(count):
        incoming.seek(index)
        if index % step == 0:
            frame = ImageOps.fit(incoming.convert("RGBA"), GIF_SIZES[kind][0], Image.Resampling.BILINEAR)
            frame.putalpha(frame.getchannel("A").point(lambda alpha: 255 if alpha >= 128 else 0))
            frames.append(frame)
            durations.append(0)
        durations[-1] += max(20, int(incoming.info.get("duration") or 100))
    if all(frame.getchannel("A").getextrema()[0] for frame in frames):
        frames = [frame.convert("RGB") for frame in frames]
    for size in GIF_SIZES[kind]:
        if size != frames[0].size:
            frames = [frame.resize(size, Image.Resampling.NEAREST if frame.mode == "RGBA" else Image.Resampling.BILINEAR)
                      for frame in frames]
        output = BytesIO()
        frames[0].save(output, "GIF", save_all=True, append_images=frames[1:], duration=durations, loop=0,
                       disposal=2 if frames[0].mode == "RGBA" else 1)
        if output.tell() <= MAX_GIF_BYTES:
            return output.getvalue()
    raise UsageError(f"That moving {what} is too detailed to fit. Try a shorter or simpler one.")


def fit(raw, kind, *, moving=False):
    from PIL import Image, ImageOps, UnidentifiedImageError

    what = "picture" if kind == "avatar" else "banner"
    if len(raw) > MAX_BYTES:
        raise UsageError(f"That {what} is over {MAX_BYTES >> 20} MB. Choose a smaller one.")
    try:
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP", "GIF")) as incoming:
            if not 0 < incoming.width * incoming.height <= MAX_PIXELS:
                raise UsageError(f"That {what} has too many pixels. Choose a smaller one.")
            if moving and getattr(incoming, "n_frames", 1) > 1:
                return moving_picture(incoming, kind, what)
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
