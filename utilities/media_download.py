import asyncio
import json
import logging
import math
import os
import re
import time
from io import BytesIO
from urllib.parse import urlsplit, urlunsplit

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from core.application_emojis import prefix
from core.command_ui import BriefUsageError, safe

log = logging.getLogger(__name__)

MODULE = "downloads"
MAX_LINK = 300
HARD_CAP = 25 * 1024 * 1024
CONCURRENT_JOBS = 2
QUEUE_WAIT = 5.0
JOB_TIMEOUT = 60.0
PICKER_ITEMS = 4
QUALITIES = ("720", "480", "360", "240")
USER_COOLDOWN = 20.0
CHUNK = 64 * 1024
MAX_API_REPLY = 64 * 1024
MAX_CAPTION = 600
USER_AGENT = "Actualic-MediaDownload/1.0"

TIKTOK_HOSTS = {"tiktok.com", "www.tiktok.com", "m.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"}
INSTAGRAM_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}
X_HOSTS = {"x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}
TIKTOK_PATH = re.compile(r"/@[\w.\-]{1,40}/(?:video|photo)/\d{5,25}/?")
TIKTOK_SHORT = re.compile(r"/(?:t/)?[A-Za-z0-9]{5,16}/?")
X_PATH = re.compile(r"/(\w{1,20}|i/web)/status/(\d{1,20})(/(?:photo|video)/[1-9])?(?:/mediaviewer)?/?", re.A | re.I)
INSTAGRAM_PATH = re.compile(r"/(?:[\w.]{1,30}/)?(?:p|reel|reels|tv)/[A-Za-z0-9_\-]{5,40}/?")
INSTAGRAM_SHARE = re.compile(r"/share/(?:(?:p|reel|reels|tv)/)?[A-Za-z0-9_\-]{5,40}/?")
INSTAGRAM_VIDEO = re.compile(r"/(?:reel|reels|tv)/")
SMALLER_NAME = re.compile(r"_(\d{3})p\.mp4$")
PICTURE_NAME = re.compile(r"\.(jpe?g|png|webp)$", re.I)
VIDEO_NAME = re.compile(r"\.(mp4|webm|mov)$", re.I)
SOUND_NAME = re.compile(r"\.(mp3|m4a|opus)$", re.I)
LINK_IN_TEXT = re.compile(r"https://[^\s<>()\"']{8,300}")

ERRORS = (
    ("content.post.private", "That post is private. Only public posts can be downloaded."),
    ("content.post.age", "That post is age-restricted, so it can't be downloaded."),
    ("content.post.unavailable", "That post is unavailable or was deleted."),
    ("content.video.region", "That post isn't available in the download server's region."),
    ("content.too_long", "That video is too long to download."),
    ("content", "That post can't be downloaded. It may be private, restricted or removed."),
    ("link", "That link isn't a supported TikTok, Instagram or X post."),
    ("service", "That service isn't supported."),
    ("rate_exceeded", "The download server is busy. Try again in a minute."),
    ("fetch.empty", "Couldn't find a video or picture in that post."),
    ("fetch", "The download server couldn't fetch that post. Try again later."),
    ("auth", "Media downloads aren't set up correctly on this Actualic instance."),
)


class DownloadError(BriefUsageError):
    pass


class TooBig(DownloadError):
    def __init__(self, limit, size=None):
        megabyte = 1024 * 1024
        what = f"{math.ceil(size / megabyte)} MB, over" if size else "larger than"
        super().__init__(f"That post is {what} this server's {limit // megabyte} MB upload limit.")


def configured():
    base, key = os.getenv("ACTUALIC_COBALT_URL", "").strip(), os.getenv("ACTUALIC_COBALT_KEY", "").strip()
    if not base or not key:
        return None
    parts = urlsplit(base)
    loopback = parts.hostname in {"127.0.0.1", "localhost", "::1"}
    if (parts.scheme != "https" and not (parts.scheme == "http" and loopback)) or parts.username or parts.password:
        log.warning("Media downloads disabled: ACTUALIC_COBALT_URL must be https, or http on loopback.")
        return None
    if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}", key):
        log.warning("Media downloads disabled: ACTUALIC_COBALT_KEY is not a UUIDv4 key.")
        return None
    return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/") + "/", "", "")), key


