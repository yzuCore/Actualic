"""Snipe: shows the last deleted message in a channel. Off until a server turns it on."""

import asyncio

import discord
from discord import app_commands
from discord.ext import commands, tasks

from community.privacy import access_text, can_snipe
from core import theme
from core.command_ui import UsageError
from database.storage import load_json, update_record


class Snipes:
    def __init__(self, bot, root):
        self.bot = bot
        self.file = root / "snipe_settings.json"
        self.disabled = load_json(self.file)
        self.messages = {}
        self.lock = asyncio.Lock()

    def enabled(self, guild_id):
        return not self.disabled.get(str(guild_id), True)

    def blocked(self, guild_id, channel_id):
        return self.disabled.get(str(guild_id), True) or channel_id in self.bot.community.config(guild_id).get("snipe_exclusions", [])

    def expired(self, record, now):
        seconds = self.bot.community.config(record.get("guild_id")).get("snipe_seconds", 3600)
        return (now - record["time"]).total_seconds() >= seconds

    def clear(self, guild_id, channel_ids):
        for cid, record in list(self.messages.items()):
            if record.get("guild_id") == guild_id and (
                channel_ids is None or cid in channel_ids
            ):
                self.messages.pop(cid, None)

    async def write_policy(self, guild_id, disabled):
        async with self.lock:
            await asyncio.to_thread(update_record, self.file, guild_id, lambda _: disabled)
            if disabled is None:
                self.disabled.pop(str(guild_id), None)
            else:
                self.disabled[str(guild_id)] = disabled
            if disabled is not False:
                self.clear(guild_id, None)

    async def start(self, guild_id):
        """Turn snipe on. A server using it for the first time starts with moderators only."""
        if self.disabled.get(str(guild_id), True) and "snipe_access" not in self.bot.community.config(guild_id):
            await asyncio.to_thread(self.bot.community.change, guild_id, snipe_access="mods")
        await self.write_policy(guild_id, False)

    async def forget_policy(self, guild_id):
        await self.write_policy(guild_id, None)

    def forget_user(self, user_id):
        for channel_id, item in list(self.messages.items()):
            if getattr(item.get("author"), "id", None) == user_id:
                self.messages.pop(channel_id, None)

    @tasks.loop(minutes=1)
    async def sweep(self):
        now = discord.utils.utcnow()
        for channel_id, cached in list(self.messages.items()):
            if self.expired(cached, now) or self.blocked(
                cached.get("guild_id"), channel_id
            ):
                self.messages.pop(channel_id, None)

    def remember(self, message):
        """Keep the newest deleted message in each channel, in memory only."""
        if message.author.bot or message.guild is None or self.blocked(message.guild.id, message.channel.id):
            return
        if not self.sweep.is_running():
            self.sweep.start()
        self.messages.pop(message.channel.id, None)
        if len(self.messages) >= 2048:
            self.messages.pop(next(iter(self.messages)))
        self.messages[message.channel.id] = {
            "guild_id": message.guild.id,
            "content": message.content,
            "author": message.author,
            "time": discord.utils.utcnow(),
        }

    async def show(self, ctx):
        if self.blocked(ctx.guild.id, ctx.channel.id):
            self.messages.pop(ctx.channel.id, None)
            await ctx.send("Snipe is disabled for this channel or server.")
            return
        access = self.bot.community.config(ctx.guild.id).get("snipe_access")
        if not can_snipe(ctx.author, access):
            raise UsageError(f"Snipe is limited to {access_text(access)} here.")
        snipe_data = self.messages.get(ctx.channel.id)
        if snipe_data is None:
            await ctx.send("There's nothing to snipe!")
            return
        if self.expired(snipe_data, discord.utils.utcnow()):
            self.messages.pop(ctx.channel.id, None)
            await ctx.send("There is no recent deleted message to snipe.")
            return
        embed = discord.Embed(
            description=snipe_data["content"] or "This message had no text content.",
            color=theme.INFORMATION,
            timestamp=snipe_data["time"],
        )
        embed.set_author(
            name=str(snipe_data["author"]), icon_url=snipe_data["author"].display_avatar.url
        )
        embed.set_footer(text="Deleted")  # Discord puts the time beside it.
        await ctx.send(embed=embed)


def install(bot, root):
    snipes = bot.snipes = Snipes(bot, root)
    # Privacy settings, the dashboard and profile deletion reach snipe through these.
    bot.write_snipe_policy = snipes.write_policy
    bot.start_snipe = snipes.start
    bot.snipe_enabled = snipes.enabled
    bot.forget_user_snipes = snipes.forget_user
    bot.forget_snipe_policy = snipes.forget_policy
    bot.clear_snipes = snipes.clear

    @bot.command()
    @commands.guild_only()
    @commands.has_permissions(read_message_history=True)
    async def snipe(ctx):
        """Show the last deleted message in this channel."""
        await snipes.show(ctx)

    @bot.command()
    @commands.guild_only()
    @commands.has_permissions(read_message_history=True)
    async def s(ctx):
        """Show the last deleted message in this channel."""
        await snipes.show(ctx)

    @bot.tree.command(name="disable_snipe", description="Disable the snipe command")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(administrator=True)
    async def disable_snipe(interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        await snipes.write_policy(interaction.guild.id, True)
        await interaction.edit_original_response(
            content="Snipe is now off in this server."
        )

    @bot.tree.command(name="enable_snipe", description="Enable the snipe command")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(administrator=True)
    async def enable_snipe(interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        await snipes.start(interaction.guild.id)
        access = access_text(bot.community.config(interaction.guild.id).get("snipe_access"))
        await interaction.edit_original_response(
            content=f"Snipe is now on for {access}. Change who can use it with `/snipeaccess`.",
            allowed_mentions=discord.AllowedMentions.none(),
        )
