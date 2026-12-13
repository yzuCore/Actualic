"""Commands for countdowns and media recognition."""

import asyncio
import os
import logging
import sqlite3
from datetime import datetime, timezone
from urllib.parse import urlsplit

import aiohttp
import discord
from discord.ext import commands, tasks
from core.paths import RUNTIME
from database.storage import _connection
from core import metrics, theme


def countdown_jobs(root, *, schedule=None, now=None, finish=None):
    with _connection(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS newyear_jobs (
            channel INTEGER PRIMARY KEY, message INTEGER NOT NULL, due INTEGER NOT NULL,
            next_attempt INTEGER NOT NULL)""")
        db.execute(
            "CREATE INDEX IF NOT EXISTS newyear_due ON newyear_jobs(next_attempt)"
        )
        if schedule is not None:
            channel, message, due = schedule
            db.execute(
                """INSERT INTO newyear_jobs VALUES (?, ?, ?, ?)
                   ON CONFLICT(channel) DO UPDATE SET message=excluded.message,due=excluded.due,next_attempt=excluded.next_attempt
                   WHERE excluded.due>newyear_jobs.due OR
                   (excluded.due=newyear_jobs.due AND excluded.message>newyear_jobs.message)""",
                (channel, message, due, due),
            )
            return
        if finish is not None:
            channel, message, retry_at = finish
            if retry_at is None:
                db.execute(
                    "DELETE FROM newyear_jobs WHERE channel=? AND message=?",
                    (channel, message),
                )
            else:
                db.execute(
                    "UPDATE newyear_jobs SET next_attempt=? WHERE channel=? AND message=?",
                    (retry_at, channel, message),
                )
            return
        return db.execute(
            """SELECT channel,message,due FROM newyear_jobs
                             WHERE next_attempt<=? ORDER BY next_attempt LIMIT 20""",
            (now,),
        ).fetchall()


async def deliver_countdowns(bot, root, now):
    success = True
    for channel, message, due in await asyncio.to_thread(countdown_jobs, root, now=now):
        target = datetime.fromtimestamp(due, timezone.utc)
        greeting = discord.Embed(
            title="Happy New Year! 🎉",
            description=f"Welcome to **{target.year}**!",
            colour=theme.SUCCESS,
            timestamp=target,
        )
        retry = None
        if now - due < 86400:
            try:
                room = bot.get_partial_messageable(channel)
                await asyncio.wait_for(
                    room.get_partial_message(message).edit(embed=greeting), timeout=5
                )
            except (discord.NotFound, discord.Forbidden):
                pass
            except (discord.HTTPException, OSError, TimeoutError, aiohttp.ClientError):
                retry = now + 300
                success = False
        await asyncio.to_thread(countdown_jobs, root, finish=(channel, message, retry))
    return success


def install_countdowns(bot, root):
    @tasks.loop(seconds=30, reconnect=True)
    async def sweep():
        try:
            success = await deliver_countdowns(
                bot, root, int(discord.utils.utcnow().timestamp())
            )
        except (sqlite3.Error, OSError, RuntimeError):
            success = False
            logging.getLogger(__name__).warning(
                "Could not process scheduled New Year greetings."
            )

        metrics.event("newyear_worker_success" if success else "newyear_worker_error")

    async def ready():
        if not sweep.is_running():
            sweep.start()

    bot.newyear_worker = sweep
    bot.add_listener(ready, "on_ready")


@commands.command(name="newyear", help="Countdown to the New Year")
@commands.max_concurrency(1, per=commands.BucketType.channel, wait=False)
@commands.cooldown(1, 15, commands.BucketType.channel)
async def newyear(ctx):
    now = discord.utils.utcnow()
    target = datetime(now.year + 1, 1, 1, tzinfo=timezone.utc)
    embed = discord.Embed(
        title=f"New Year's Countdown • {target.year}",
        description=(
            f"**{discord.utils.format_dt(target, 'R')}**\n"
            f"Until midnight on 1 January {target.year} (UTC).\n\n"
            f"{discord.utils.format_dt(target, 'F')}"
        ),
        colour=theme.INFORMATION,
        timestamp=now,
    )
    message = await ctx.send(embed=embed)
    try:
        await asyncio.to_thread(
            countdown_jobs,
            RUNTIME,
            schedule=(message.channel.id, message.id, int(target.timestamp())),
        )
    except (sqlite3.Error, OSError, RuntimeError):
        await ctx.send(
            "The countdown is visible. I couldn’t schedule its midnight greeting."
        )


@commands.command(
    name="shazam", help="Identify a song from a given link, video, or replied message."
)
@commands.cooldown(2, 30, commands.BucketType.member)
@commands.max_concurrency(2, per=commands.BucketType.guild)
async def shazam(ctx, link: str = None):
    if link is None and ctx.message.reference:
        replied_message = await ctx.channel.fetch_message(
            ctx.message.reference.message_id
        )
        if replied_message.attachments:
            link = replied_message.attachments[0].url
        else:
            link = replied_message.content.strip()

    api_key = os.getenv("AUDD_API_KEY")
    if not api_key:
        await ctx.send("Song recognition is not configured.")
        return
    if link and (
        urlsplit(link).scheme not in {"http", "https"} or not urlsplit(link).hostname
    ):
        await ctx.send("Provide a valid HTTP or HTTPS media URL.")
        return
    if not link:
        embed = discord.Embed(
            description="⚠️ Provide a link or a video.", color=theme.ERROR
        )
        await ctx.send(embed=embed)
        return

    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=15)
    ) as session:
        try:
            async with session.post(
                "https://api.audd.io/",
                data={
                    "url": link,
                    "return": "apple_music,spotify",
                    "api_token": api_key,
                },
            ) as response:
                if response.status != 200:
                    embed = discord.Embed(
                        description="⚠️ Failed to connect to the song recognition service. Please try again later.",
                        color=theme.ERROR,
                    )
                    await ctx.send(embed=embed)
                    return

                data = await response.json()

                if not data.get("result"):
                    embed = discord.Embed(
                        description="⚠️ No song could be identified.",
                        color=theme.ERROR,
                    )
                    await ctx.send(embed=embed)
                    return

                result = data["result"]
                title = result.get("title", "Unknown Title")
                artist = result.get("artist", "Unknown Artist")
                album = result.get("album", "Unknown Album")
                release_date = result.get("release_date", "Unknown Release Date")
                spotify_url = (
                    result.get("spotify", {})
                    .get("external_urls", {})
                    .get("spotify", "No Spotify Link")
                )
                apple_music_url = result.get("apple_music", {}).get(
                    "url", "No Apple Music Link"
                )
                album_cover = (
                    result.get("spotify", {}).get("album", {}).get("images") or [{}]
                )[0].get("url", None)

                embed = discord.Embed(
                    description=f"**Title:** {title}\n"
                    f"**Artist:** {artist}\n"
                    f"**Album:** {album}\n"
                    f"**Release Date:** {release_date}\n\n"
                    f"[Listen on Spotify]({spotify_url})\n"
                    f"[Listen on Apple Music]({apple_music_url})",
                    color=theme.ACCENT,
                )
                embed.set_author(name="Shazam - Music Identified")
                if album_cover:
                    embed.set_thumbnail(url=album_cover)

                await ctx.send(embed=embed)

        except Exception as e:
            embed = discord.Embed(
                description=f"⚠️ An unexpected error occurred: {type(e).__name__}",
                color=theme.ERROR,
            )
            await ctx.send(embed=embed)