def canonical_link(text):
    link = (text or "").strip().strip("<>")
    if len(link) > MAX_LINK or any(c.isspace() for c in link):
        raise DownloadError("Share one TikTok, Instagram or X post link.")
    parts = urlsplit(link)
    host = (parts.hostname or "").lower().rstrip(".")
    if (
        parts.scheme != "https" or parts.username or parts.password
        or parts.port not in (None, 443)
    ):
        raise DownloadError("Use an https TikTok, Instagram or X post link.")
    path = parts.path or "/"
    if host in TIKTOK_HOSTS:
        short = host in {"vm.tiktok.com", "vt.tiktok.com"} or path.startswith("/t/")
        if not (TIKTOK_SHORT if short else TIKTOK_PATH).fullmatch(path):
            raise DownloadError("Use a link to a single TikTok post.")
    elif host in INSTAGRAM_HOSTS:
        if not (INSTAGRAM_SHARE.fullmatch(path) or INSTAGRAM_PATH.fullmatch(path)):
            raise DownloadError("Use a link to a single Instagram post or reel.")
    elif host in X_HOSTS:
        if not (post := X_PATH.fullmatch(path)):
            raise DownloadError("Use a link to a single X post.")
        host, path = "x.com", f"/{'i' if post[1].lower() == 'i/web' else post[1]}/status/{post[2]}{post[3] or ''}"
    else:
        raise DownloadError("Only TikTok, Instagram and X post links are supported.")
    return urlunsplit(("https", host, path, "", ""))


def link_in_message(text):
    for match in LINK_IN_TEXT.finditer(text or ""):
        try:
            return canonical_link(match.group(0).rstrip(".,!?)"))
        except DownloadError:
            continue
    raise DownloadError("That message has no TikTok, Instagram or X post link.")


def explain(code):
    code = str(code or "").removeprefix("error.api.")
    return next((text for prefix, text in ERRORS if code.startswith(prefix)),
                "That post couldn't be downloaded.")


def safe_filename(name, index=0, kind="video"):
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or ""))[:80].strip("._") or f"media_{index + 1}"
    if not re.search(r"\.(mp4|webm|mov|jpg|jpeg|png|webp|gif|mp3|m4a|opus)$", stem, re.I):
        stem += {"photo": ".jpg", "gif": ".gif"}.get(kind, ".mp4")
    return stem


