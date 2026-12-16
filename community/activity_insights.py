"""Server activity counts, and the insights, Server Wrapped and server activity commands."""

import asyncio
import json
import sqlite3
import time
from collections import Counter
from datetime import datetime, timezone, timedelta
from weakref import WeakValueDictionary

import discord
from discord.ext import tasks, commands

from community.settings import owner
from core.application_emojis import prefix
from core.command_ui import safe, card, field, UsageError
from core.theme import COMMUNITY
from database.storage import _connection


def activity_summary(root, guild_id, day=None):
    day = int(time.time()) // 86400 if day is None else day
    with _connection(root) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='activity_daily'"
        ).fetchone():
            return {"periods": [], "daily": []}
        rows = dict(
            db.execute(
                """SELECT day,sum(xp)/10 FROM activity_daily
            WHERE guild=? AND day BETWEEN ? AND ? GROUP BY day""",
                (guild_id, day - 89, day),
            )
        )
        periods = [
            {"days": days, "members": members, "awards": awards}
            for days in (7, 30, 90)
            for members, awards in [
                db.execute(
                    """SELECT count(DISTINCT member),coalesce(sum(xp)/10,0)
                FROM activity_daily WHERE guild=? AND day BETWEEN ? AND ?""",
                    (guild_id, day - days + 1, day),
                ).fetchone()
            ]
        ]
    return {
        "periods": periods,
        "daily": [
            {"day": stamp, "awards": rows.get(stamp, 0)}
            for stamp in range(day - 89, day + 1)
        ],
    }


def activity_insights(root, guild, *, now=None):
    end = int(time.time() if now is None else now) // 3600
    with _connection(root) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='community_insights'").fetchone():
            return None
        totals = {}
        for days in (7, 30):
            rows = db.execute(
                "SELECT kind,sum(count) FROM community_insights WHERE guild=? AND hour>=? GROUP BY kind",
                (guild, end - days * 24 + 1),
            )
            totals[str(days)] = dict(rows)
        peak = db.execute(
            """SELECT hour % 24, SUM(count) AS total FROM community_insights
               WHERE guild=? AND hour>=? AND kind='messages' GROUP BY hour % 24 ORDER BY total DESC LIMIT 1""",
            (guild, end - 719),
        ).fetchone()
        channels = db.execute(
            """SELECT channel,SUM(count) AS total FROM community_insights
               WHERE guild=? AND hour>=? AND kind='messages' GROUP BY channel ORDER BY total DESC LIMIT 20""",
            (guild, end - 719),
        ).fetchall()
    return {"periods": totals, "peak_hour": peak[0] if peak else None, "channels": channels}


