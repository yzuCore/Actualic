import asyncio
from io import BytesIO
import random
import re

import discord
from discord import app_commands
from discord.ext import commands

from core import application_emojis, theme
from core.command_ui import BriefUsageError, card, safe

MAX_INPUT = 4 * 1024 * 1024
MAX_PIXELS = 6_000_000
PLAIN = ("uwuify", "reverse", "clap", "zalgo")  # Sent as ordinary text, not in an embed.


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


# Links, mentions and custom emojis stop working if a single letter changes.
UNTOUCHED = re.compile(r"(https?://\S+|<[^<>\s]+>)")


def uwu(text):
    """The text in uwu-speak, with links, mentions and custom emojis left working."""
    parts = UNTOUCHED.split(text)
    for index in range(0, len(parts), 2):
        words = parts[index].translate(str.maketrans("lrLR", "wwWW"))
        parts[index] = re.sub(r"(?i)\b(n)([aeiou])", r"\1y\2", words)
    return "".join(parts)


def zalgo(text):
    """Text with stray accents piled on it, short enough to send."""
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


def quote_card(text, source=None):
    quote = safe(text, 1300)
    embed = card("Quote", "\n".join("> " + line for line in quote.splitlines()),
                 colour=theme.NEUTRAL)
    if source is not None:
        embed.set_footer(text=f"Quoted from {safe(source.author.display_name, 70)}")
        embed.url = source.jump_url
    return embed


def wrap_caption(text, font, stroke, width):
    """Lines that fit the width, measured in pixels. A word longer than a line is split."""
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


