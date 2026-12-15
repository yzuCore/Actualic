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
from core.application_emojis import icon, prefix
from core.command_ui import card, embed_text, safe
from lastfm.artwork import dominant_colour, download_artwork, trusted_artwork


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


SHAZAM_ARTWORK_HOSTS = {"i.scdn.co", "is1-ssl.mzstatic.com", "is2-ssl.mzstatic.com",
                       "is3-ssl.mzstatic.com", "is4-ssl.mzstatic.com", "is5-ssl.mzstatic.com"}


def recognition_notice(title, detail, *, emoji="reply_error", colour=theme.ERROR):
    return card(prefix(emoji, title, limit=256), detail, colour=colour)


async def recognition_result(result):
    spotify = result.get("spotify") or {}
    apple = result.get("apple_music") or {}
    images = (spotify.get("album") or {}).get("images") or []
    artwork = next((item["url"] for item in images if isinstance(item, dict)
                    and trusted_artwork(item.get("url"), hosts=SHAZAM_ARTWORK_HOSTS)), None)
    apple_art = (apple.get("artwork") or {}).get("url")
    if not artwork and isinstance(apple_art, str):
        apple_art = apple_art.replace("{w}", "400").replace("{h}", "400")
        if trusted_artwork(apple_art, hosts=SHAZAM_ARTWORK_HOSTS):
            artwork = apple_art
    colour = None
    if artwork:
        try:
            async with asyncio.timeout(2.5):
                data = await download_artwork(artwork, hosts=SHAZAM_ARTWORK_HOSTS)
                if data:
                    colour = await asyncio.to_thread(dominant_colour, data)
        except TimeoutError:
            pass

    title = result.get("title") or "Untitled track"
    description = f"**{safe(result.get('artist') or 'Unknown artist', 150)}**"
    album = result.get("album")
    if isinstance(album, str) and album.strip().casefold() != str(title).strip().casefold() and album.strip():
        description += f"\nFrom *{safe(album, 180)}*"
    if raw_date := result.get("release_date"):
        try:
            released = datetime.fromisoformat(raw_date).replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pass
        else:
            description += f"\n-# Released {discord.utils.format_dt(released, 'D')}"
    embed = card(safe(title, 220), description,
                 colour=theme.MUSIC if colour is None else colour)
    embed.set_author(name="Song identified")
    if artwork:
        embed.set_thumbnail(url=artwork)
    view = discord.ui.View()
    for label, url, host in (
        ("Spotify", (spotify.get("external_urls") or {}).get("spotify"), "open.spotify.com"),
        ("Apple Music", apple.get("url"), "music.apple.com"),
    ):
        if trusted_artwork(url, hosts={host}) and len(url) <= 512:
            view.add_item(discord.ui.Button(label=label, url=url))
    return embed, view if view.children else None


@commands.command(name="shazam", help="Identify a song from a link, attachment or replied-to message.")
@commands.cooldown(2, 30, commands.BucketType.member)
@commands.max_concurrency(2, per=commands.BucketType.guild)
async def shazam(ctx, link: str = None):
    if link is None and getattr(ctx.message, "attachments", ()):
        link = ctx.message.attachments[0].url
    if link is None and ctx.message.reference and ctx.message.reference.message_id:
        try:
            reply = await ctx.channel.fetch_message(ctx.message.reference.message_id)
        except discord.HTTPException:
            await ctx.send(embed=recognition_notice(
                "Couldn’t open that message", "Attach the clip here or paste its media link."
            ))
            return
        link = reply.attachments[0].url if reply.attachments else reply.content.strip()
    if not link:
        await ctx.send(embed=recognition_notice(
            "Add a clip to identify", f"Attach audio or video, reply to a clip, or use `{ctx.clean_prefix}shazam <link>`.",
            emoji="reply_info", colour=theme.INFORMATION,
        ))
        return
    try:
        parsed = urlsplit(link)
        valid = parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password
    except ValueError:
        valid = False
    if not valid:
        await ctx.send(embed=recognition_notice("That link couldn’t be used", "Send a direct HTTP or HTTPS media link."))
        return

    outage = recognition_notice(
        "Song recognition unavailable", "The recognition service isn’t available right now. Try again later."
    )
    if not (api_key := os.getenv("AUDD_API_KEY")):
        await ctx.send(embed=outage)
        return

    loading = str(icon("shazam_loading") or icon("reply_loading") or "")
    progress = await ctx.send(embed=card(
        f"{loading} Listening for a match".strip(), "Checking the clip against known recordings.", colour=theme.MUSIC,
    ))
    embed, view = outage, None
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.post(
                "https://api.audd.io/", data={"url": link, "return": "apple_music,spotify", "api_token": api_key},
            ) as response:
                if response.status == 200:
                    data = await response.json()
                    if data.get("status") == "success":
                        result = data.get("result")
                        if result is None:
                            embed = recognition_notice(
                                "No song found", "Try a clearer section with less talking or background noise.",
                                emoji="music_play", colour=theme.WARNING,
                            )
                        elif isinstance(result, dict):
                            embed, view = await recognition_result(result)
    except (aiohttp.ClientError, TimeoutError, ValueError, AttributeError, TypeError):
        pass
    try:
        me = getattr(ctx.guild, "me", None)
        if me and not ctx.channel.permissions_for(me).embed_links:
            await progress.edit(content=embed_text(embed), embed=None, view=view)
        else:
            await progress.edit(content=None, embed=embed, view=view)
    except discord.NotFound:
        await ctx.send(embed=embed, view=view)


def install(bot, root):
    bot.add_command(newyear)
    install_countdowns(bot, root)
    bot.add_command(shazam)
