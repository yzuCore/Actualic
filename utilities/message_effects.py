import asyncio
from collections import Counter
from io import BytesIO
import random
import re

import discord
from discord.ext import commands

from core import application_emojis, theme
from core.command_ui import BriefUsageError, card, safe
from utilities import cutout, linked_images
from utilities.picture_effects import EFFECTS as PICTURES, NeedsNumpy

MAX_INPUT = linked_images.MAX_BYTES
MAX_PIXELS = 6_000_000
FORMATS = ["GIF", "PNG", "JPEG", "WEBP"]
MAX_FRAMES = 300
MAX_TOTAL_PIXELS = 90_000_000
MAX_KEPT_PIXELS = 24_000_000
MAX_GIF_SIDE = 480
MAX_OUTPUT = 10 * 1024 * 1024 - 65536
OTHER_NAMES = {"removebackground": ("removebg", "nobg", "cutout"), "gif": ("togif",), "motherboard": ("circuitboard",), "speechbubble": ("bubble",), "grayscale": ("greyscale",), "motivate": ("poster",)}
PLAIN = ("uwuify", "reverse", "clap", "zalgo")


async def reply_message(ctx):
    reference = ctx.message.reference
    if not reference or not reference.message_id:
        return None
    if reference.channel_id != ctx.channel.id:
        raise BriefUsageError("Reply to a message in this channel.")
    try:
        return await ctx.channel.fetch_message(reference.message_id)
    except discord.HTTPException:
        raise BriefUsageError("I couldn’t read that reply. Check that the message still exists.") from None


UNTOUCHED = re.compile(r"(https?://\S+|<[^<>\s]+>)")


def uwu(text):
    parts = UNTOUCHED.split(text)
    for index in range(0, len(parts), 2):
        words = parts[index].translate(str.maketrans("lrLR", "wwWW"))
        parts[index] = re.sub(r"(?i)\b(n)([aeiou])", r"\1y\2", words)
    return "".join(parts)


