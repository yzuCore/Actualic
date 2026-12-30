import asyncio
import sqlite3
from functools import lru_cache

import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image, ImageDraw, ImageEnhance, ImageFont

from core import theme
from core.command_ui import BriefUsageError, card
from core.modules import Module
from database.storage import _connection
from lastfm.wrapped_card import font
from utilities.fun_images import drawable, finish, open_avatar, wrapped
from utilities.message_effects import reply_message

WIDTH, HEIGHT = 1200, 630
MOST = 500
ITALIC = ("C:/Windows/Fonts/segoeuii.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf")
FAILED = (discord.HTTPException, TimeoutError, ValueError, OSError)


@lru_cache(maxsize=4)
def italic(size):
    for path in ITALIC:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return font(size)


def draw_quote(raw, text, name, handle, *, colour=False, light=False, flip=False):
    back, ink, quiet = ("#f6f4f1", "#17151a", "#77727d") if light else ("#000000", "#ffffff", "#8a8a8a")
    picture = Image.new("RGB", (WIDTH, HEIGHT), back)
    face = open_avatar(raw, HEIGHT)
    solid = Image.new("RGB", face.size, back)
    solid.paste(face, mask=face)
    face = solid if colour else ImageEnhance.Contrast(solid.convert("L")).enhance(1.15).convert("RGB")
    fade = Image.new("L", (HEIGHT, 1))
    fade.putdata([round(255 * min(1, (HEIGHT - x) / (HEIGHT * 0.75)) ** 1.4) for x in range(HEIGHT)])
    if flip:
        fade = fade.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    picture.paste(face, (WIDTH - HEIGHT if flip else 0, 0), fade.resize((HEIGHT, HEIGHT)))
    draw = ImageDraw.Draw(picture)
    left, room = 50 if flip else 590, WIDTH - 590 - 50
    middle, text = left + room // 2, drawable(text)
    for size in (60, 52, 44, 38, 32, 27, 23, 20):
        lines = wrapped(text, font(size), room, (HEIGHT - 190) // round(size * 1.3))
        if lines is not None:
            break
    else:
        raise ValueError("The quote is too long")
    step = round(size * 1.3)
    top = (HEIGHT - step * len(lines) - 96) // 2
    for index, line in enumerate(lines):
        draw.text((middle, top + index * step), line, font=font(size), fill=ink, anchor="ma")
    below = top + step * len(lines) + 24
    draw.line((middle - 26, below, middle + 26, below), fill=quiet, width=2)
    draw.text((middle, below + 14), (drawable(name) or handle)[:40], font=italic(31), fill=ink, anchor="ma")
    draw.text((middle, below + 56), f"@{handle}"[:40], font=font(20), fill=quiet, anchor="ma")
    draw.text((left if flip else WIDTH - 22, HEIGHT - 16), "Actualic", font=font(17), fill=quiet, anchor="ls" if flip else "rs")
    return finish(picture)


CHOICES = {
    "colour": ("colour", True), "color": ("colour", True), "grey": ("colour", False), "gray": ("colour", False),
    "light": ("light", True), "dark": ("light", False), "right": ("flip", True), "left": ("flip", False),
}


def prepare(db):
    db.execute("CREATE TABLE IF NOT EXISTS quote_settings (member INTEGER PRIMARY KEY, style TEXT NOT NULL)")


def saved_style(db, member):
    try:
        row = db.execute("SELECT style FROM quote_settings WHERE member=?", (member,)).fetchone()
    except sqlite3.OperationalError:
        return {}
    return dict.fromkeys(row[0].split(), True) if row else {}


def load_style(root, member):
    with _connection(root) as db:
        return saved_style(db, member)


def change_style(root, member, changes):
    with _connection(root) as db:
        prepare(db)
        style = {name: True for name, on in ({**saved_style(db, member), **changes} if changes else {}).items() if on}
        if style:
            db.execute("INSERT OR REPLACE INTO quote_settings VALUES (?,?)", (member, " ".join(sorted(style))))
        else:
            db.execute("DELETE FROM quote_settings WHERE member=?", (member,))
    return style


def forget_member(db, member):
    prepare(db)
    db.execute("DELETE FROM quote_settings WHERE member=?", (member,))


class Quotes(commands.Cog):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.slots = asyncio.Semaphore(2)
        self.menu = app_commands.ContextMenu(name="Quote message", callback=self.quote_menu)

    async def cog_load(self):
        self.bot.tree.add_command(self.menu)

    async def cog_unload(self):
        self.bot.tree.remove_command(self.menu.name, type=self.menu.type)

    async def details(self, author, text):
        text = text.strip()
        if not drawable(text):
            raise BriefUsageError("There's no text in that message to quote.")
        if len(text) > MOST:
            raise BriefUsageError(f"That's too long for a picture. Choose a message of up to {MOST} characters.")
        try:
            async with asyncio.timeout(10):
                avatar = await author.display_avatar.replace(size=1024, static_format="png").read()
        except FAILED:
            raise BriefUsageError("Actualic couldn't get their avatar. Try again in a moment.") from None
        return avatar, text, author.display_name, author.name

    async def draw(self, details, maker):
        if self.slots.locked():
            raise BriefUsageError("Two other pictures are being made. Try again in a moment.")
        async with self.slots:
            style = await asyncio.to_thread(load_style, self.root, maker)
            try:
                return await asyncio.to_thread(draw_quote, *details, **style)
            except FAILED:
                raise BriefUsageError("Actualic couldn't make that picture. Try a shorter message.") from None

    @commands.command(aliases=["quotepic"])
    @commands.guild_only()
    @commands.cooldown(2, 12, commands.BucketType.user)
    async def quote(self, ctx, *, text: str = ""):
        """Reply to a message to turn it into a quote picture, or type your own words."""
        source = None if text else await reply_message(ctx)
        if source is None and not text:
            raise BriefUsageError("Reply to a message to quote it, or type your own words after the command.")
        author = source.author if source else ctx.author
        details = await self.details(author, source.clean_content if source else text)
        await ctx.send(file=discord.File(await self.draw(details, ctx.author.id), "quote.png"))

    @commands.command(aliases=["quotestyle"])
    async def quotesettings(self, ctx, *, choices: str = ""):
        """Choose how the quote pictures you make look. Use colour or grey, light or dark, left or right, or reset."""
        words = choices.casefold().replace(",", " ").split()
        if not words:
            style = await asyncio.to_thread(load_style, self.root, ctx.author.id)
            await ctx.send(embed=card("Your quote pictures", described(style)).set_footer(
                text=f"{ctx.clean_prefix}quotesettings colour light right, or reset"))
            return
        if words != ["reset"] and (unknown := [word for word in words if word not in CHOICES]):
            raise BriefUsageError("Choose from `colour`, `grey`, `light`, `dark`, `left` and `right`, or use `reset`."
                                  if unknown != ["reset"] else "Use `reset` on its own.")
        changes = {} if words == ["reset"] else dict(CHOICES[word] for word in words)
        style = await asyncio.to_thread(change_style, self.root, ctx.author.id, changes)
        await ctx.send(embed=card("Quote pictures updated", described(style), colour=theme.SUCCESS))

    async def quote_menu(self, interaction: discord.Interaction, message: discord.Message):
        try:
            if message.channel.id != interaction.channel_id:
                raise BriefUsageError("Choose a message in this channel.")
            await interaction.response.defer(ephemeral=True)
            output = await self.draw(await self.details(message.author, message.clean_content), interaction.user.id)
        except BriefUsageError as error:
            reply = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
            await reply(str(error), ephemeral=True)
            return
        await interaction.followup.send(file=discord.File(output, "quote.png"), ephemeral=True)


def described(style):
    return "\n".join((f"**Avatar** · {'In colour' if style.get('colour') else 'Black and white'}, on the {'right' if style.get('flip') else 'left'}",
                      f"**Background** · {'Light' if style.get('light') else 'Dark'}"))


MODULE = Module(
    name="quotes",
    title="Quotes",
    summary="Turns a message into a quote picture.",
    category="Fun",
    cogs=(lambda ctx: Quotes(ctx.bot, ctx.runtime),),
    files=("utilities/quotes.py",),
    forget_member=forget_member,
    configurable=False,
)
