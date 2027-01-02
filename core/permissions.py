import discord
from discord.ext import commands

from core.own_commands import as_owner


def has_permission(member, permission):
    if member is None:
        return False
    guild = getattr(member, "guild", None)
    if as_owner(member):
        return True
    if guild is not None and getattr(guild, "owner_id", None) == member.id:
        return True
    return bool(getattr(getattr(member, "guild_permissions", None), permission, False))


async def no_waiting(bot, user):
    try:
        return await bot.is_owner(user)
    except discord.HTTPException:
        return False


async def confirm_permission(guild, user_id, permission, error=None):
    error = error or commands.MissingPermissions([permission])
    try:
        member = await guild.fetch_member(user_id)
    except discord.NotFound:
        raise error from None
    if user_id != getattr(guild, "owner_id", None) and not has_permission(member, permission):
        raise error
    return member
