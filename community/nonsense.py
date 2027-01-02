import asyncio
import functools
import io
import logging
import random
import re
import time
from collections import OrderedDict, deque

import discord
from discord.ext import commands
from PIL import Image, ImageDraw

from community.slurs import has_slur
from core import theme
from core.command_input import TextChannelReference
from core.command_ui import UsageError, card, field
from core.modules import Module
from core.permissions import has_permission
from database.storage import _connection
from security.action_notices import LINKED

log = logging.getLogger(__name__)
FEATURE = "nonsense"
NAME = "noob"
KEPT = 500
KEPT_FOR = 24 * 3600
CHANNELS = 5
ENOUGH = 20
EVERY = (3, 6)
WORDS = 25
FILTER_WAIT = 1.0
SKIPPED_WORD = re.compile(r"[@<>`|]|(?:\d\D?){5,}")


def prepare(db):
    db.execute("CREATE TABLE IF NOT EXISTS nonsense_optout (member INTEGER PRIMARY KEY) WITHOUT ROWID")


def load(root):
    with _connection(root) as db:
        prepare(db)
        return {member for (member,) in db.execute("SELECT member FROM nonsense_optout")}


def save(root, member, out):
    with _connection(root) as db:
        prepare(db)
        db.execute("INSERT OR IGNORE INTO nonsense_optout VALUES (?)" if out
                   else "DELETE FROM nonsense_optout WHERE member=?", (member,))


def learnable(text):
    if LINKED.search(text) or has_slur(text):
        return ()
    words = tuple(word[:30] for word in text.split() if not SKIPPED_WORD.search(word))[:40]
    return words if len(words) > 1 else ()


def shuffled(messages, rng):
    follows = {}
    for words in messages:
        for word, following in zip(words, (*words[1:], None)):
            follows.setdefault(word.casefold(), []).append(following)
    said = [rng.choice(messages)[0]]
    while len(said) < WORDS and (word := rng.choice(follows[said[-1].casefold()])) is not None:
        said.append(word)
    return said


def compose(messages, rng, allowed, attempts=40):
    real = [f" {' '.join(words)} ".casefold() for words in messages]
    for _ in range(attempts):
        said = shuffled(messages, rng)
        text = " ".join(said)
        if len(said) > 2 and not any(f" {text} ".casefold() in message for message in real) and allowed(text):
            return text
    return None


@functools.cache
def picture():
    size = 512
    image = Image.new("RGB", (size, size), "#7fd6c2")
    draw = ImageDraw.Draw(image)
    ink = "#2b2233"
    draw.ellipse((56, 70, 456, 470), fill="#ffd95e", outline=ink, width=12)
    for box, pupil in (((120, 150, 250, 290), (200, 235, 232, 267)), ((275, 180, 365, 270), (288, 196, 312, 220))):
        draw.ellipse(box, fill="white", outline=ink, width=10)
        draw.ellipse(pupil, fill=ink)
    draw.line((122, 128, 236, 112), fill=ink, width=14)
    draw.line((282, 140, 366, 166), fill=ink, width=14)
    draw.chord((160, 270, 370, 420), 5, 185, fill="#8f2d3f", outline=ink, width=10)
    draw.rounded_rectangle((222, 340, 256, 372), 5, fill="white", outline=ink, width=6)
    draw.ellipse((270, 372, 340, 452), fill="#ff8fa3", outline=ink, width=8)
    draw.polygon(((256, 18), (190, 92), (322, 92)), fill="#e8604c", outline=ink, width=10)
    draw.ellipse((238, 4, 274, 40), fill="white", outline=ink, width=8)
    output = io.BytesIO()
    image.resize((256, 256), Image.Resampling.LANCZOS).save(output, "PNG")
    return output.getvalue()