def meme_caption(original, caption):
    """The image under a white bar with big, bold black text."""
    from PIL import Image, ImageDraw, ImageFont

    if original.width < 480:
        scale = min(480 / original.width, 900 / original.height)
        if scale > 1:
            original = original.resize((max(1, round(original.width * scale)), max(1, round(original.height * scale))),
                                       Image.Resampling.LANCZOS)
    width = max(480, original.width)
    for size in range(width // 9, width // 22, -3):
        font = ImageFont.load_default(size=size)
        stroke = max(1, size // 24)  # The built-in font has no bold style, so thicken the letters.
        lines = wrap_caption(caption, font, stroke, width - width // 12)
        if len(lines) <= 4:
            break
    text, spacing = "\n".join(lines), size // 5
    left, top, right, bottom = ImageDraw.Draw(original).multiline_textbbox(
        (0, 0), text, font=font, spacing=spacing, align="center", stroke_width=stroke)
    padding = round(size * 0.6)
    bar = round(bottom - top) + padding * 2
    canvas = Image.new("RGB", (width, bar + original.height), "#ffffff")
    ImageDraw.Draw(canvas).multiline_text(
        ((width - (right - left)) / 2 - left, padding - top), text, font=font, fill="#000000",
        spacing=spacing, align="center", stroke_width=stroke, stroke_fill="#000000")
    canvas.paste(original, ((width - original.width) // 2, bar))
    return canvas


def render_image(raw, effect, caption=""):
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    if len(raw) > MAX_INPUT:
        raise ValueError("Image exceeds the byte limit")
    with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as incoming:
        if not 0 < incoming.width * incoming.height <= MAX_PIXELS:
            raise ValueError("Image exceeds the pixel limit")
        original = ImageOps.exif_transpose(incoming).convert("RGB")
    original.thumbnail((900, 900), Image.Resampling.LANCZOS)
    if effect == "invert":
        original = ImageOps.invert(original)
    elif effect == "pixelate":
        size = tuple(max(1, side // 14) for side in original.size)
        original = original.resize(size, Image.Resampling.BOX).resize(original.size, Image.Resampling.NEAREST)
    elif effect == "deepfry":
        original = ImageEnhance.Color(original).enhance(2.5)
        original = ImageEnhance.Contrast(original).enhance(1.7).filter(ImageFilter.SHARPEN)
        original = ImageOps.posterize(original, 4)
    elif effect == "caption":
        original = meme_caption(original, caption)
    else:
        raise ValueError("Unknown image effect")
    output = BytesIO()
    original.save(output, format="PNG")
    output.seek(0)
    return output


class MessageEffects(commands.Cog, name="Message effects"):
    def __init__(self, bot):
        self.bot = bot
        self.image_slots = asyncio.Semaphore(2)
        self.context = app_commands.ContextMenu(name="Quote message", callback=self.context_quote)

    async def cog_load(self):
        self.bot.tree.add_command(self.context)
        self.registered = []
        try:
            install_effects(self)
        except Exception:
            await self.cog_unload()
            raise

    async def cog_unload(self):
        self.bot.tree.remove_command(self.context.name, type=self.context.type)
        for command in self.registered:
            if self.bot.get_command(command.name) is command:
                self.bot.remove_command(command.name)

    async def context_quote(self, interaction: discord.Interaction, message: discord.Message):
        if message.channel.id != interaction.channel_id or not message.content.strip():
            await interaction.response.send_message("Choose a text message in this channel.", ephemeral=True)
            return
        await interaction.response.send_message(embed=quote_card(message.content, message),
                                                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def text_effect(self, ctx, kind, content):
        source = await reply_message(ctx) if not content else None
        text = (content or (source.content if source else "")).strip()
        if not text:
            raise BriefUsageError("Add text or reply to a text message.")
        if len(text) > 1000:
            raise BriefUsageError("Choose up to 1,000 characters.")
        if kind in PLAIN:
            await ctx.send(transform_text(kind, text)[:2000], allowed_mentions=discord.AllowedMentions.none())
            return
        if kind == "quote":
            embed = quote_card(text, source)
        elif kind == "achievement":
            embed = card(application_emojis.prefix("starboard_featured", "Achievement unlocked", limit=256),
                         safe(text, 1300), colour=theme.SUCCESS)
        else:
            embed = card(kind.title(), safe(transform_text(kind, text), 1300), colour=theme.COMMUNITY)
            if source is not None:
                embed.url = source.jump_url
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    async def image_effect(self, ctx, effect, caption=""):
        if len(caption) > 160 or (effect == "caption" and not caption.strip()):
            raise BriefUsageError("Write a caption of 1–160 characters and attach or reply to an image.")
        message = ctx.message if ctx.message.attachments else await reply_message(ctx)
        image = next((item for item in message.attachments if item.content_type in {
            "image/jpeg", "image/png", "image/webp"}) , None) if message else None
        if image is None or image.size > MAX_INPUT:
            raise BriefUsageError("Attach or reply to a PNG, JPEG or WebP image under 4 MB.")
        if self.image_slots.locked():
            raise BriefUsageError("Two other images are being made. Try again in a moment.")
        async with self.image_slots:
            from PIL import Image

            try:
                async with asyncio.timeout(8):
                    data = await image.read()
                output = await asyncio.to_thread(render_image, data, effect, caption)
            except (discord.HTTPException, TimeoutError, ValueError, OSError, Image.DecompressionBombError):
                raise BriefUsageError("Actualic couldn't open that image. Try a smaller PNG or JPEG.") from None
        file = discord.File(output, filename="actualic-effect.png")
        if effect == "caption":  # A meme is the whole message, ready to save or forward.
            await ctx.send(file=file, allowed_mentions=discord.AllowedMentions.none())
            return
        embed = card(effect.title(), colour=theme.COMMUNITY)
        embed.set_image(url="attachment://actualic-effect.png")
        await ctx.send(embed=embed, file=file, allowed_mentions=discord.AllowedMentions.none())


def install_effects(cog):
    def register(kind, image=False):
        async def callback(ctx, *, text: str = ""):
            if image:
                if text and kind != "caption":
                    raise BriefUsageError("Attach an image or reply to one.")
                await cog.image_effect(ctx, kind, text)
            else:
                await cog.text_effect(ctx, kind, text)
        callback = commands.cooldown(2, 12, commands.BucketType.user)(callback)
        help_text = "Attach a PNG, JPEG or WebP, or reply to an image." if image else "Add text or reply to a message."
        if kind == "caption":
            help_text = "Add a caption and attach a PNG, JPEG or WebP, or reply to an image."
        command = commands.Command(callback, name=kind, help=help_text)
        cog.bot.add_command(command)
        cog.registered.append(command)

    for kind in (*PLAIN, "brainrot", "mock", "quote", "achievement"):
        register(kind)
    for kind in ("deepfry", "pixelate", "invert", "caption"):
        register(kind, image=True)
