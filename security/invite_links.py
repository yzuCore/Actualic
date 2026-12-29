import asyncio
import logging
import re
import sqlite3
import time
import unicodedata
from collections import OrderedDict

import discord
from discord.ext import commands

from core import theme
from core.command_input import TextChannelReference
from core.command_ui import UsageError, card, field
from core.modules import Module
from core.permissions import has_permission
from database.data_manager import add_case

log = logging.getLogger(__name__)
FEATURE = "invitelinks"
ACTIONS = {"warn": "Delete it and warn them", "delete": "Delete it, without a warning on their record"}
CHANNELS = 25
LINK = re.compile(r"discord(?:app)?\s*\.\s*(?:gg|com\s*/+\s*invite)\s*/+\s*([\w-]+)", re.IGNORECASE)
HIDDEN = re.compile(r"[\u00ad\u200b-\u200f\u2060-\u2064\ufeff\\]")
REFRESH = 60
NOTE_SECONDS = 10


def codes(message):
    texts = [message.content, *(part.content for part in getattr(message, "message_snapshots", ()) or ())]
    return {code for text in texts if text
            for code in LINK.findall(HIDDEN.sub("", unicodedata.normalize("NFKC", text)))}


class InviteLinks(commands.Cog, name="InviteLinks"):
    def __init__(self, bot):
        self.bot = bot
        self.own = {}
        self.asked = {}
        self.locks = {}
        self.warned = OrderedDict()

    def settings(self, guild_id):
        return self.bot.community.config(guild_id).get(FEATURE, {})

    async def change(self, guild_id, update):
        def commit(current):
            current = current or {}
            update(current.setdefault(FEATURE, {}))
            return current

        await asyncio.to_thread(self.bot.community.state.mutate, guild_id, commit)

    async def elsewhere(self, guild, found):
        vanity = (guild.vanity_url_code or "").casefold()

        def unknown():
            own = self.own.get(guild.id, ())
            return [code for code in found if code not in own and code.casefold() != vanity]

        if not unknown():
            return False
        async with self.locks.setdefault(guild.id, asyncio.Lock()):
            now = time.monotonic()
            if unknown() and now - self.asked.get(guild.id, now - REFRESH) >= REFRESH:
                self.asked[guild.id] = now
                try:
                    invites = await guild.invites()
                except discord.HTTPException:
                    log.warning("Invite links weren't checked: this server's own invites couldn't be read.")
                    return False
                self.own.setdefault(guild.id, set()).update(invite.code for invite in invites)
        return bool(unknown()) and guild.id in self.own

    def skipped(self, message):
        guild, member, channel = message.guild, message.author, message.channel
        allowed = set(self.settings(guild.id).get("channels", ()))
        places = {channel.id, getattr(channel, "parent_id", None), getattr(channel, "category_id", None)}
        return bool(allowed & places or has_permission(member, "manage_messages") or has_permission(member, "administrator")
                    or self.bot.protection.exempt(guild, member.id, member))

    async def enforce(self, message):
        guild = message.guild
        if (guild is None or message.author.bot or message.webhook_id or not isinstance(message.author, discord.Member)
                or not self.bot.community.enabled(guild.id, FEATURE)):
            return False
        found = codes(message)
        if (not found or self.skipped(message) or not message.channel.permissions_for(guild.me).manage_messages
                or not await self.elsewhere(guild, found)):
            return False
        protection = self.bot.protection
        protection.bounded(protection.deleted, message.id, time.monotonic())
        try:
            await message.delete()
        except discord.NotFound:
            return True
        except discord.HTTPException:
            log.warning("A message with an invite link couldn't be deleted.")
            return False
        await self.tell_off(message)
        return True

    async def tell_off(self, message):
        guild, member, channel = message.guild, message.author, message.channel
        now = time.monotonic()
        if now - self.warned.get((guild.id, member.id), -60) < 60:
            return
        self.bot.protection.bounded(self.warned, (guild.id, member.id), now)
        recorded = False
        if self.settings(guild.id).get("action", "warn") == "warn":
            try:
                await asyncio.to_thread(add_case, member.id, "low", "Posted an invite to another server.", guild.me.id,
                                        guild_id=guild.id, action="warn")
                recorded = True
            except (OSError, sqlite3.Error, RuntimeError):
                log.warning("An invite link warning couldn't be recorded.")
        text = f"{member.mention} Invites to other servers aren't allowed here."
        if channel.permissions_for(guild.me).send_messages:
            try:
                await channel.send(
                    text + (" A warning has been recorded." if recorded else ""), delete_after=NOTE_SECONDS,
                    allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False))
            except discord.HTTPException:
                pass
        if self.bot.protection.staff_channel(guild) is not None:
            await self.bot.protection.alert(
                guild, "Invite link removed",
                f"{member.mention} · `{member.id}` in {channel.mention}.{' Warning recorded.' if recorded else ''}",
                key=("invite-link", member.id), incident_context={"target": member.id})

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        if before.content != after.content:
            await self.enforce(after)

    @commands.Cog.listener()
    async def on_invite_create(self, invite):
        guild_id = getattr(invite.guild, "id", None)
        if guild_id in self.own:
            self.own[guild_id].add(invite.code)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        for held in (self.own, self.asked, self.locks):
            held.pop(guild.id, None)

    @commands.group(name="invitelinks", aliases=["antiinvite"], invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def invitelinks(self, ctx, *, choice: str = ""):
        """Remove members' invites to other servers. See what's allowed here."""
        settings, p = self.settings(ctx.guild.id), ctx.clean_prefix
        if choice:
            raise UsageError(f"Use `{p}invitelinks allow #channel`, `{p}invitelinks remove #channel` "
                             f"or `{p}invitelinks action warn` or `delete`.")
        on = self.bot.community.enabled(ctx.guild.id, FEATURE)
        embed = card("🔗 Invite links", "Members' invites to other servers are removed." if on else
                     f"Off. The server owner can turn it on with `{p}modules invitelinks on`.",
                     colour=theme.SECURITY if on else theme.NEUTRAL)
        field(embed, "What happens", ACTIONS[settings.get("action", "warn")], inline=False)
        channels = " ".join(f"<#{channel_id}>" for channel_id in settings.get("channels", ()))
        field(embed, "Always allowed", f"This server's own invites, staff with Manage Messages and exempt members.\n"
              f"**Channels** · {channels or f'None. Add one with `{p}invitelinks allow #partners`'}", inline=False)
        me = ctx.guild.me.guild_permissions
        missing = [label for flag, label in (("manage_messages", "Manage Messages"), ("manage_guild", "Manage Server"))
                   if not (me.administrator or getattr(me, flag))]
        if missing:
            field(embed, "Needs fixing", f"Actualic needs {' and '.join(missing)} for this to work.", inline=False)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @invitelinks.command(name="allow", aliases=["add"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def allow(self, ctx, channel: TextChannelReference):
        """Let anyone post invites in a channel, such as one for partners."""
        def update(current):
            saved = current.setdefault("channels", [])
            if channel.id not in saved:
                if len(saved) >= CHANNELS:
                    raise UsageError(f"You can allow up to {CHANNELS} channels. Remove one first.")
                saved.append(channel.id)

        await self.change(ctx.guild.id, update)
        await ctx.send(embed=card(None, f"Anyone can post invites in {channel.mention}.", colour=theme.SUCCESS))

    @invitelinks.command(name="remove")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def remove(self, ctx, channel: TextChannelReference):
        """Stop allowing invites in a channel."""
        if channel.id not in self.settings(ctx.guild.id).get("channels", ()):
            raise UsageError(f"Invites weren't allowed in {channel.mention}.")
        await self.change(ctx.guild.id, lambda current: current.update(
            channels=[saved for saved in current.get("channels", ()) if saved != channel.id]))
        await ctx.send(embed=card(None, f"Invites to other servers aren't allowed in {channel.mention} now.",
                                  colour=theme.SUCCESS))

    @invitelinks.command(name="action")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def action(self, ctx, choice: str):
        """Choose warn, which also records a warning, or delete."""
        choice = choice.casefold()
        if choice not in ACTIONS:
            raise UsageError(f"Use `{ctx.clean_prefix}invitelinks action warn` or `delete`.")
        await self.change(ctx.guild.id, lambda current: current.update(action=choice))
        await ctx.send(embed=card(None, f"When someone posts an invite to another server · **{ACTIONS[choice]}**",
                                  colour=theme.SUCCESS))


MODULE = Module(
    name="invite-links",
    title="Invite links",
    summary="Removes members' invites to other servers.",
    category="Staff & safety",
    cogs=(lambda ctx: InviteLinks(ctx.bot),),
    files=("security/invite_links.py",),
    configurable=False,
)
