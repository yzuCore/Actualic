"""Actualic's status line: idle, with a short line that changes every few minutes."""

import asyncio
import inspect
import logging
import math
import sqlite3
import time

import discord
from discord.ext import commands, tasks

from core.command_ui import public_command

log = logging.getLogger(__name__)
MINUTES = 3


async def scrobbles(bot):
    """Today's scrobbles, in UTC, by everyone who turned on the listening index."""
    index = getattr(getattr(bot, "lastfm_service", None), "index", None)
    if index is None:
        return None
    now = int(time.time())
    try:
        plays = await asyncio.to_thread(index.plays_since, now - now % 86400)
    except (sqlite3.Error, OSError):
        log.info("Today's scrobbles couldn't be counted just now.")
        return None
    return f"🎵 scrobbles today: {plays:,}" if plays else None


def citrus(bot):
    """Only claimed while Citrus is running scripts on this bot."""
    return "🍊 powered by citrus" if getattr(bot.get_cog("Citrus"), "scripts", None) else None


def latency(bot):
    return f"⚡ latency: {round(bot.latency * 1000)} ms" if math.isfinite(bot.latency) else None


def command_count(bot):
    """The same commands the help menu and the website list."""
    return f"🧩 {sum(map(public_command, bot.walk_commands())):,} commands available"


def servers(bot):
    count = len(bot.guilds)
    return f"🌐 serving {count:,} server{'' if count == 1 else 's'}" if count else None


LINES = (
    lambda bot: "🔗 actualic.net",
    scrobbles,
    citrus,
    lambda bot: "👁️ the machine is watching",
    latency,
    command_count,
    servers,
)


class Presence(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.turn = 0

    async def show(self):
        # A line with nothing true to say gives its turn to the next one. The first always has something.
        for _ in LINES:
            text = LINES[self.turn % len(LINES)](self.bot)
            if inspect.isawaitable(text):
                text = await text
            if text:
                break
            self.turn += 1
        try:
            await self.bot.change_presence(status=discord.Status.idle,
                                           activity=discord.CustomActivity(text))
        except (discord.DiscordException, OSError, AttributeError):  # Reconnecting; the next turn tries again.
            log.info("The status line couldn't be changed just now.")

    @commands.Cog.listener()
    async def on_ready(self):
        await self.show()  # A new Discord session starts without a status.
        if not self.rotate.is_running():
            self.rotate.start()

    async def cog_unload(self):
        self.rotate.cancel()

    @tasks.loop(minutes=MINUTES)
    async def rotate(self):
        if self.rotate.current_loop and self.bot.is_ready():
            self.turn += 1
            await self.show()