def zalgo(text):
    marks = [chr(code) for code in (*range(0x300, 0x315), *range(0x316, 0x333))]
    each = min(4, max(1, (1900 - len(text)) // max(1, len(text))))
    parts = UNTOUCHED.split(text)
    for index in range(0, len(parts), 2):
        parts[index] = "".join(char + "".join(random.choices(marks, k=each)) if char.isalnum() else char
                               for char in parts[index])
    return "".join(parts)


def transform_text(kind, content):
    if kind == "uwuify":
        return uwu(content) + " uwu"
    if kind == "reverse":
        parts = UNTOUCHED.split(content)
        return "".join(part if index % 2 else part[::-1] for index, part in reversed(list(enumerate(parts))))
    if kind == "clap":
        return " 👏 ".join(content.split())
    if kind == "zalgo":
        return zalgo(content)
    if kind == "brainrot":
        return "POV: " + content + " · plot twist unlocked"
    if kind == "mock":
        letters = 0
        output = []
        for char in content:
            output.append(char.upper() if letters % 2 else char.lower())
            letters += int(char.isalpha())
        return "".join(output)
    raise ValueError("Unknown text effect")


def wrap_caption(text, font, stroke, width):
    lines, line = [], ""
    for word in text.split():
        while word:
            joined = f"{line} {word}" if line else word
            if font.getlength(joined) + stroke * 2 <= width:
                line, word = joined, ""
            elif line:
                lines.append(line)
                line = ""
            else:
                cut = len(word)
                while cut > 1 and font.getlength(word[:cut]) + stroke * 2 > width:
                    cut -= 1
                lines.append(word[:cut])
                word = word[cut:]
    return [*lines, line] if line else lines


def caption_bar(caption, width):
    from PIL import Image, ImageDraw

    from lastfm.wrapped_card import font as load_font

    for size in range(width // 9, width // 22, -3):
        font = load_font(size, bold=True)
        lines = wrap_caption(caption, font, 0, width - width // 12)
        if len(lines) <= 4:
            break
    text, spacing = "\n".join(lines), size // 5
    left, top, right, bottom = ImageDraw.Draw(Image.new("RGB", (1, 1))).multiline_textbbox(
        (0, 0), text, font=font, spacing=spacing, align="center")
    padding = round(size * 0.6)
    bar = Image.new("RGB", (width, round(bottom - top) + padding * 2), "#ffffff")
    ImageDraw.Draw(bar).multiline_text(
        ((width - (right - left)) / 2 - left, padding - top), text, font=font, fill="#000000",
        spacing=spacing, align="center")
    return bar


def under_bar(bar, picture):
    from PIL import Image

    canvas = Image.new("RGB", (bar.width, bar.height + picture.height), "#ffffff")
    canvas.paste(bar, (0, 0))
    canvas.paste(picture, ((bar.width - picture.width) // 2, bar.height))
    return canvas


def meme_caption(original, caption):
    from PIL import Image

    if original.width < 480:
        scale = min(480 / original.width, 900 / original.height)
        if scale > 1:
            original = original.resize((max(1, round(original.width * scale)), max(1, round(original.height * scale))),
                                       Image.Resampling.LANCZOS)
    return under_bar(caption_bar(caption, max(480, original.width)), original)


class CaptionNotFound(Exception):
    pass


class ResultTooLarge(Exception):
    pass


def caption_height(image):
    from PIL import Image

    width = min(image.width, 256)
    if width != image.width:
        image = image.resize((width, image.height), Image.Resampling.BOX)
    data, stride = image.tobytes(), width * 3

    def row(y):
        return [tuple(data[i:i + 3]) for i in range(y * stride, (y + 1) * stride, 3)]

    top = row(0)
    bar = Counter(top).most_common(1)[0][0]

    def near(pixel):
        return max(abs(a - b) for a, b in zip(pixel, bar)) <= 40

    if sum(map(near, top)) < 0.97 * width:
        return 0
    margin, limit, shade = max(1, width // 40), int(image.height * 0.7), sum(bar)
    ink_rows, last_ink = 0, -1
    for y in range(limit):
        pixels = row(y)
        if not all(map(near, pixels[:margin] + pixels[-margin:])):
            break
        if sum(1 for p in pixels if near(p) or max(p) - min(p) <= 48) < 0.92 * width:
            break
        if any(abs(sum(p) - shade) >= 300 for p in pixels):
            ink_rows, last_ink = ink_rows + 1, y
    else:
        return 0
    height = y
    if ink_rows < 2 or height - last_ink < 2:
        return 0
    if height < max(8, image.height * 0.04) or image.height - height < max(16, image.height * 0.2):
        return 0
    return height


def caption_edges(samples):
    from PIL import Image

    height = samples[0].height
    top = min(caption_height(frame) for frame in samples)
    bottom = min(caption_height(frame.transpose(Image.Transpose.FLIP_TOP_BOTTOM)) for frame in samples)
    if height - top - bottom < max(16, height * 0.2):
        top, bottom = (top, 0) if top >= bottom else (0, bottom)
    if not top and not bottom:
        raise CaptionNotFound
    return top, bottom


def check_size(incoming):
    count, area = getattr(incoming, "n_frames", 1), incoming.width * incoming.height
    if not 0 < area <= MAX_PIXELS or count > MAX_FRAMES or area * count > MAX_TOTAL_PIXELS:
        raise ValueError("Image exceeds the pixel limit")
    return count


def read_frames(incoming, count, top=0, bottom=0, side=None):
    from PIL import Image

    width, height = incoming.width, incoming.height - top - bottom
    scale = min(1, (MAX_KEPT_PIXELS / (width * height * count)) ** 0.5, (side or max(width, height)) / max(width, height))
    size = (max(1, int(width * scale)), max(1, int(height * scale)))
    frames, durations = [], []
    for index in range(count):
        incoming.seek(index)
        frame = incoming.convert("RGBA").crop((0, top, width, top + height))
        frames.append(frame if scale == 1 else frame.resize(size, Image.Resampling.BILINEAR))
        durations.append(incoming.info.get("duration", 100))
    return frames, durations


def save_gif(frames, durations, loop, output):
    frames[0].save(output, format="GIF", save_all=True, append_images=frames[1:], duration=durations,
                   loop=loop, disposal=2 if frames[0].mode == "RGBA" else 1)


def remove_caption(raw):
    from PIL import Image, ImageOps

    if len(raw) > MAX_INPUT:
        raise ValueError("Image exceeds the byte limit")
    output = BytesIO()
    with Image.open(BytesIO(raw), formats=FORMATS) as incoming:
        count = check_size(incoming)
        if count == 1:
            image = ImageOps.exif_transpose(incoming)
            image = image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
            top, bottom = caption_edges([image.convert("RGB")])
            image.crop((0, top, image.width, image.height - bottom)).save(output, format="PNG")
            name = "actualic-uncaption.png"
        else:
            samples = []
            for index in sorted({0, count // 4, count // 2, 3 * count // 4, count - 1}):
                incoming.seek(index)
                samples.append(incoming.convert("RGB"))
            top, bottom = caption_edges(samples)
            frames, durations = read_frames(incoming, count, top, bottom)
            save_gif(frames, durations, incoming.info.get("loop", 0), output)
            name = "actualic-uncaption.gif"
    if output.tell() > MAX_OUTPUT:
        raise ResultTooLarge
    output.seek(0)
    return output, name


def apply_effect(original, effect):
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    if effect == "invert":
        return ImageOps.invert(original)
    if effect == "pixelate":
        size = tuple(max(1, side // 14) for side in original.size)
        return original.resize(size, Image.Resampling.BOX).resize(original.size, Image.Resampling.NEAREST)
    if effect == "deepfry":
        original = ImageEnhance.Color(original).enhance(2.5)
        original = ImageEnhance.Contrast(original).enhance(1.7).filter(ImageFilter.SHARPEN)
        return ImageOps.posterize(original, 4)
    raise ValueError("Unknown image effect")


def render_picture(raw, effect, words=""):
    from PIL import Image, ImageOps

    from utilities import picture_effects

    if len(raw) > MAX_INPUT:
        raise ValueError("Image exceeds the byte limit")
    with Image.open(BytesIO(raw), formats=FORMATS) as incoming:
        count, loop = check_size(incoming), incoming.info.get("loop", 0)
        if count == 1:
            image = ImageOps.exif_transpose(incoming).convert("RGBA")
            image.thumbnail((900, 900), Image.Resampling.LANCZOS)
            frames, durations = [image], [100]
        else:
            frames, durations = read_frames(incoming, count, side=MAX_GIF_SIDE)
    for index, frame in enumerate(frames):
        frames[index] = Image.new("RGB", frame.size, "#ffffff")
        frames[index].paste(frame, mask=frame)
    frames, durations = picture_effects.apply(effect, frames, durations, words)
    output = BytesIO()
    if len(frames) > 1 or effect == "speechbubble":
        save_gif(frames, durations, loop, output)
        name = "actualic-effect.gif"
    else:
        frames[0].save(output, format="PNG")
        name = "actualic-effect.png"
    if output.tell() > MAX_OUTPUT:
        raise ResultTooLarge
    output.seek(0)
    return output, name


def make_gif(raw):
    from PIL import Image, ImageOps

    if len(raw) > MAX_INPUT:
        raise ValueError("Image exceeds the byte limit")
    with Image.open(BytesIO(raw), formats=FORMATS) as incoming:
        count, loop = check_size(incoming), incoming.info.get("loop", 0)
        if count == 1:
            image = ImageOps.exif_transpose(incoming).convert("RGBA")
            image.thumbnail((900, 900), Image.Resampling.LANCZOS)
            frames, durations = [image], [100]
        else:
            frames, durations = read_frames(incoming, count, side=MAX_GIF_SIDE)
    if all(frame.getchannel("A").getextrema()[0] >= 128 for frame in frames):
        frames = [frame.convert("RGB") for frame in frames]
    else:
        for frame in frames:
            frame.putalpha(frame.getchannel("A").point(lambda alpha: 255 if alpha >= 128 else 0))
    output = BytesIO()
    save_gif(frames, durations, loop, output)
    if output.tell() > MAX_OUTPUT:
        raise ResultTooLarge
    output.seek(0)
    return output, "actualic.gif"


def render_image(raw, effect, caption=""):
    from PIL import Image, ImageOps

    if len(raw) > MAX_INPUT:
        raise ValueError("Image exceeds the byte limit")
    output, name = BytesIO(), "actualic-effect.png"
    with Image.open(BytesIO(raw), formats=FORMATS) as incoming:
        count = check_size(incoming)
        if count == 1:
            original = ImageOps.exif_transpose(incoming).convert("RGB")
            original.thumbnail((900, 900), Image.Resampling.LANCZOS)
            original = meme_caption(original, caption) if effect == "caption" else apply_effect(original, effect)
            original.save(output, format="PNG")
        else:
            frames, durations = read_frames(incoming, count, side=MAX_GIF_SIDE)
            bar = caption_bar(caption, max(320, frames[0].width)) if effect == "caption" else None
            for index, frame in enumerate(frames):
                solid = Image.new("RGB", frame.size, "#ffffff")
                solid.paste(frame, mask=frame)
                frames[index] = under_bar(bar, solid) if bar else apply_effect(solid, effect)
            save_gif(frames, durations, incoming.info.get("loop", 0), output)
            name = "actualic-effect.gif"
    if output.tell() > MAX_OUTPUT:
        raise ResultTooLarge
    output.seek(0)
    return output, name


FILES = {"gif": make_gif, "removebackground": cutout.cut_out}


class MessageEffects(commands.Cog, name="Message effects"):
    def __init__(self, bot):
        self.bot = bot
        self.image_slots = asyncio.Semaphore(2)

    async def cog_load(self):
        self.registered = []
        try:
            install_effects(self)
        except Exception:
            await self.cog_unload()
            raise

    async def cog_unload(self):
        for command in self.registered:
            if self.bot.get_command(command.name) is command:
                self.bot.remove_command(command.name)

    async def text_effect(self, ctx, kind, content):
        source = await reply_message(ctx) if not content else None
        text = (content or (source.content if source else "")).strip()
        if not text:
            raise BriefUsageError("Add text or reply to a text message.")
        if len(text) > 1000:
            raise BriefUsageError("Choose up to 1,000 characters.")
        if kind in PLAIN:
            await ctx.send(transform_text(kind, text)[:2000], as_written=True, allowed_mentions=discord.AllowedMentions.none())
            return
        if kind == "achievement":
            embed = card(application_emojis.prefix("starboard_featured", "Achievement unlocked", limit=256),
                         safe(text, 1300), colour=theme.SUCCESS)
        else:
            embed = card(None, safe(transform_text(kind, text), 1300), colour=theme.COMMUNITY)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    async def image_effect(self, ctx, effect, caption="", member=None):
        if len(caption) > 160 or (effect in ("caption", "motivate") and not caption.strip(" |")):
            raise BriefUsageError("Write a caption of 1–160 characters and attach or reply to an image.")
        make = render_picture if effect in PICTURES else render_image
        file = await self.edited(ctx, make, effect, caption, member=member)
        await ctx.send(file=file, allowed_mentions=discord.AllowedMentions.none())

    async def edited(self, ctx, make, *details, member=None):
        message = None
        if member is None:
            message = ctx.message if ctx.message.attachments else await reply_message(ctx)
        if self.image_slots.locked():
            raise BriefUsageError("Two other images are being made. Try again in a moment.")
        async with self.image_slots:
            from PIL import Image

            try:
                async with asyncio.timeout(12):
                    data = await (member.display_avatar.with_size(512).read() if member else linked_images.read(message))
                output, name = await asyncio.to_thread(make, data, *details)
            except CaptionNotFound:
                raise BriefUsageError("I couldn't find a caption bar on that image. Uncaption removes a plain "
                                      "bar of text above or below the picture.") from None
            except NeedsNumpy:
                raise BriefUsageError("That isn't set up on this copy of Actualic. It needs numpy.") from None
            except cutout.NothingToCut:
                raise BriefUsageError("I couldn't tell the subject from its background. Try a clearer picture of one "
                                      "person or thing.") from None
            except ResultTooLarge:
                raise BriefUsageError("The result is too big to send. Try a shorter or smaller GIF.") from None
            except (discord.HTTPException, TimeoutError, ValueError, OSError, Image.DecompressionBombError):
                raise BriefUsageError("Actualic couldn't open that image. Try a GIF with fewer than "
                                      f"{MAX_FRAMES} frames, or a smaller picture.") from None
        return discord.File(output, filename=name)

    async def plain_file(self, ctx, make, member=None):
        file = await self.edited(ctx, make, member=member)
        await ctx.send(file=file, allowed_mentions=discord.AllowedMentions.none())


def install_effects(cog):
    def register(kind, image=False):
        async def callback(ctx, *, text: str = ""):
            if image:
                member, words = None, text
                if kind == "blur":
                    strength, _, rest = text.partition(" ")
                    if strength.isdigit() and len(strength) < 3:
                        if not 1 <= int(strength) <= 10:
                            raise BriefUsageError("Choose a blur from 1 to 10.")
                        words, text = strength, rest.strip()
                if text and kind not in ("caption", "motivate"):
                    try:
                        member = await commands.MemberConverter().convert(ctx, text)
                    except commands.BadArgument:
                        raise BriefUsageError("Attach an image, reply to one, or mention a member.") from None
                if kind in FILES:
                    await cog.plain_file(ctx, FILES[kind], member)
                    return
                await cog.image_effect(ctx, kind, words if kind in ("caption", "motivate", "blur") else "", member)
            else:
                await cog.text_effect(ctx, kind, text)
        callback = commands.cooldown(2, 12, commands.BucketType.user)(callback)
        help_text = "Attach a picture or GIF, reply to one, or mention a member." if image else "Add text or reply to a message."
        if kind == "caption":
            help_text = "Add a caption and attach a picture or GIF, or reply to one."
        elif kind == "motivate":
            help_text = "Add a title, and a smaller line after | if you like. Attach a picture or GIF, or reply to one."
        command = commands.Command(callback, name=kind, help=help_text, aliases=OTHER_NAMES.get(kind, ()))
        cog.bot.add_command(command)
        cog.registered.append(command)

    for kind in (*PLAIN, "brainrot", "mock", "achievement"):
        register(kind)
    for kind in ("deepfry", "pixelate", "invert", "caption", *PICTURES, *FILES):
        register(kind, image=True)

    async def uncaption(ctx):
        await cog.plain_file(ctx, remove_caption)
    command = commands.Command(commands.cooldown(2, 12, commands.BucketType.user)(uncaption), name="uncaption",
                               help="Attach a picture or GIF, or reply to one, to crop off its caption bar.")
    cog.bot.add_command(command)
    cog.registered.append(command)
