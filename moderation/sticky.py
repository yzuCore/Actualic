import asyncio
import logging
from collections import deque
from weakref import WeakValueDictionary

import discord
from discord.ext import commands
from core import own_presses
from core.command_input import TextChannelReference
from core.command_ui import UsageError, card, clipped
from core.theme import COMMUNITY, SUCCESS

log = logging.getLogger(__name__)
QUIET = 5
LONGEST = 30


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
        self.removed = deque(maxlen=500)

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
        if channel.id not in self.records:
            return
        async with self.lock(channel.id):
            entry = self.records.get(channel.id)
            if entry is None or entry["message_id"] != message_id:
                return
            await self.post(channel, entry["guild_id"], entry["message"])

    async def move(self, channel):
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
        channels = [
            channel.mention
            for channel_id, entry in sticky.records.items()
            if entry["guild_id"] == ctx.guild.id
            and (channel := ctx.guild.get_channel(channel_id)) is not None
            and channel.permissions_for(ctx.author).view_channel
        ]
        more = f" and {len(channels) - 20} more" if len(channels) > 20 else ""
        await ctx.send(embed=card(
            "Sticky messages",
            (" ".join(channels[:20]) + more if channels else "None yet.")
            + f"\n\n`{prefix}stickymessage set #channel Your message`\n`{prefix}stickymessage clear #channel`",
            colour=COMMUNITY,
        ))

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
        await ctx.send(embed=card(None, f"📌 Sticky message set in {channel.mention}.\n{preview(message)}", colour=SUCCESS),
                       allowed_mentions=discord.AllowedMentions.none())

    @stickymessage.command(name="clear", help="Clear a sticky message in a channel.")
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def clear_sticky(ctx, channel: TextChannelReference = None):
        channel = destination(ctx, channel)
        await sticky.clear(channel)
        await ctx.send(embed=card(None, f"Sticky message removed from {channel.mention}.", colour=SUCCESS))

    async def raw_delete(payload):
        if payload.cached_message is None and payload.channel_id in sticky.records:
            channel = bot.get_channel(payload.channel_id)
            if isinstance(channel, discord.TextChannel):
                await put_back(channel, payload.message_id)

    async def bulk_delete(payload):
        entry = sticky.records.get(payload.channel_id)
        if entry is None or entry["message_id"] not in payload.message_ids:
            return
        channel = bot.get_channel(payload.channel_id)
        if isinstance(channel, discord.TextChannel):
            await put_back(channel, entry["message_id"])

    async def put_back(channel, message_id):
        try:
            await sticky.repost(channel, message_id)
        except (discord.HTTPException, OSError) as error:
            log.warning("A deleted sticky message couldn't be put back (%s).", type(error).__name__)

    async def posted(message):
        if message.channel.id not in sticky.records or (message.author.bot and message.author != bot.user):
            return
        if message.author == bot.user and message.content.startswith(own_presses.PREFIX):
            return
        if message.id != sticky.records[message.channel.id]["message_id"]:
            sticky.covered(message.channel)

    async def channel_deleted(channel):
        async with sticky.lock(channel.id):
            if channel.id in sticky.records:
                await sticky.save(channel.guild.id, channel.id, None)

    bot.add_listener(posted, "on_message")
    bot.add_listener(raw_delete, "on_raw_message_delete")
    bot.add_listener(bulk_delete, "on_raw_bulk_message_delete")
    bot.add_listener(channel_deleted, "on_guild_channel_delete")
    bot.sticky_service = sticky
    return sticky
