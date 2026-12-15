"""The one place that decides whether a member has a Discord permission.

Commands, buttons, forms and staff tools all ask here, so they can't disagree. Delegated staff roles are in
security/ops_policy.py and access given by the server owner is in moderation/authorization.py; both build on this.
"""

import discord
from discord.ext import commands


def has_permission(member, permission):
    """Server-wide. The owner has every permission; someone who has left has none."""
    if member is None:
        return False
    guild = getattr(member, "guild", None)
    if guild is not None and getattr(guild, "owner_id", None) == member.id:
        return True
    return bool(getattr(getattr(member, "guild_permissions", None), permission, False))


async def confirm_permission(guild, user_id, permission, error=None):
    """Ask Discord for the member again just before acting, in case their roles changed since they started."""
    error = error or commands.MissingPermissions([permission])
    try:
        member = await guild.fetch_member(user_id)
    except discord.NotFound:
        raise error from None
    if user_id != getattr(guild, "owner_id", None) and not has_permission(member, permission):
        raise error
    return member
