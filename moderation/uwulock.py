"""Uwulock: staff make one member talk in uwu-speak for a while.

The member's text messages are replaced by a webhook post with their name and avatar. Messages with
attachments, stickers or commands are left alone. A message is only replaced if the server's own
filters left it standing, so uwulock never brings back something the filters removed.
"""

import asyncio
import logging
import sqlite3
from time import time

import discord
from discord.ext import commands, tasks

from core import theme
from core.command_input import MemberReference, duration_label, duration_seconds
from core.command_ui import UsageError, card, field, safe
from core.modules import Module
from database.storage import _connection
from security.chat_backup import webhook_name
from utilities.message_effects import uwu

log = logging.getLogger(__name__)
DEFAULT = 10 * 60
LONGEST = 86400
WEBHOOK = "Actualic uwulock"
# Long enough for the word, spam and link filters to delete a message first.
FILTER_WAIT = 1.0


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS uwulocks (
        guild INTEGER, member INTEGER, until INTEGER NOT NULL, actor INTEGER NOT NULL,
        PRIMARY KEY(guild, member)) WITHOUT ROWID""")


def load(root, now):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM uwulocks WHERE until<=?", (now,))
        return {(guild, member): until for guild, member, until in db.execute("SELECT guild,member,until FROM uwulocks")}


def save(root, guild, member, until, actor):
    with _connection(root) as db:
        prepare(db)
        if until:
            db.execute("INSERT OR REPLACE INTO uwulocks VALUES (?,?,?,?)", (guild, member, until, actor))
        else:
            db.execute("DELETE FROM uwulocks WHERE guild=? AND member=?", (guild, member))


def forget_member(db, member):
    prepare(db)
    db.execute("DELETE FROM uwulocks WHERE member=?", (member,))
    db.execute("UPDATE uwulocks SET actor=0 WHERE actor=?", (member,))


def forget_guild(root, guild):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM uwulocks WHERE guild=?", (guild,))


def why_not(guild, actor, target):
    """Why this member of staff can't uwulock someone, or None."""
    if target.bot:
        return "Bots can't be uwulocked."
    if target.id == actor.id:
        return None
    if target.id == guild.owner_id:
        return "The server owner can't be uwulocked."
    if actor.id != guild.owner_id and target.top_role >= actor.top_role:
        return "You can only uwulock members below your own highest role."
    return None


