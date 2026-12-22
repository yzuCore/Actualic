"""Sticky messages: one message per channel that stays at the bottom, and comes back if it's deleted."""

import asyncio
import logging
from collections import deque
from weakref import WeakValueDictionary

import discord
from discord.ext import commands
from core.command_input import TextChannelReference
from core.command_ui import UsageError, card, clipped, field
from core.theme import COMMUNITY, SUCCESS

log = logging.getLogger(__name__)
QUIET = 5  # Seconds without a new message before it moves down.
LONGEST = 30  # In a channel that never goes quiet.


class StickyMessages:
    def __init__(self, community):
        self.state = community.state
        self.records = {
            int(channel): dict(value, guild_id=int(guild))
            for guild, config in self.state.data.items()
            for channel, value in config.get("sticky", {}).items()
        }
        self.locks = WeakValueDictionary()
        self.latest, self.waiting, self.tasks = {}, set(), set()
        self.removed = deque(maxlen=500)  # Copies Actualic took away itself, which event logs leave out.

    def lock(self, channel_id):
        return self.locks.setdefault(channel_id, asyncio.Lock())

    async def save(self, guild_id, channel_id, value):
        def update(current):
            current = current or {}
            sticky = current.setdefault("sticky", {})
            if value is None:
                sticky.pop(str(channel_id), None)
            else:
                sticky[str(channel_id)] = value
            return current

        await asyncio.to_thread(self.state.mutate, guild_id, update)
        if value is None:
            self.records.pop(channel_id, None)
        else:
            self.records[channel_id] = dict(value, guild_id=guild_id)

    async def delete_previous(self, channel, entry):
        self.removed.append(entry["message_id"])
        try:
            await channel.get_partial_message(entry["message_id"]).delete()
        except discord.NotFound:
            pass

    async def post(self, channel, guild_id, message, *, silent=True):
        """Send it, then save it, then take the old copy away, so a failure never loses the message."""
        previous = self.records.get(channel.id)
        sent = await channel.send(message, allowed_mentions=discord.AllowedMentions.none(), silent=silent)
        try:
            await self.save(guild_id, channel.id, dict(message=message, message_id=sent.id))
        except Exception:
            await self.delete_previous(channel, {"message_id": sent.id})
            raise
        return previous

    async def replace(self, channel, message):
        async with self.lock(channel.id):
            previous = await self.post(channel, channel.guild.id, message, silent=False)
            if previous is not None:
                await self.delete_previous(channel, previous)

    async def clear(self, channel):
        async with self.lock(channel.id):
            entry = self.records.get(channel.id)
            if entry is None:
                raise UsageError("No sticky message was found for this channel.")
            await self.delete_previous(channel, entry)
            await self.save(channel.guild.id, channel.id, None)

    async def repost(self, channel, message_id):
        """Someone deleted it, so put it back."""
        if channel.id not in self.records:
            return
        async with self.lock(channel.id):
            entry = self.records.get(channel.id)
            if entry is None or entry["message_id"] != message_id:
                return
            await self.post(channel, entry["guild_id"], entry["message"])

    async def move(self, channel):
        """Bring it back to the bottom, unless it's there already."""
        async with self.lock(channel.id):
            entry = self.records.get(channel.id)
            if entry is None or channel.last_message_id == entry["message_id"]:
                return
            allowed = channel.permissions_for(channel.guild.me)
            if not (allowed.view_channel and allowed.send_messages):
                return
            await self.post(channel, entry["guild_id"], entry["message"])
            await self.delete_previous(channel, entry)

    def covered(self, channel):
        """A new message was posted under it. Wait for a lull, so a conversation doesn't move it every time."""
        now = asyncio.get_running_loop().time()
        self.latest[channel.id] = now
        if channel.id not in self.waiting:
            self.waiting.add(channel.id)
            task = asyncio.create_task(self.settle(channel, now))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def settle(self, channel, started):
        clock = asyncio.get_running_loop().time
        try:
            while (left := min(self.latest[channel.id] + QUIET, started + LONGEST) - clock()) > 0:
                await asyncio.sleep(left)
        finally:
            # Before moving: a message sent meanwhile has to start a new wait.
            self.waiting.discard(channel.id)
            self.latest.pop(channel.id, None)
        try:
            await self.move(channel)
        except (discord.HTTPException, OSError) as error:
            log.warning("A sticky message couldn't be moved (%s).", type(error).__name__)


