import asyncio
import logging
import re
import time
import unicodedata
from collections import OrderedDict
from types import SimpleNamespace

import discord
from discord.ext import commands

from community.slurs import has_slur
from core import theme
from core.command_input import TextChannelReference
from core.command_ui import BriefUsageError, UsageError, card, field, no_pings
from core.modules import Module
from security.action_notices import LINKED
from security.badwords import find_match, normalise
from security.invite_links import HIDDEN, codes

log = logging.getLogger(__name__)
FEATURE = "calls"
RINGING, QUIET, LONGEST = 120, 300, 3600
CHECK_EVERY = 10
WORDS, WORD_LENGTH = 100, 60
AVOIDED = 200
TEXT, NAME = 1500, 32
WAITING = 10
KEPT = 1000
KEEP_HERE = "//"
MARKS = re.compile(r"[*_~`|\\]")
BLOCK_STYLE = re.compile(r"(?m)^(\s*)(#|-#|>)")


def plain(text):
    return MARKS.sub("", HIDDEN.sub("", unicodedata.normalize("NFKC", text)))


def blocked(words, text):
    whole = normalise(plain(text))
    joined = whole.replace(" ", "")
    for word in map(plain, words):
        if re.fullmatch(r"[\w ]+", word):
            if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", whole):
                return True
        elif word.replace(" ", "") in joined:
            return True
    return False


class Line:
    def __init__(self, channel):
        self.channel, self.guild = channel, channel.guild
        self.other, self.worker = None, None
        self.began = self.heard = time.monotonic()
        self.queue = asyncio.Queue(maxsize=WAITING)
        self.reacted = 0.0


