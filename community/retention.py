import asyncio
import time
import logging
import sqlite3

import discord
from discord import app_commands
from discord.ext import commands, tasks
from database.storage import _connection
from security.file_checks import tidy as tidy_file_reports
from security.scam_links import REPORT_DAYS


KEEP_DAYS = 90
log = logging.getLogger(__name__)


def departures(root, change=None, *values):
    with _connection(root) as db:
        db.execute("CREATE TABLE IF NOT EXISTS departures(guild INTEGER PRIMARY KEY, left_at INTEGER NOT NULL)")
        if change:
            db.execute(change, values)
        return dict(db.execute("SELECT guild,left_at FROM departures"))


def expire_activity(root, policies, now):
    with _connection(root) as db:
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='activity_daily'"
        ).fetchone():
            db.execute("DELETE FROM activity_daily WHERE day<?", (now // 86400 - 89,))
            for guild, days in policies:
                if isinstance(days, int) and 1 <= days < 90:
                    db.execute(
                        "DELETE FROM activity_daily WHERE guild=? AND day<?",
                        (guild, now // 86400 - days + 1),
                    )
        for guild, days in policies:
            if isinstance(days, int) and 1 <= days <= 3650:
                db.execute(
                    "DELETE FROM activity WHERE guild=? AND last<?",
                    (guild, now - days * 86400),
                )

        if db.execute("SELECT 1 FROM sqlite_master WHERE name='scam_reports'").fetchone():
            db.execute("DELETE FROM scam_reports WHERE created<=?", (now - REPORT_DAYS * 86400,))
            db.execute("DELETE FROM scam_links WHERE source='review' AND expires<=?", (now,))
        tidy_file_reports(db, now)


class Retention(commands.Cog):
    def __init__(self, bot, root):
        self.bot = bot
        self.root = root
        self.moving = asyncio.Lock()

    async def cog_load(self):
        self.sweep.start()

    def cog_unload(self):
        self.sweep.cancel()

    @tasks.loop(hours=6)
    async def sweep(self):
        policies = [
            (guild.id, self.bot.community.config(guild.id).get("activity_days"))
            for guild in self.bot.guilds
        ]
        try:
            await asyncio.to_thread(
                expire_activity, self.root, policies, int(time.time())
            )
        except (sqlite3.Error, OSError):
            log.warning("Activity or scam record retention sweep failed.")
        try:
            await self.settle()
        except (sqlite3.Error, OSError):
            log.warning("Settings of servers Actualic left couldn't be checked. It will be tried again.")

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        async with self.moving:
            if self.bot.get_guild(guild.id) is None:
                await self.note_departure(guild.id)

    async def note_departure(self, guild_id):
        await asyncio.to_thread(departures, self.root, "INSERT OR IGNORE INTO departures VALUES(?,?)", guild_id, int(time.time()))

    async def returned(self, guild):
        async with self.moving:
            if guild.id not in await asyncio.to_thread(departures, self.root):
                return False
            await asyncio.to_thread(departures, self.root, "DELETE FROM departures WHERE guild=?", guild.id)
            return True

    async def settle(self):
        left = await asyncio.to_thread(departures, self.root)
        for guild_id in left:
            if (guild := self.bot.get_guild(guild_id)) and await self.returned(guild):
                await self.bot.get_cog("Personas").restore(guild)
        for key in {*self.bot.community.state.data, *self.bot.protection.state.data, *self.bot.honeypot.settings.data}:
            if key.isdecimal() and int(key) not in left and self.bot.get_guild(int(key)) is None:
                await self.note_departure(int(key))
        for guild_id, at in left.items():
            if time.time() - at < KEEP_DAYS * 86400:
                continue
            async with self.moving:
                if self.bot.get_guild(guild_id) is None:
                    await self.forget(discord.Object(guild_id))

    async def forget(self, guild):
        for cog in list(self.bot.cogs.values()):
            if forget := getattr(cog, "forget_server", None):
                await forget(guild)
        await asyncio.to_thread(departures, self.root, "DELETE FROM departures WHERE guild=?", guild.id)

    @sweep.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()

    @commands.hybrid_command(
        description="Set inactive XP retention in days. Zero keeps existing and future XP indefinitely."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @app_commands.describe(days="Days without activity before XP goes, up to 3650. 0 keeps it for good")
    async def activityretention(self, ctx, days: commands.Range[int, 0, 3650]):
        if not 0 <= days <= 3650:
            raise commands.BadArgument("Choose 0–3650 days.")
        await asyncio.to_thread(
            self.bot.community.change, ctx.guild.id, activity_days=days
        )
        await ctx.send(
            f"Inactive XP expires after {days} days."
            if days
            else "Inactive XP is kept indefinitely."
        )