class Nonsense(commands.Cog, name="Nonsense"):
    def __init__(self, bot, root, rng=None):
        self.bot, self.root = bot, root
        self.rng = rng or random.Random()
        self.opted_out = set()
        self.heard = {}
        self.left = {}
        self.deleted = OrderedDict()
        self.webhooks = {}
        self.filter_wait = FILTER_WAIT

    async def cog_load(self):
        self.opted_out = await asyncio.to_thread(load, self.root)

    def settings(self, guild_id):
        return self.bot.community.config(guild_id).get(FEATURE, {})

    def listening(self, channel):
        return (isinstance(channel, discord.TextChannel) and not channel.is_nsfw()
                and self.bot.community.enabled(channel.guild.id, FEATURE)
                and str(channel.id) in self.settings(channel.guild.id).get("channels", {}))

    async def change(self, guild_id, update):
        def commit(current):
            current = current or {}
            settings = current.setdefault(FEATURE, {})
            settings.setdefault("channels", {})
            update(settings)
            return current

        await asyncio.to_thread(self.bot.community.state.mutate, guild_id, commit)

    def forget(self, member_id):
        for channel_id, heard in self.heard.items():
            self.heard[channel_id] = deque((row for row in heard if row[1] != member_id), maxlen=KEPT)

    def forget_message(self, channel_id, message_ids):
        heard = self.heard.get(channel_id)
        if heard is None:
            return
        for message_id in message_ids:
            self.deleted[message_id] = None
            while len(self.deleted) > 1000:
                self.deleted.popitem(last=False)
        self.heard[channel_id] = deque((row for row in heard if row[0] not in message_ids), maxlen=KEPT)

    def forget_channel(self, channel_id):
        for held in (self.heard, self.left, self.webhooks):
            held.pop(channel_id, None)

    def acceptable(self, guild_id, text):
        from security.badwords import find_match

        words = self.bot.get_cog("BadWords")
        return not has_slur(text) and not LINKED.search(text) and (
            words is None or find_match(words.config(guild_id), text) is None)

    @commands.Cog.listener()
    async def on_message(self, message):
        channel = message.channel
        if (message.guild is None or message.author.bot or message.webhook_id or not message.content
                or message.type not in (discord.MessageType.default, discord.MessageType.reply)
                or not self.listening(channel)):
            return
        prefixes = await self.bot.get_prefix(message)
        if message.content.startswith(prefixes if isinstance(prefixes, str) else tuple(prefixes)):
            return
        heard = self.heard.setdefault(channel.id, deque(maxlen=KEPT))
        await asyncio.sleep(self.filter_wait)
        if message.id in self.deleted or not self.listening(channel):
            return
        words = () if message.author.id in self.opted_out else learnable(message.content)
        if words and self.acceptable(message.guild.id, " ".join(words)):
            heard = self.heard.setdefault(channel.id, heard)
            heard.append((message.id, message.author.id, time.monotonic(), words))
        left = self.left.get(channel.id, self.rng.randint(*EVERY)) - 1
        self.left[channel.id] = left if left > 0 else self.rng.randint(*EVERY)
        if left <= 0:
            await self.speak(channel)

    async def speak(self, channel):
        oldest = time.monotonic() - KEPT_FOR
        heard = self.heard[channel.id] = deque(
            (row for row in self.heard.get(channel.id, ()) if row[2] >= oldest), maxlen=KEPT)
        if len(heard) < ENOUGH:
            return
        text = compose([row[3] for row in heard], self.rng, lambda said: self.acceptable(channel.guild.id, said))
        if text is None:
            return
        text = discord.utils.escape_markdown(text)[:2000]
        options = {"allowed_mentions": discord.AllowedMentions.none(), "suppress_embeds": True}
        try:
            if not self.settings(channel.guild.id).get("webhook"):
                if channel.permissions_for(channel.guild.me).send_messages:
                    await channel.send(text, **options)
                return
            try:
                await (await self.webhook_for(channel)).send(text, **options)
            except discord.NotFound:
                self.webhooks.pop(channel.id, None)
                await (await self.webhook_for(channel)).send(text, **options)
        except discord.HTTPException:
            log.info("Nonsense couldn't be posted.")

    async def webhook_for(self, channel):
        webhook = self.webhooks.get(channel.id)
        if webhook is None:
            saved = self.settings(channel.guild.id).get("channels", {}).get(str(channel.id))
            webhook = next((hook for hook in await channel.webhooks() if hook.id == saved and hook.token), None)
            if webhook is None:
                avatar = await asyncio.to_thread(picture)
                webhook = await channel.create_webhook(name=NAME, avatar=avatar, reason="Nonsense")
                await self.change(channel.guild.id, lambda settings: settings["channels"].update(
                    {str(channel.id): webhook.id}))
            self.webhooks[channel.id] = webhook
        return webhook

    async def make_webhook(self, channel):
        try:
            await self.webhook_for(channel)
        except discord.HTTPException:
            raise UsageError(f"Discord wouldn't make a webhook in {channel.mention}. "
                             "Check Manage Webhooks, and that the channel has fewer than 15 webhooks.") from None

    async def remove_webhook(self, channel):
        saved = self.settings(channel.guild.id).get("channels", {}).get(str(channel.id))
        self.webhooks.pop(channel.id, None)
        if saved:
            try:
                for hook in await channel.webhooks():
                    if hook.id == saved:
                        await hook.delete(reason="Nonsense no longer uses it")
            except discord.HTTPException:
                pass

    @staticmethod
    def check_channel(channel, webhook):
        if channel.is_nsfw():
            raise UsageError("Nonsense doesn't work in age-restricted channels.")
        mine = channel.permissions_for(channel.guild.me)
        if not (mine.view_channel and mine.send_messages):
            raise UsageError(f"Actualic can't talk in {channel.mention}.")
        if webhook and not mine.manage_webhooks:
            raise UsageError(f"Actualic needs Manage Webhooks in {channel.mention}.")

    @commands.group(name="nonsense", invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def nonsense(self, ctx, *, choice: str = ""):
        """Actualic joins in with nonsense made from the chat's own words. See where it's on."""
        settings, p = self.settings(ctx.guild.id), ctx.clean_prefix
        if choice:
            raise UsageError(f"Use `{p}nonsense add #channel`, `{p}nonsense remove #channel`, `{p}nonsense webhook on` or `off`, "
                             f"or `{p}nonsense off` to stop it.")
        on = self.bot.community.enabled(ctx.guild.id, FEATURE)
        channels = [channel.mention for channel in map(ctx.guild.get_channel, map(int, settings.get("channels", {})))
                    if channel is not None and channel.permissions_for(ctx.author).view_channel]
        state = ("Off. The server owner can turn it on with "
                 f"`{p}modules nonsense on`." if not on else " ".join(channels) or f"Pick a channel with `{p}nonsense add #channel`.")
        embed = card("🤪 Nonsense", "Every 3 to 6 messages, something nobody said, made from words people did.", colour=theme.COMMUNITY)
        field(embed, "Where", state, inline=False)
        if on:
            field(embed, "Speaks as", "A webhook" if settings.get("webhook") else "Actualic")
        out = ctx.author.id in self.opted_out
        field(embed, "Your messages", f"Not used. Change it with `{p}nonsense optin`." if out else
              f"Used in those channels, kept in memory for up to a day and never saved. Stop with `{p}nonsense optout`.",
              inline=False)
        if channels and has_permission(ctx.author, "manage_guild"):
            field(embed, "Staff", f"`{p}nonsense off` stops it everywhere. `{p}nonsense webhook on` or `off` changes who it speaks as.",
                  inline=False)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @nonsense.command(name="add")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def add(self, ctx, channel: TextChannelReference):
        """Let Actualic learn from a channel and talk nonsense in it."""
        settings = self.settings(ctx.guild.id)
        if not channel.permissions_for(ctx.author).view_channel:
            raise UsageError("Choose a channel you can see.")
        if not self.bot.community.enabled(ctx.guild.id, FEATURE):
            raise UsageError(f"Nonsense is off here. The server owner can use `{ctx.clean_prefix}modules nonsense on`.")
        self.check_channel(channel, settings.get("webhook"))

        def update(current):
            if str(channel.id) not in current["channels"] and len(current["channels"]) >= CHANNELS:
                raise UsageError(f"Nonsense can be in up to {CHANNELS} channels. Remove one first.")
            current["channels"].setdefault(str(channel.id), 0)

        await self.change(ctx.guild.id, update)
        if settings.get("webhook"):
            await self.make_webhook(channel)
        await ctx.send(embed=card(None, f"🤪 Listening in {channel.mention}. It starts talking after {ENOUGH} messages.\n"
                                  f"-# Anyone can use `{ctx.clean_prefix}nonsense optout`.", colour=theme.SUCCESS))

    @nonsense.command(name="remove")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def remove(self, ctx, channel: TextChannelReference):
        """Stop the nonsense in a channel and forget what it learned there."""
        if str(channel.id) not in self.settings(ctx.guild.id).get("channels", {}):
            raise UsageError(f"Nonsense isn't on in {channel.mention}.")
        await self.remove_webhook(channel)
        await self.change(ctx.guild.id, lambda current: current["channels"].pop(str(channel.id), None))
        self.forget_channel(channel.id)
        await ctx.send(embed=card(None, f"No more nonsense in {channel.mention}. What it learned there is gone.",
                                  colour=theme.SUCCESS))

    @nonsense.command(name="off", aliases=["stop"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def off(self, ctx):
        """Stop the nonsense in every channel here and forget what it learned."""
        saved = [int(channel_id) for channel_id in self.settings(ctx.guild.id).get("channels", {})]
        for channel in map(ctx.guild.get_channel, saved):
            if channel is not None:
                await self.remove_webhook(channel)
        await self.change(ctx.guild.id, lambda current: current["channels"].clear())
        for channel_id in saved:
            self.forget_channel(channel_id)
        text = (f"Nonsense is off, and what it learned is gone. `{ctx.clean_prefix}nonsense add #channel` starts it again."
                if saved else "Nonsense isn't on in any channel.")
        await ctx.send(embed=card(None, text, colour=theme.SUCCESS if saved else theme.NEUTRAL))

    @nonsense.command(name="webhook", aliases=["integration"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def webhook(self, ctx, mode: str):
        """Speak as a webhook called noob instead of as Actualic."""
        mode = mode.casefold()
        if mode not in {"on", "off"}:
            raise UsageError(f"Use `{ctx.clean_prefix}nonsense webhook on` or `off`.")
        channels = [channel for channel in map(ctx.guild.get_channel, map(int, self.settings(ctx.guild.id).get("channels", {})))
                    if channel is not None]
        if mode == "on":
            for channel in channels:
                self.check_channel(channel, True)
                await self.make_webhook(channel)
        else:
            for channel in channels:
                await self.remove_webhook(channel)
        await self.change(ctx.guild.id, lambda current: current.update(webhook=mode == "on"))
        text = (f"It now talks as **{NAME}**. Change its name or picture in Server Settings > Integrations."
                if mode == "on" and channels else
                f"It'll talk as **{NAME}** once you pick a channel with `{ctx.clean_prefix}nonsense add #channel`."
                if mode == "on" else "It now talks as Actualic.")
        await ctx.send(embed=card(None, text, colour=theme.SUCCESS))

    async def choose(self, ctx, out):
        await asyncio.to_thread(save, self.root, ctx.author.id, out)
        if out:
            self.opted_out.add(ctx.author.id)
            self.forget(ctx.author.id)
        else:
            self.opted_out.discard(ctx.author.id)
        text = ("Your messages won't be used for nonsense in any server, and what it had from you is gone." if out
                else "Your messages can be used for nonsense again.")
        await ctx.send(embed=card(None, text, colour=theme.SUCCESS))

    @nonsense.command(name="optout")
    async def optout(self, ctx):
        """Keep your messages out of the nonsense, in every server."""
        await self.choose(ctx, True)

    @nonsense.command(name="optin")
    async def optin(self, ctx):
        """Let your messages be used for nonsense again."""
        await self.choose(ctx, False)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        self.forget_message(payload.channel_id, {payload.message_id})

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        self.forget_message(payload.channel_id, set(payload.message_ids))

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        if "content" in payload.data:
            self.forget_message(payload.channel_id, {payload.message_id})

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        self.forget_channel(channel.id)
        if str(channel.id) in self.settings(channel.guild.id).get("channels", {}):
            await self.change(channel.guild.id, lambda current: current["channels"].pop(str(channel.id), None))

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        for channel in guild.channels:
            self.forget_channel(channel.id)


MODULE = Module(
    name="nonsense",
    title="Nonsense",
    summary="Says something daft every few messages, made from the chat's own words.",
    category="Fun",
    cogs=(lambda ctx: Nonsense(ctx.bot, ctx.runtime),),
    background=True,
    optional=True,
    files=("community/nonsense.py",),
    configurable=False,
)
