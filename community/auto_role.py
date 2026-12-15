"""Give chosen roles to members when they join."""

import asyncio
import logging

import discord
from discord.ext import commands

from core.command_ui import UsageError, card, field
from core.permissions import has_permission
from security.permission_doctor import POWERFUL, granted

log = logging.getLogger(__name__)
ROLE_LIMIT = 5


def role_problem(guild, actor, role, *, access=None):
    """Why this role can't be given automatically, or None. Shared by setup and every join."""
    if role is None or role == guild.default_role or role.managed:
        return "Choose a normal role from this server."
    if role.position >= guild.me.top_role.position:
        return f"@{role.name} is above Actualic's highest role. Move Actualic's role above it."
    if actor is not None and actor.id != guild.owner_id and role.position >= actor.top_role.position:
        return f"@{role.name} is above your highest role."
    risky = granted(role.permissions, POWERFUL + ("mention_everyone",))
    if access is not None and role.id in access.role_ids(guild.id):
        return f"@{role.name} carries fake permissions, so it can't be given to everyone who joins."
    if risky:
        return f"@{role.name} has powerful permissions, so it can't be given to everyone who joins."
    return None


class AutoRole(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    def roles(self, guild):
        return list(self.bot.community.config(guild.id).get("autorole", {}).get("roles", []))

    async def edit(self, guild, change):
        """Apply `change(roles) -> (roles, reply)` to the saved list in one transaction.

        Concurrent edits can't overwrite each other this way.
        """
        reply = []

        def update(current):
            current = dict(current or {})
            roles, message = change(list(current.get("autorole", {}).get("roles", [])))
            reply.append(message)
            if roles:
                current["autorole"] = {"roles": roles}
            else:
                current.pop("autorole", None)
            return current
        await asyncio.to_thread(self.bot.community.state.mutate, guild.id, update)
        return reply[0]

    async def change(self, guild, actor, role, add):
        """Shared by the commands; checks the member and the role every time."""
        if not (has_permission(actor, "manage_guild") and has_permission(actor, "manage_roles")):
            raise UsageError("You need Manage Server and Manage Roles to change auto roles.")
        if add:
            problem = role_problem(guild, actor, role, access=getattr(self.bot, "fake_permissions", None))
            if problem:
                raise UsageError(problem)
            if not guild.me.guild_permissions.manage_roles:
                raise UsageError("Actualic needs Manage Roles to give roles.")

            def adding(roles):
                if role.id in roles:
                    return roles, f"@{role.name} is already given to new members."
                if len(roles) >= ROLE_LIMIT:
                    raise UsageError(f"Choose up to {ROLE_LIMIT} auto roles.")
                return roles + [role.id], f"New members will get @{role.name} when they join."
            return await self.edit(guild, adding)

        def removing(roles):
            if role.id not in roles:
                return roles, f"@{role.name} isn't an auto role."
            return [r for r in roles if r != role.id], f"New members won't get @{role.name} any more."
        return await self.edit(guild, removing)

    @commands.group(name="autorole", aliases=["joinrole"], invoke_without_command=True)
    @commands.guild_only()
    async def autorole(self, ctx):
        """Give roles to members as soon as they join."""
        p = ctx.clean_prefix
        roles = [ctx.guild.get_role(r) for r in self.roles(ctx.guild)]
        embed = card("Auto role", "Actualic gives these roles to people when they join. Members waiting on Discord's "
                                  "membership screening get them once they've agreed to the rules. Bots are skipped.")
        field(embed, "Roles", "\n".join(f"• {r.mention}" if r else "• A deleted role" for r in roles) or "None yet.",
              inline=False)
        field(embed, "Change", f"`{p}autorole add @role` · `{p}autorole remove @role` (Manage Server and Manage Roles)",
              inline=False)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @autorole.command(name="add")
    @commands.guild_only()
    async def add(self, ctx, *, role: discord.Role):
        """Give a role to everyone who joins from now on."""
        await ctx.send(await self.change(ctx.guild, ctx.author, role, True),
                       allowed_mentions=discord.AllowedMentions.none())

    @autorole.command(name="remove")
    @commands.guild_only()
    async def remove(self, ctx, *, role: discord.Role):
        """Stop giving a role to new members."""
        await ctx.send(await self.change(ctx.guild, ctx.author, role, False),
                       allowed_mentions=discord.AllowedMentions.none())

    async def give(self, member):
        guild = member.guild
        if member.bot or self.bot.feature_state.data.get("maintenance"):
            return
        panic = getattr(self.bot, "panic_service", None)
        if panic is not None and panic.record(guild.id).get("active"):
            return
        roles = []
        for role_id in self.roles(guild):
            role = guild.get_role(role_id)
            # Rechecked at every join: the role's permissions or position may have changed since setup.
            access = getattr(self.bot, "fake_permissions", None)
            if role_problem(guild, None, role, access=access) is None and role not in member.roles:
                roles.append(role)
        if not roles or not guild.me.guild_permissions.manage_roles:
            return
        try:
            await member.add_roles(*roles, reason="Auto role")
        except discord.HTTPException:
            log.warning("Auto role failed.")

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if not member.pending:
            await self.give(member)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.pending and not after.pending:
            await self.give(after)
