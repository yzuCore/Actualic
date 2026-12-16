"""Older names for the anti-nuke settings, kept for servers that still use them."""

from discord.ext import commands

from core.command_input import MemberOrRoleReference
from security.protection_rules import exemption_command
from security.security_setup import show_security


@commands.command(name="wl", help="Manage the whitelist (add/remove users or roles).")
@commands.has_permissions(administrator=True)
async def whitelist(ctx, action: str, target: MemberOrRoleReference):
    await exemption_command(ctx, ctx.bot.protection, action, target)


@commands.command(name="setup-antinuke", help="Setup anti-nuke settings for your server.")
@commands.has_permissions(administrator=True)
async def setup_antinuke(ctx):
    await show_security(ctx, ctx.bot.protection, "antinuke")


@commands.command(name="antinuke-status", help="Show the anti-nuke status.")
@commands.has_permissions(administrator=True)
async def antinuke_status(ctx):
    await show_security(ctx, ctx.bot.protection, "antinuke")


@commands.command(name="setguild-antinuke", help="Setup anti-nuke for your server.")
@commands.has_permissions(administrator=True)
async def setup_guild_antinuke(ctx):
    await setup_antinuke.callback(ctx)


def install(bot):
    for command in (whitelist, setup_antinuke, antinuke_status, setup_guild_antinuke):
        bot.add_command(command)