class UwuLock(commands.Cog):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.locked = {}
        self.webhooks = {}
        self.filter_wait = FILTER_WAIT

    async def cog_load(self):
        self.locked = await asyncio.to_thread(load, self.root, int(time()))
        self.sweep.start()

    async def cog_unload(self):
        self.sweep.cancel()

    def allowed(self, guild_id):
        return self.bot.community.config(guild_id).get("uwulock", True)

    def active(self, guild_id, member_id):
        return self.locked.get((guild_id, member_id), 0) > time()

    async def release(self, guild_id, member_id):
        found = self.locked.pop((guild_id, member_id), None)
        await asyncio.to_thread(save, self.root, guild_id, member_id, None, 0)
        if not any(guild == guild_id for guild, _ in self.locked):
            await self.remove_webhooks(guild_id)
        return found

    async def remove_webhooks(self, guild_id):
        for channel_id, webhook in list(self.webhooks.items()):
            if webhook.guild_id == guild_id:
                del self.webhooks[channel_id]
                try:
                    await webhook.delete(reason="Uwulock finished")
                except discord.HTTPException:
                    pass  # Harmless if it's left over; staff can remove it.

    @tasks.loop(minutes=1)
    async def sweep(self):
        for (guild_id, member_id), until in list(self.locked.items()):
            if until <= time():
                try:
                    await self.release(guild_id, member_id)
                except (sqlite3.Error, OSError):
                    log.warning("A finished uwulock couldn't be removed.")

    @commands.group(name="uwulock", invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def uwulock(self, ctx, member: MemberReference, duration: str = "10m"):
        """Make a member talk in uwu-speak for a while, up to a day. Staff only."""
        if not self.allowed(ctx.guild.id):
            raise UsageError(f"Uwulock is turned off here. An administrator can use `{ctx.clean_prefix}uwulock on`.")
        if problem := why_not(ctx.guild, ctx.author, member):
            raise UsageError(problem)
        seconds = duration_seconds(duration, maximum=LONGEST)
        if not seconds or seconds < 30:
            raise UsageError("Choose a time from 30 seconds to 1 day, such as `10m` or `2h`.")
        mine = ctx.channel.permissions_for(ctx.guild.me)
        if not (mine.manage_messages and mine.manage_webhooks):
            raise UsageError("Actualic needs Manage Messages and Manage Webhooks to do that.")
        until = int(time()) + seconds
        await asyncio.to_thread(save, self.root, ctx.guild.id, member.id, until, ctx.author.id)
        self.locked[ctx.guild.id, member.id] = until
        embed = card("Uwulocked", f"{member.mention} now tawks wike this for **{duration_label(seconds)}**.",
                     colour=theme.COMMUNITY)
        field(embed, "Ends", f"<t:{until}:R>")
        field(embed, "Let them go", f"`{ctx.clean_prefix}uwulock release @{safe(member.name, 40)}`")
        embed.set_footer(text="Commands, pictures and stickers aren't changed")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @uwulock.command(name="release", aliases=["remove", "stop"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def release_command(self, ctx, member: MemberReference):
        """Let a member talk normally again."""
        found = await self.release(ctx.guild.id, member.id)
        text = f"{member.mention} can talk normally again." if found else f"{member.mention} isn't uwulocked."
        await ctx.send(embed=card("Uwulock", text, colour=theme.SUCCESS if found else theme.NEUTRAL),
                       allowed_mentions=discord.AllowedMentions.none())

    @uwulock.command(name="list")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def list_command(self, ctx):
        """See who's uwulocked and when it ends."""
        rows = sorted((until, member) for (guild, member), until in self.locked.items()
                      if guild == ctx.guild.id and until > time())
        text = "\n".join(f"<@{member}> · ends <t:{until}:R>" for until, member in rows[:30]) or "Nobody is uwulocked."
        await ctx.send(embed=card("Uwulocked members", text, colour=theme.COMMUNITY),
                       allowed_mentions=discord.AllowedMentions.none())

    async def switch(self, ctx, on):
        await asyncio.to_thread(self.bot.community.change, ctx.guild.id, uwulock=on)
        if not on:
            for guild_id, member_id in [key for key in self.locked if key[0] == ctx.guild.id]:
                await self.release(guild_id, member_id)
        text = ("Staff with Manage Messages can use uwulock." if on
                else "Uwulock is off, and everyone can talk normally again.")
        await ctx.send(embed=card("Uwulock", text, colour=theme.SUCCESS if on else theme.NEUTRAL))

    @uwulock.command(name="on")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def turn_on(self, ctx):
        """Let staff use uwulock in this server. Administrators only."""
        await self.switch(ctx, True)

    @uwulock.command(name="off")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def turn_off(self, ctx):
        """Turn uwulock off here and release everyone. Administrators only."""
        await self.switch(ctx, False)

    async def webhook_for(self, channel):
        webhook = self.webhooks.get(channel.id)
        if webhook is None:
            mine = self.bot.user.id
            webhook = next((hook for hook in await channel.webhooks()
                            if hook.name == WEBHOOK and hook.token and getattr(hook.user, "id", None) == mine), None)
            webhook = webhook or await channel.create_webhook(name=WEBHOOK, reason="Uwulock")
            self.webhooks[channel.id] = webhook
        return webhook

    @commands.Cog.listener()
    async def on_message(self, message):
        guild = message.guild
        if (guild is None or message.author.bot or message.webhook_id or not self.active(guild.id, message.author.id)
                or not self.allowed(guild.id) or not message.content.strip() or message.attachments or message.stickers
                or message.poll or message.type not in (discord.MessageType.default, discord.MessageType.reply)):
            return
        thread = message.channel if isinstance(message.channel, discord.Thread) else None
        channel = thread.parent if thread else message.channel
        if not isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
            return
        prefixes = await self.bot.get_prefix(message)
        if message.content.startswith(prefixes if isinstance(prefixes, str) else tuple(prefixes)):
            return
        mine = message.channel.permissions_for(guild.me)
        if not (mine.manage_messages and mine.manage_webhooks):
            return
        await asyncio.sleep(self.filter_wait)
        try:
            webhook = await self.webhook_for(channel)
            # Not found means a filter or the member already removed it, so there's nothing to repost.
            await message.delete()
        except discord.HTTPException:
            return
        payload = dict(username=webhook_name(message.author.display_name), avatar_url=message.author.display_avatar.url,
                       allowed_mentions=discord.AllowedMentions.none())
        if thread:
            payload["thread"] = thread
        text = uwu(message.content)[:2000]
        try:
            await webhook.send(text, **payload)
        except discord.NotFound:  # Someone deleted the webhook: make another once.
            self.webhooks.pop(channel.id, None)
            try:
                await (await self.webhook_for(channel)).send(text, **payload)
            except discord.HTTPException:
                log.info("Uwulock couldn't repost a message.")
        except discord.HTTPException:
            log.info("Uwulock couldn't repost a message.")

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        self.webhooks.pop(channel.id, None)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.locked = {key: until for key, until in self.locked.items() if key[0] != guild.id}
        self.webhooks = {key: hook for key, hook in self.webhooks.items() if hook.guild_id != guild.id}


MODULE = Module(
    name="uwulock",
    title="Uwulock",
    summary="Staff make a member talk in uwu-speak for a while.",
    category="Fun",
    cogs=(lambda ctx: UwuLock(ctx.bot, ctx.runtime),),
    background=True,
    files=("moderation/uwulock.py",),
    forget_member=forget_member,
    forget_guild=forget_guild,
    configurable=False,
)
