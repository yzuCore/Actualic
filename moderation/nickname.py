"""Nickname moderation with the same hierarchy and journal as other actions."""
import asyncio

import discord
from discord.ext import commands

from core.command_input import MemberReference
from core.command_ui import UsageError, card, field, safe
from core.permissions import has_permission
from core.theme import SUCCESS, WARNING
from database.data_manager import abandon_intent, confirm_intent, prepare_intent
from moderation.authorization import blocked_target, check_protected_member, has_access, require_moderation_scope


def nickname_value(value):
    value = value.strip()
    if value.casefold() == "reset":
        return None
    if not 1 <= len(value) <= 32 or any(ord(char) < 32 for char in value):
        raise UsageError("Use a nickname of 1–32 characters, or reset.")
    return value


class NicknameTarget(MemberReference):
    async def convert(self, ctx, argument):
        if argument.strip().casefold() == "me" and ctx.guild:
            return ctx.author
        return await super().convert(ctx, argument)


def install_nickname(bot, root):
    @bot.command(aliases=["nick"], help="Change your nickname with ?nick me NAME, or choose a member. Use reset to clear it.")
    @commands.guild_only()
    @commands.bot_has_guild_permissions(manage_nicknames=True)
    @commands.cooldown(3, 10, commands.BucketType.member)
    async def nickname(ctx, member: NicknameTarget, *, value: str):
        new = nickname_value(value)
        guild = ctx.guild

        async def current():
            staff, target, me = await asyncio.gather(
                guild.fetch_member(ctx.author.id), guild.fetch_member(member.id), guild.fetch_member(bot.user.id)
            )
            if not me.guild_permissions.manage_nicknames:
                raise commands.BotMissingPermissions(["manage_nicknames"])
            if staff.id == target.id:
                if not has_permission(staff, "change_nickname"):
                    raise commands.MissingPermissions(["change_nickname"])
            else:
                if not has_access(bot, guild, staff, "manage_nicknames", "nickname"):
                    raise commands.MissingPermissions(["manage_nicknames"])
                require_moderation_scope(ctx, "nickname", staff)
                check_protected_member(ctx, target.id)
            if target.id == guild.owner_id:
                raise UsageError("Discord only lets the server owner change their own nickname in Discord.")
            if target.top_role >= me.top_role:
                raise UsageError("Actualic’s highest role must be above the member’s highest role.")
            if (
                staff.id != target.id and blocked_target(guild, staff, target)
            ):
                raise UsageError("That member's role is as high as yours or higher, so you can't change their nickname.")
            return target

        try:
            target = await current()
        except discord.NotFound:
            raise UsageError("That member left the server.") from None
        old = target.nick
        if old == new:
            await ctx.send("That nickname is already set." if new else "That member has no nickname.")
            return

        intent = await asyncio.to_thread(
            prepare_intent, root, guild_id=guild.id, member=target.id, moderator=ctx.author.id,
            severity="low", action="nickname", reason=f"Nickname changed from {old!r} to {new!r}", counters=(),
        )
        try:
            target = await current()
            if target.nick != old:
                raise UsageError("The nickname changed while this request was open. Try again.")
            await target.edit(nick=new, reason=f"Actualic nickname change by {ctx.author.id} [Actualic:{intent.stem}]")
        except (UsageError, commands.CheckFailure, discord.Forbidden, discord.NotFound):
            await asyncio.to_thread(abandon_intent,intent)
            raise
        number, issue = await asyncio.to_thread(confirm_intent, intent)
        embed = card("Nickname updated" if new else "Nickname reset", target.mention, colour=WARNING if issue else SUCCESS)
        field(embed, "Before", safe(old or "No nickname", 100))
        field(embed, "After", safe(new or "No nickname", 100))
        if number is not None:
            field(embed, "Case", f"#{number}")
        if issue:
            field(embed, "Case recording", issue, inline=False)
        embed.remove_footer()
        embed.timestamp = None
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
