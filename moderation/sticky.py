"""Persistent sticky messages and serialised message replacement."""

import asyncio
from weakref import WeakValueDictionary

import discord
from discord.ext import commands
from core.command_input import TextChannelReference
from core.command_ui import UsageError


class StickyMessages:
    def __init__(self, community):
        self.state = community.state
        self.records = {
            int(channel): dict(value, guild_id=int(guild))
            for guild, config in self.state.data.items()
            for channel, value in config.get("sticky", {}).items()
        }
        self.locks = WeakValueDictionary()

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

    async def delete_previous(self, channel):
        entry = self.records.get(channel.id)
        if entry is not None:
            try:
                await channel.get_partial_message(entry["message_id"]).delete()
            except discord.NotFound:
                pass

    async def replace(self, channel, message):
        async with self.lock(channel.id):
            await self.delete_previous(channel)
            sent = await channel.send(
                message, allowed_mentions=discord.AllowedMentions.none()
            )
            await self.save(
                channel.guild.id, channel.id, dict(message=message, message_id=sent.id)
            )

    async def clear(self, channel):
        async with self.lock(channel.id):
            if channel.id not in self.records:
                raise UsageError("No sticky message was found for this channel.")
            await self.delete_previous(channel)
            await self.save(channel.guild.id, channel.id, None)

    async def repost(self, channel, message_id):
        if channel.id not in self.records:
            return
        async with self.lock(channel.id):
            entry = self.records.get(channel.id)
            if entry is None or entry["message_id"] != message_id:
                return
            sent = await channel.send(
                entry["message"], allowed_mentions=discord.AllowedMentions.none()
            )
            await self.save(
                entry["guild_id"],
                channel.id,
                dict(message=entry["message"], message_id=sent.id),
            )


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
        await ctx.send(
            f"Use `{prefix}stickymessage set <channel> <message>` or `{prefix}stickymessage clear [channel]`."
        )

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
        await ctx.send(f"Sticky message set for {channel.mention}.")

    @stickymessage.command(name="clear", help="Clear a sticky message in a channel.")
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def clear_sticky(ctx, channel: TextChannelReference = None):
        channel = destination(ctx, channel)
        await sticky.clear(channel)
        await ctx.send(f"Sticky message cleared for {channel.mention}.")

    async def raw_delete(payload):
        if payload.cached_message is None and payload.channel_id in sticky.records:
            channel = bot.get_channel(payload.channel_id)
            if isinstance(channel, discord.TextChannel):
                await sticky.repost(channel, payload.message_id)

    async def channel_deleted(channel):
        async with sticky.lock(channel.id):
            if channel.id in sticky.records:
                await sticky.save(channel.guild.id, channel.id, None)

    bot.add_listener(raw_delete, "on_raw_message_delete")
    bot.add_listener(channel_deleted, "on_guild_channel_delete")
    bot.sticky_service = sticky
    return sticky
