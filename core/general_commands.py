from math import isfinite

import discord
from discord import app_commands
from discord.ext import commands

from core import theme
from core.help_ui import HelpLayout, help_suggestions, total_commands


@commands.command(name="updates", help="Get the most recent updates")
async def updates(ctx):
    if ctx.bot.update_announcer is None:
        await ctx.send(
            "There are no update notes to show right now."
        )
        return
    await ctx.send(
        embed=ctx.bot.update_announcer.current_embed(),
        allowed_mentions=discord.AllowedMentions.none(),
    )


@commands.command(name="ping", help="See Actualic's latency.")
async def ping(ctx):
    latency = ctx.bot.latency * 1000
    if not isfinite(latency):
        embed = discord.Embed(description="Still connecting. Try again in a moment.", colour=theme.NEUTRAL)
        classic = None
    else:
        classic = discord.Embed(title="Connection status", description=f"**{latency:.0f} ms** to Discord")
        colour = theme.SUCCESS if latency < 100 else theme.WARNING if latency < 250 else theme.ERROR
        embed = discord.Embed(description=f"🏓 Pong! {latency:.0f}ms", colour=colour)
    await ctx.send(embed=embed, classic=classic)


@commands.command(name="currentcmds", help="See how many commands Actualic has right now.")
async def currentcmds(ctx):
    await ctx.send(f"Actualic has **{total_commands(ctx.bot):,}** commands, and counting.")


async def suggest_help(interaction, current):
    bot = interaction.client
    return help_suggestions(bot, current, bot.community.guild_prefix(interaction.guild_id))


@commands.hybrid_command(aliases=["commands", "cmds"], description="Find a command, or browse everything Actualic can do.")
@app_commands.describe(name="A command, or a word such as music or timeout")
@app_commands.autocomplete(name=suggest_help)
async def help(ctx, *, name: str = ""):
    """Browse categories or look up a command by name or alias."""
    private = {"ephemeral": True} if getattr(ctx, "interaction", None) else {}
    view = HelpLayout(ctx, ctx.bot, query=name)
    view.message = await ctx.send(view=view, **private)


def install(bot):
    bot.remove_command("help")
    for command in (updates, ping, currentcmds, help):
        bot.add_command(command)