class Calls(commands.Cog, name="Calls"):
    def __init__(self, bot):
        self.bot = bot
        self.lines = {}
        self.last = {}
        self.passed = OrderedDict()
        self.gone = OrderedDict()
        self.watcher = None

    async def cog_unload(self):
        for line in self.lines.values():
            if line.worker:
                line.worker.cancel()
        if self.watcher:
            self.watcher.cancel()

    def settings(self, guild_id):
        return self.bot.community.config(guild_id).get(FEATURE, {})

    async def change(self, guild_id, update):
        def commit(current):
            current = current or {}
            update(current.setdefault(FEATURE, {}))
            return current

        await asyncio.to_thread(self.bot.community.state.mutate, guild_id, commit)

    def refused(self, line, text):
        seen, guilds = plain(text), (line.guild.id, line.other.guild.id)
        if has_slur(seen):
            return True
        invites = codes(SimpleNamespace(content=seen))
        linked = invites or LINKED.search(seen)
        filters = self.bot.get_cog("BadWords")
        for guild_id in guilds:
            settings = self.settings(guild_id)
            if (linked and not settings.get("links") or blocked(settings.get("words", ()), text)
                    or invites and self.bot.community.enabled(guild_id, "invitelinks")
                    or filters and find_match(filters.config(guild_id), seen)):
                return True
        return False

    def written(self, line, message):
        said = (message.clean_content or "").strip()
        if not said or self.refused(line, said):
            return None
        name = " ".join(message.author.display_name.split())[:NAME]
        if not name or self.refused(line, name):
            name = "Someone"
        said = said[:TEXT] + ("…" if len(said) > TEXT else "")
        said = BLOCK_STYLE.sub(r"\1\\\2", said.replace("](", "] ("))
        return no_pings(f"📞 **{discord.utils.escape_markdown(name)}**: {said}")

    async def is_command(self, message):
        prefixes = await self.bot.get_prefix(message)
        for prefix in [prefixes] if isinstance(prefixes, str) else prefixes:
            if message.content.startswith(prefix) and message.content[len(prefix):].lstrip()[:1].isalnum():
                return True
        return False

    def hear(self, message):
        line = self.lines.get(message.guild.id) if message.guild else None
        if (line is None or line.other is None or message.channel.id != line.channel.id or message.webhook_id
                or message.type not in (discord.MessageType.default, discord.MessageType.reply)
                or message.content.startswith(KEEP_HERE)):
            return
        try:
            line.queue.put_nowait(message)
        except asyncio.QueueFull:
            pass

    async def carry(self, line):
        while True:
            message = await line.queue.get()
            if await self.is_command(message):
                continue
            if not self.allowed(line) or not self.allowed(line.other):
                await self.end(line, "The call ended because calls were turned off or moved.")
                return
            text = None if message.id in self.gone else self.written(line, message)
            if text is None:
                await self.mark(line, message)
                continue
            line.heard = line.other.heard = time.monotonic()
            try:
                copy = await line.other.channel.send(text, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True)
            except discord.HTTPException:
                await self.end(line, "The call dropped.")
                return
            self.remember(self.passed, message.id, copy)
            if message.id in self.gone:
                await self.take_back(message.id)

    async def mark(self, line, message):
        now = time.monotonic()
        if message.id in self.gone or now - line.reacted < 3:
            return
        line.reacted = now
        try:
            await message.add_reaction("🚫")
        except discord.HTTPException:
            pass

    @staticmethod
    def remember(kept, key, value):
        kept[key] = value
        while len(kept) > KEPT:
            kept.popitem(last=False)

    async def take_back(self, message_id):
        copy = self.passed.pop(message_id, None)
        if copy is None:
            return
        try:
            await copy.delete()
        except discord.HTTPException:
            log.info("A passed-on message couldn't be deleted.")

    async def deleted(self, guild_id, message_ids):
        for message_id in message_ids:
            if guild_id in self.lines:
                self.remember(self.gone, message_id, True)
            await self.take_back(message_id)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        await self.deleted(payload.guild_id, (payload.message_id,))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        await self.deleted(payload.guild_id, payload.message_ids)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.last.pop(guild.id, None)
        if line := self.lines.get(guild.id):
            await self.end(line, "The call dropped.")

    def allowed(self, line):
        channel = line.channel
        return (self.bot.community.enabled(line.guild.id, FEATURE) and not channel.is_nsfw()
                and self.settings(line.guild.id).get("channel") == channel.id)

    def match(self, line):
        mine = self.settings(line.guild.id).get("avoid", ())
        waiting = [other for other in self.lines.values() if other is not line and other.other is None and self.allowed(other)
                   and other.guild.id not in mine and line.guild.id not in self.settings(other.guild.id).get("avoid", ())]
        return min(waiting, key=lambda other: (other.guild.id == self.last.get(line.guild.id), other.began), default=None)

    async def tell(self, line, text, colour=theme.COMMUNITY):
        try:
            await line.channel.send(embed=card(None, text, colour=colour))
        except discord.HTTPException:
            log.info("A call's notice couldn't be posted.")

    async def dial(self, channel, prefix):
        line = Line(channel)
        other = self.match(line)
        self.lines[channel.guild.id] = line
        if self.watcher is None or self.watcher.done():
            self.watcher = asyncio.create_task(self.watch())
        if other is None:
            await self.tell(line, f"📞 Ringing… I'll wait two minutes for someone to pick up.\n-# `{prefix}hangup` stops it.")
            return
        line.other, other.other = other, line
        for side in (line, other):
            side.began = side.heard = time.monotonic()
            self.last[side.guild.id] = side.other.guild.id
            side.worker = asyncio.create_task(self.carry(side))
        for side in (line, other):
            p = self.bot.community.guild_prefix(side.guild.id)
            await self.tell(side, "📞 **Someone picked up!** Say hi.\n"
                            "-# Everything typed here goes to another server with your name on it. "
                            f"Start a message with `{KEEP_HERE}` to keep it here. `{p}hangup` ends the call.", theme.SUCCESS)

    async def end(self, line, mine, theirs=None):
        sides = [side for side in (line, line.other) if side is not None and self.lines.get(side.guild.id) is side]
        for side in sides:
            del self.lines[side.guild.id]
        current = asyncio.current_task()
        for side in sides:
            if side.worker and side.worker is not current:
                side.worker.cancel()
        for side in sides:
            await self.tell(side, f"📞 {mine if side is line else theirs or mine}")

    async def watch(self):
        while self.lines:
            await asyncio.sleep(CHECK_EVERY)
            await self.tidy(time.monotonic())

    async def tidy(self, now):
        for line in list(self.lines.values()):
            if self.lines.get(line.guild.id) is not line:
                continue
            if not self.allowed(line):
                await self.end(line, "The call ended because calls were turned off or moved.", "They hung up.")
            elif line.other is None:
                if now - line.began >= RINGING:
                    await self.end(line, "Nobody picked up. Try again later.")
            elif now - line.heard >= QUIET:
                await self.end(line, "It went quiet, so I hung up.")
            elif now - line.began >= LONGEST:
                await self.end(line, "That's an hour, so I hung up. Call again if you like.")

    def check(self, ctx):
        p, wanted = ctx.clean_prefix, self.settings(ctx.guild.id).get("channel")
        if not self.bot.community.enabled(ctx.guild.id, FEATURE):
            raise BriefUsageError(f"Calls are off here. The server owner can use `{p}modules calls on`.")
        if ctx.guild.get_channel(wanted or 0) is None:
            raise BriefUsageError(f"There's no channel for calls yet. An admin can choose one with `{p}call channel #phone`.")
        if ctx.channel.id != wanted:
            raise BriefUsageError(f"Calls happen in <#{wanted}>.")
        if ctx.channel.is_nsfw():
            raise BriefUsageError("Calls don't work in age-restricted channels.")

    def current(self, ctx):
        line = self.lines.get(ctx.guild.id)
        if line is None or line.channel.id != ctx.channel.id:
            raise BriefUsageError(f"There's no call here. Start one with `{ctx.clean_prefix}call`.")
        return line

    @commands.group(name="call", aliases=["userphone"], invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.cooldown(3, 30, commands.BucketType.guild)
    async def call(self, ctx):
        """Call another server and talk to whoever picks up."""
        self.check(ctx)
        if ctx.guild.id in self.lines:
            raise BriefUsageError(f"You're already on the phone. `{ctx.clean_prefix}hangup` ends it.")
        await self.dial(ctx.channel, ctx.clean_prefix)

    @call.command(name="next", aliases=["skip"])
    @commands.guild_only()
    @commands.cooldown(3, 30, commands.BucketType.guild)
    async def next_call(self, ctx):
        """Hang up and call someone else."""
        line = self.current(ctx)
        self.check(ctx)
        if line.other is None:
            raise BriefUsageError("It's still ringing. Give it a moment.")
        await self.end(line, "Hung up. Finding someone else.", "They hung up.")
        if ctx.guild.id not in self.lines:
            await self.dial(ctx.channel, ctx.clean_prefix)

    @commands.command(name="hangup")
    @commands.guild_only()
    async def hangup(self, ctx):
        """End the call, or stop ringing."""
        line = self.current(ctx)
        await self.end(line, "Hung up." if line.other else "Stopped ringing.", "They hung up.")

    @call.command(name="report")
    @commands.guild_only()
    @commands.cooldown(2, 60, commands.BucketType.member)
    async def report(self, ctx, *, reason: str = ""):
        """Hang up and tell this server's staff about the call."""
        line = self.current(ctx)
        if line.other is None:
            raise BriefUsageError("Nobody has picked up yet.")
        await self.end(line, "Hung up.", "They hung up.")
        p = ctx.clean_prefix
        if self.bot.protection.staff_channel(ctx.guild) is None:
            await ctx.send(embed=card(None, "This server has no staff alert channel, so please tell an admin. "
                                      f"`{p}call avoid` stops that server from being connected again.", colour=theme.NEUTRAL))
            return
        why = f"\n> {no_pings(' '.join(reason.split()))[:300]}" if reason.strip() else ""
        await self.bot.protection.alert(
            ctx.guild, "Call reported", f"{ctx.author.mention} reported a call in {ctx.channel.mention}. What was said is still "
            f"there.{why}\nAn admin can use `{p}call avoid` before the next call to never be connected to that server again.",
            key=("call-report", ctx.author.id), incident_context={"target": ctx.author.id})
        await ctx.send(embed=card(None, "Thanks. Staff have been told.", colour=theme.SUCCESS))

    @call.command(name="settings")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def show_settings(self, ctx):
        """See the channel, blocked words and links setting for calls."""
        settings, p = self.settings(ctx.guild.id), ctx.clean_prefix
        on = self.bot.community.enabled(ctx.guild.id, FEATURE)
        embed = card("📞 Calls", "Talk to people in another server." if on else
                     f"Off. The server owner can turn them on with `{p}modules calls on`.", colour=theme.COMMUNITY if on else theme.NEUTRAL)
        channel = settings.get("channel")
        field(embed, "Channel", f"<#{channel}>" if channel else f"None yet. `{p}call channel #phone`")
        field(embed, "Links", "Sent if both servers allow them" if settings.get("links") else "Not sent")
        words = settings.get("words", ())
        shown = " ".join(f"||`{word}`||" for word in words[:15]) + (f" and {len(words) - 15} more" if len(words) > 15 else "")
        field(embed, "Blocked words", shown or f"None yet. `{p}call block .gg/example`", inline=False)
        avoided = len(settings.get("avoid", ()))
        field(embed, "Avoided servers", f"{avoided}. `{p}call avoid clear` forgets them." if avoided else
              f"None. `{p}call avoid` adds the last one you talked to.", inline=False)
        embed.set_footer(text="Slurs and this server's own filters always apply, in both directions.")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @call.command(name="channel")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def set_channel(self, ctx, channel: TextChannelReference):
        """Choose the one channel calls happen in."""
        mine = channel.permissions_for(ctx.guild.me)
        if channel.is_nsfw():
            raise UsageError("Calls don't work in age-restricted channels.")
        if not (mine.view_channel and mine.send_messages and mine.embed_links):
            raise UsageError(f"Actualic needs View Channel, Send Messages and Embed Links in {channel.mention}.")
        await self.change(ctx.guild.id, lambda current: current.update(channel=channel.id))
        off = "" if self.bot.community.enabled(ctx.guild.id, FEATURE) else (
            f"\n-# Calls are still off. The server owner can use `{ctx.clean_prefix}modules calls on`.")
        await ctx.send(embed=card(None, f"📞 Calls happen in {channel.mention} now. During one, everything typed there goes to "
                                  f"another server.{off}", colour=theme.SUCCESS))

    @call.command(name="block")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def block(self, ctx, *, word: str):
        """Stop messages with a word, phrase or link, in both directions."""
        word = normalise(HIDDEN.sub("", word))
        if not MARKS.sub("", word).strip() or len(word) > WORD_LENGTH:
            raise UsageError(f"Enter a word, phrase or link of up to {WORD_LENGTH} characters.")

        def update(current):
            words = current.setdefault("words", [])
            if word in words:
                raise UsageError("That's already blocked.")
            if len(words) >= WORDS:
                raise UsageError(f"You can block up to {WORDS}. Remove one first.")
            words.append(word)

        await self.change(ctx.guild.id, update)
        await ctx.send(embed=card(None, "Blocked. Messages with that in won't be sent or received in calls.", colour=theme.SUCCESS))

    @call.command(name="unblock")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def unblock(self, ctx, *, word: str):
        """Allow a blocked word, phrase or link again."""
        word = normalise(HIDDEN.sub("", word))

        def update(current):
            if word not in current.get("words", ()):
                raise UsageError("That isn't blocked.")
            current["words"].remove(word)

        await self.change(ctx.guild.id, update)
        await ctx.send(embed=card(None, "Unblocked.", colour=theme.SUCCESS))

    @call.command(name="links")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def links(self, ctx, mode: str):
        """Choose whether links and invites can be sent in calls."""
        if mode.casefold() not in ("on", "off"):
            raise UsageError(f"Use `{ctx.clean_prefix}call links on` or `off`.")
        on = mode.casefold() == "on"
        await self.change(ctx.guild.id, lambda current: current.update(links=on))
        await ctx.send(embed=card(None, "Links and invites can be sent when the other server allows them too." if on else
                                  "Links and invites won't be sent or received.", colour=theme.SUCCESS))

    @call.command(name="avoid")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def avoid(self, ctx, choice: str = "last"):
        """Never be connected to the last server again, or clear the list."""
        if choice.casefold() == "clear":
            await self.change(ctx.guild.id, lambda current: current.pop("avoid", None))
            await ctx.send(embed=card(None, "Nobody is avoided now.", colour=theme.SUCCESS))
            return
        if choice.casefold() != "last":
            raise UsageError(f"Use `{ctx.clean_prefix}call avoid`, or `{ctx.clean_prefix}call avoid clear`.")
        other = self.last.get(ctx.guild.id)
        if other is None:
            raise BriefUsageError("There's no recent call to go by.")

        def update(current):
            avoided = current.setdefault("avoid", [])
            if other not in avoided:
                if len(avoided) >= AVOIDED:
                    raise UsageError(f"You can avoid up to {AVOIDED} servers.")
                avoided.append(other)

        await self.change(ctx.guild.id, update)
        line = self.lines.get(ctx.guild.id)
        if line and line.other and line.other.guild.id == other:
            await self.end(line, "Hung up.", "They hung up.")
        await ctx.send(embed=card(None, "You won't be connected to that server again.", colour=theme.SUCCESS))


MODULE = Module(
    name="calls",
    title="Calls",
    summary="Talk to people in another server.",
    category="Fun",
    cogs=(lambda ctx: Calls(ctx.bot),),
    files=("community/calls.py",),
    optional=True,
    configurable=False,
)
