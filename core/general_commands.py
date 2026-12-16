"""Help, ping and update notes."""

from math import isfinite

import discord
from discord import app_commands
from discord.ext import commands

from core import theme
from core.command_ui import PagesView
from core.help_ui import HelpLayout, help_suggestions, search_help_pages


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


@commands.command(name="ping", help="Show the current Discord gateway latency.")
async def ping(ctx):
    latency = ctx.bot.latency * 1000
    if not isfinite(latency):
        embed = discord.Embed(
            title="Connection status",
            description="Waiting for Discord’s heartbeat.",
            colour=theme.NEUTRAL,
        )
        classic = None
    else:
        classic = discord.Embed(title="Connection status", description=f"**{latency:.0f} ms** to Discord")
        colour, label = (
            (theme.SUCCESS, "Fast")
            if latency < 100
            else (theme.WARNING, "Steady") if latency < 250 else (theme.ERROR, "Slow")
        )
        embed = discord.Embed(
            title="Connection status",
            description=f"## {latency:.0f} ms\n-# {label} · Discord gateway heartbeat",
            colour=colour,
        )
    await ctx.send(embed=embed, classic=classic)


async def suggest_help(interaction, current):
    bot = interaction.client
    return help_suggestions(bot, current, bot.community.guild_prefix(interaction.guild_id))


@commands.hybrid_command(description="Find a command, or browse everything Actualic can do.")
@app_commands.describe(name="A command, or a word such as music or timeout")
@app_commands.autocomplete(name=suggest_help)
async def help(ctx, *, name: str = ""):
    """Browse categories or look up a command by name or alias."""
    # Only the person who used the slash command sees the answer.
    private = {"ephemeral": True} if getattr(ctx, "interaction", None) else {}
    if name:
        pages = search_help_pages(ctx, ctx.bot, name)
        if len(pages) == 1:
            await ctx.send(embed=pages[0], **private)
        else:
            view = PagesView(ctx, pages)
            view.message = await ctx.send(embed=view.embed(), view=view, **private)
        return
    view = HelpLayout(ctx, ctx.bot)
    view.message = await ctx.send(view=view, **private)


def install(bot):
    bot.remove_command("help")  # discord.py's own
    for command in (updates, ping, help):
        bot.add_command(command)
