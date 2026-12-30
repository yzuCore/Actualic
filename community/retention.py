import asyncio
import time
import logging
import sqlite3

from discord import app_commands
from discord.ext import commands, tasks
from database.storage import _connection
from security.file_checks import tidy as tidy_file_reports
from security.scam_links import REPORT_DAYS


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
            logging.getLogger(__name__).warning("Activity or scam record retention sweep failed.")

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