def preview(message):
    return clipped("\n".join("> " + line for line in message.splitlines()), 1000)


def install(bot):
    sticky = StickyMessages(bot.community)

    @bot.group(
        case_insensitive=True,
        name="stickymessage",
        aliases=["stickymessages"],
        invoke_without_command=True,
        help="Manage sticky messages.",
    )
    @commands.guild_only()
    async def stickymessage(ctx):
        prefix = ctx.clean_prefix
        # Only channels this member can read: the list would give away the others.
        channels = [
            channel.mention
            for channel_id, entry in sticky.records.items()
            if entry["guild_id"] == ctx.guild.id
            and (channel := ctx.guild.get_channel(channel_id)) is not None
            and channel.permissions_for(ctx.author).view_channel
        ]
        embed = card(
            "Sticky messages",
            "Keeps one message at the bottom of a channel, so people always see it.",
            colour=COMMUNITY,
        )
        more = f" and {len(channels) - 20} more" if len(channels) > 20 else ""
        field(embed, "Channels with one", " ".join(channels[:20]) + more if channels else "None yet.", inline=False)
        field(embed, "Add or change one", f"`{prefix}stickymessage set #channel Your message`", inline=False)
        field(embed, "Remove one", f"`{prefix}stickymessage clear #channel`", inline=False)
        await ctx.send(embed=embed)

    def destination(ctx, channel):
        channel = channel or ctx.channel
        if (
            not isinstance(channel, discord.TextChannel)
            or channel.guild != ctx.guild
            or not channel.permissions_for(ctx.author).manage_messages
        ):
            raise UsageError("Choose a text channel where you have Manage Messages.")
        return channel

    @stickymessage.command(name="set", help="Set a sticky message in a channel.")
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def set_sticky(ctx, channel: TextChannelReference = None, *, message: str):
        channel = destination(ctx, channel)
        if not 1 <= len(message) <= 2000:
            raise UsageError("Sticky messages must contain 1–2,000 characters.")
        await sticky.replace(channel, message)
        embed = card(
            "Sticky message set",
            f"It stays at the bottom of {channel.mention}. It moves down when the chat goes quiet for "
            f"{QUIET} seconds, or every {LONGEST} seconds if it doesn't.",
            colour=SUCCESS,
        )
        field(embed, "Message", preview(message), inline=False)
        embed.set_footer(text=f"Remove it with {ctx.clean_prefix}stickymessage clear")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @stickymessage.command(name="clear", help="Clear a sticky message in a channel.")
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def clear_sticky(ctx, channel: TextChannelReference = None):
        channel = destination(ctx, channel)
        await sticky.clear(channel)
        await ctx.send(embed=card(
            "Sticky message removed", f"{channel.mention} no longer has one.", colour=SUCCESS))

    async def raw_delete(payload):
        if payload.cached_message is None and payload.channel_id in sticky.records:
            channel = bot.get_channel(payload.channel_id)
            if isinstance(channel, discord.TextChannel):
                await sticky.repost(channel, payload.message_id)

    async def posted(message):
        # Other bots are ignored: two sticky bots in one channel would chase each other for ever.
        if message.channel.id not in sticky.records or (message.author.bot and message.author != bot.user):
            return
        if message.id != sticky.records[message.channel.id]["message_id"]:
            sticky.covered(message.channel)

    async def channel_deleted(channel):
        async with sticky.lock(channel.id):
            if channel.id in sticky.records:
                await sticky.save(channel.guild.id, channel.id, None)

    bot.add_listener(posted, "on_message")
    bot.add_listener(raw_delete, "on_raw_message_delete")
    bot.add_listener(channel_deleted, "on_guild_channel_delete")
    bot.sticky_service = sticky
    return sticky