def clock(seconds):
    minutes, seconds = divmod(max(1, round(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def number(value, top):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < top else None


def app(link):
    host = urlsplit(link).hostname
    return ("app_tiktok", "TikTok") if host in TIKTOK_HOSTS else ("app_x", "X") if host in X_HOSTS else ("app_instagram", "Instagram")


def download_card(link, post, files, user):
    post = post if isinstance(post, dict) else {}
    parts = [discord.ui.TextDisplay("### " + prefix(*app(link)))]
    creator, caption = (str(post.get(key) or "").strip() for key in ("creator", "caption"))
    about = [f"**@{safe(creator, 60)}**"] if creator else []
    if caption:
        about.append(safe(re.sub(r"\s*\n\s*\n\s*", "\n\n", caption), MAX_CAPTION))
    if about:
        parts.append(discord.ui.TextDisplay("\n".join(about)))
    names = [file.filename for file in files]
    shown = [discord.MediaGalleryItem(f"attachment://{name}") for name in names if not SOUND_NAME.search(name)]
    if shown:
        parts.append(discord.ui.MediaGallery(*shown))
    parts.extend(discord.ui.File(f"attachment://{name}") for name in names if SOUND_NAME.search(name))
    details = []
    if (length := number(post.get("duration"), 24 * 3600)) and any(VIDEO_NAME.search(name) for name in names):
        details.append(clock(length))
    if smaller := next(filter(None, map(SMALLER_NAME.search, names)), None):
        details.append(f"{smaller[1]}p to fit this server")
    if made := number(post.get("created"), 2 ** 32):
        details.append(f"Posted <t:{int(made)}:D>")
    details.append("Downloaded with Cobalt")
    parts.append(discord.ui.TextDisplay(f"-# {' · '.join(details)}\n-# [Original post](<{link}>) · Shared by {user.mention}"))
    card = discord.ui.LayoutView(timeout=None)
    card.add_item(discord.ui.Container(*parts))
    return card


class MediaDownloads(commands.Cog, name="Media downloads"):
    def __init__(self, bot):
        self.bot = bot
        self.slots = asyncio.Semaphore(CONCURRENT_JOBS)
        self.recent = {}
        self.http = None
        self.menu = app_commands.ContextMenu(
            name="Download media", callback=self.context_download,
            allowed_contexts=app_commands.AppCommandContext(guild=True),
            allowed_installs=app_commands.AppInstallationType(guild=True),
        )

    async def cog_load(self):
        self.bot.tree.add_command(self.menu)

    async def cog_unload(self):
        self.bot.tree.remove_command(self.menu.name, type=self.menu.type)
        if self.http is not None:
            await self.http.close()

    def session(self):
        if self.http is None or self.http.closed:
            self.http = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=JOB_TIMEOUT, sock_connect=10, sock_read=20),
                headers={"User-Agent": USER_AGENT},
                trust_env=False,
            )
        return self.http

    def check_access(self, guild, channel):
        if guild is None:
            raise DownloadError("Use this in a server.")
        if not self.bot.community.enabled(guild.id, MODULE):
            raise DownloadError("Media downloads are off in this server. The owner can turn them on with the downloads module.")
        if configured() is None:
            raise DownloadError("Media downloads aren't available on this Actualic instance yet.")
        perms = channel.permissions_for(guild.me)
        if not (perms.send_messages and perms.attach_files):
            raise DownloadError("Actualic needs Send Messages and Attach Files in this channel.")

    def check(self, guild, user, channel):
        self.check_access(guild, channel)
        now = time.monotonic()
        self.recent = {uid: at for uid, at in self.recent.items() if now - at < USER_COOLDOWN}
        if user.id in self.recent:
            raise DownloadError(f"Wait {int(USER_COOLDOWN - (now - self.recent[user.id])) + 1} seconds before another download.")
        self.recent[user.id] = now

    async def fetch(self, link, limit, adult=False):
        too_big, seen = None, set()
        for quality in QUALITIES:
            try:
                data = await self.ask(link, quality)
                name = data.get("filename")
                if too_big and (not name or name in seen):
                    break
                seen.add(name)
                post = data.get("post")
                if not adult and isinstance(post, dict) and post.get("sensitive"):
                    raise DownloadError("X marks that post as sensitive, so it can only be shared in an age-restricted channel.")
                return await self.files(link, data, limit), post
            except TooBig as error:
                too_big = too_big or error
            except DownloadError:
                if too_big:
                    break
                raise
        raise too_big

    async def ask(self, link, quality):
        base, key = configured()
        http = self.session()
        body = {"url": link, "videoQuality": quality, "filenameStyle": "basic",
                "alwaysProxy": True, "localProcessing": "disabled", "disableMetadata": True}
        async with http.post(base, json=body, allow_redirects=False, headers={
            "Accept": "application/json", "Authorization": f"Api-Key {key}",
        }) as response:
            if response.content_length and response.content_length > MAX_API_REPLY:
                raise DownloadError("The download server sent an unexpected reply.")
            raw = bytearray()
            async for chunk in response.content.iter_chunked(CHUNK):
                if len(raw) + len(chunk) > MAX_API_REPLY:
                    raise DownloadError("The download server sent an unexpected reply.")
                raw.extend(chunk)
            try:
                data = json.loads(raw)
            except ValueError:
                raise DownloadError("The download server sent an unexpected reply.") from None
        return data if isinstance(data, dict) else {}

    async def files(self, link, data, limit):
        origin, http = urlsplit(configured()[0]), self.session()
        status = data.get("status")
        if status == "error":
            raise DownloadError(explain((data.get("error") or {}).get("code")))
        if status in ("tunnel", "redirect"):
            items = [(data.get("url"), data.get("filename"), "video")]
            post = data.get("post")
            video = INSTAGRAM_VIDEO.search(urlsplit(link).path) or (
                INSTAGRAM_SHARE.fullmatch(urlsplit(link).path) and isinstance(post, dict) and post.get("duration"))
            if video and PICTURE_NAME.search(str(data.get("filename") or "")):
                raise DownloadError("Instagram only gave the cover picture for that reel, not the video. Try again later.")
        elif status == "picker":
            items = [(item.get("url"), None, item.get("type")) for item in (data.get("picker") or [])[:PICKER_ITEMS]
                     if isinstance(item, dict)]
        else:
            raise DownloadError("That post couldn't be downloaded.")
        files, total = [], 0
        for index, (url, name, kind) in enumerate(items):
            parts = urlsplit(url if isinstance(url, str) else "")
            if (parts.scheme, parts.netloc) != (origin.scheme, origin.netloc) or parts.username or parts.password:
                raise DownloadError("The download server sent an unexpected reply.")
            data = await self.stream(http, url, limit - total)
            total += len(data)
            files.append(discord.File(BytesIO(data), filename=safe_filename(name, index, kind)))
        if not files:
            raise DownloadError("That post has nothing to download.")
        return files

    async def stream(self, http, url, limit):
        async with http.get(url, allow_redirects=False) as response:
            if response.status != 200:
                raise DownloadError("The download server couldn't fetch that post. Try again later.")
            if response.content_length and response.content_length > limit:
                raise TooBig(limit, response.content_length)
            buffer = bytearray()
            async for chunk in response.content.iter_chunked(CHUNK):
                buffer += chunk
                if len(buffer) > limit:
                    raise TooBig(limit)
            return bytes(buffer)

    async def run(self, guild, user, channel, link, send):
        self.check(guild, user, channel)
        link = canonical_link(link)
        limit = min(HARD_CAP, getattr(guild, "filesize_limit", 10 * 1024 * 1024))
        try:
            await asyncio.wait_for(self.slots.acquire(), QUEUE_WAIT)
        except TimeoutError:
            raise DownloadError("Actualic is busy with other downloads. Try again in a minute.") from None
        try:
            async with asyncio.timeout(JOB_TIMEOUT):
                files, post = await self.fetch(link, limit, channel.is_nsfw())
                self.check_access(guild, channel)
                await send(view=download_card(link, post, files, user), files=files,
                           allowed_mentions=discord.AllowedMentions.none())
        except TimeoutError:
            raise DownloadError("The download took too long and was stopped.") from None
        except aiohttp.ClientError:
            raise DownloadError("The download server couldn't be reached. Try again later.") from None
        finally:
            self.slots.release()

    @commands.hybrid_command(name="download", aliases=["dl"], description="Download a public TikTok, Instagram or X post.")
    @commands.guild_only()
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    @app_commands.describe(link="A link to a public TikTok, Instagram or X post")
    async def download(self, ctx, link: str):
        """Download a public TikTok, Instagram or X post and share it here with a link to the original."""
        if ctx.interaction is not None:
            await ctx.defer()
        await self.run(ctx.guild, ctx.author, ctx.channel, link, ctx.send)

    async def context_download(self, interaction: discord.Interaction, message: discord.Message):
        try:
            self.check_access(interaction.guild, interaction.channel)
            link = link_in_message(message.content)
        except DownloadError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        try:
            await self.run(interaction.guild, interaction.user, interaction.channel, link,
                           interaction.followup.send)
        except DownloadError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return