def monthly_activity(root, guild, *, now=None):
    now = now or datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    previous = (start - timedelta(days=1)).replace(day=1)
    first, prior, today = (int(day.timestamp()) // 86400 for day in (start, previous, now))
    with _connection(root) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='activity_daily'").fetchone():
            return None
        members, awards = db.execute(
            "SELECT count(DISTINCT member), coalesce(sum(xp)/10,0) FROM activity_daily WHERE guild=? AND day BETWEEN ? AND ?",
            (guild, first, today),
        ).fetchone()
        before = db.execute(
            "SELECT coalesce(sum(xp)/10,0) FROM activity_daily WHERE guild=? AND day >= ? AND day < ?",
            (guild, prior, first),
        ).fetchone()[0]
        best = db.execute(
            """SELECT day, sum(xp)/10 AS awards FROM activity_daily WHERE guild=? AND day BETWEEN ? AND ?
               GROUP BY day ORDER BY awards DESC, day LIMIT 1""", (guild, first, today),
        ).fetchone()
        active_days = db.execute(
            "SELECT count(DISTINCT day) FROM activity_daily WHERE guild=? AND day BETWEEN ? AND ?",
            (guild, first, today),
        ).fetchone()[0]
    return dict(active_days=active_days, month=start.strftime("%B %Y"), members=members, awards=awards,
                previous=before, busiest=list(best) if best else None)


def install_insights(bot, root, svc):
    pending = Counter()
    insight_workers = WeakValueDictionary()

    def count_insight(guild, kind, amount=1, channel=0):
        if svc.config(guild.id).get("insights") is True and len(pending) < 8192:
            pending[guild.id, int(time.time()) // 3600, kind, channel] += amount

    async def insight_message(message):
        guild, channel = message.guild, message.channel
        if guild and not message.author.bot and isinstance(channel, discord.TextChannel) and channel.permissions_for(guild.default_role).view_channel:
            count_insight(guild, "messages", channel=channel.id)

    async def insight_join(member):
        if not member.bot:
            count_insight(member.guild, "joins")

    async def insight_leave(member):
        if not member.bot:
            count_insight(member.guild, "leaves")

    def write_insights(rows):
        with _connection(root) as db:
            db.execute("BEGIN IMMEDIATE")
            enabled = {}
            def opted_in(guild):
                if guild not in enabled:
                    row = db.execute("SELECT value FROM state WHERE collection='community_settings.json' AND record_key=?",
                                     (str(guild),)).fetchone()
                    enabled[guild] = bool(row and json.loads(row[0]).get("insights") is True)
                return enabled[guild]
            db.executemany(
                """INSERT INTO community_insights VALUES(?,?,?,?,?)
                   ON CONFLICT(guild,hour,kind,channel) DO UPDATE SET count=count+excluded.count""",
                (row for row in rows if opted_in(row[0])),
            )
            db.execute("DELETE FROM community_insights WHERE hour<?", (int(time.time()) // 3600 - 744,))

    @tasks.loop(minutes=5)
    async def insight_flush():
        for guild in bot.guilds:
            if not guild.unavailable and svc.config(guild.id).get("insights") is True:
                voice = sum(not user.bot for ch in guild.voice_channels for user in ch.members
                            if ch.permissions_for(guild.default_role).view_channel)
                if voice:
                    count_insight(guild, "voice_minutes", voice * 5)
        await save_pending()

    @insight_flush.after_loop
    async def save_before_stopping():
        # Counts wait up to five minutes to be saved, so a restart mustn't lose them.
        if pending and insight_flush.is_being_cancelled():
            await save_pending()

    async def save_pending():
        snapshot = pending.copy()
        for key in snapshot:
            pending.pop(key, None)
        try:
            work = asyncio.create_task(asyncio.to_thread(
                write_insights, [(g, h, k, c, n) for (g,h,k,c),n in snapshot.items()
                                 if svc.config(g).get("insights") is True],
            ))
            await asyncio.shield(work)
        except asyncio.CancelledError:
            await work
            raise
        except (OSError, sqlite3.Error):
            for key, count in snapshot.items():
                if len(pending) < 8192:
                    pending[key] += count

    async def start_insights():
        if not insight_flush.is_running():
            insight_flush.start()

    async def clear_insights(guild):
        for key in list(pending):
            if key[0] == guild.id:
                pending.pop(key, None)
        def delete():
            with _connection(root) as db:
                db.execute("DELETE FROM community_insights WHERE guild=?", (guild.id,))
        await asyncio.to_thread(delete)

    bot.insight_flush = insight_flush
    bot.add_listener(start_insights, "on_ready")
    bot.add_listener(insight_message, "on_message")
    bot.add_listener(insight_join, "on_member_join")
    bot.add_listener(insight_leave, "on_member_remove")
    bot.add_listener(clear_insights, "on_guild_remove")

    @bot.command(help="Server owner: enable aggregate channel, member growth and approximate voice statistics, or turn them off and clear them.")
    @commands.guild_only()
    @commands.check(owner)
    async def insights(ctx, mode: str = "status"):
        mode = mode.casefold()
        if mode not in {"on", "off", "status"}:
            raise UsageError("Use on, off or status.")
        if mode != "status":
            async with insight_workers.setdefault(ctx.guild.id, asyncio.Lock()):
                if not owner(ctx):
                    raise commands.CheckFailure("Server owner access is required.")
                await asyncio.to_thread(svc.change, ctx.guild.id, insights=mode == "on")
                if mode == "off":
                    await clear_insights(ctx.guild)
        enabled = svc.config(ctx.guild.id).get("insights") is True
        await ctx.send("Insights are on. Counts from public channels and server join totals are kept for up to 31 days." if enabled
                       else "Insights are off.")

    @bot.command(help="See this month’s community activity milestones from the Levels module.")
    @commands.guild_only()
    @commands.cooldown(2, 15, commands.BucketType.user)
    async def serverwrapped(ctx):
        if not svc.enabled(ctx.guild.id, "levels"):
            raise UsageError("Server Wrapped uses Levels, which is turned off in this server. An administrator can turn it on with `?modules levels on`.")
        stats = await asyncio.to_thread(monthly_activity, root, ctx.guild.id)
        title = prefix("starboard_featured", "Server Wrapped", limit=256)
        if not stats or not stats["awards"]:
            await ctx.send(embed=card(title, "No qualifying Levels activity this month yet.", colour=COMMUNITY))
            return
        awards, previous = stats["awards"], stats["previous"]
        embed = card(title, f"**{safe(ctx.guild.name, 100)}** · {stats['month']}\n\n"
                     f"**{awards:,} XP awards** across **{stats['members']:,} active members**"
                     f"\n-# {previous:,} awards last month", colour=COMMUNITY)
        if getattr(ctx.guild, "icon", None):
            embed.set_thumbnail(url=ctx.guild.icon.url)
        if stats["busiest"]:
            day, total = stats["busiest"]
            field(embed, "Peak day", f"<t:{day * 86400}:D> · `{total:,}` awards", inline=False)
        if active_days := stats.get("active_days", 0):
            embed.description += f" · {active_days:,} active days this month"
        await ctx.send(embed=embed)

    @bot.command(help="Compare aggregate server XP activity over 7, 30 and 90 days.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.cooldown(1, 15, commands.BucketType.guild)
    async def serveractivity(ctx):
        if not svc.enabled(ctx.guild.id, "levels"):
            raise UsageError("Activity isn't being counted, because Levels is turned off in this server. An administrator can turn it on with `?modules levels on`.")
        summary = await asyncio.to_thread(activity_summary, root, ctx.guild.id)
        embed = card(
            prefix("diag_latency", "Server activity", limit=256),
            safe(ctx.guild.name, 100),
            colour=COMMUNITY,
        )
        for row in summary["periods"]:
            field(embed, f"{row['days']} days",
                  f"**{row['awards']:,}** XP awards\n**{row['members']:,}** active members")
        values = [row["awards"] for row in summary["daily"][-30:]]
        peak = max(values, default=0)
        if peak:
            graph = "".join(
                "·" if not value else "▁▂▃▄▅▆▇█"[min(7, value * 8 // peak)]
                for value in values
            )
            field(embed, "Daily XP awards · Past 30 days", f"`{graph}`\n-# UTC · Peak {peak:,} awards", inline=False)
        else:
            embed.description += "\n-# No qualifying XP activity in the past 30 days."
        await ctx.send(embed=embed)
