import asyncio
import json
import logging
import os
import re
import time
from io import BytesIO
from urllib.parse import urlsplit, urlunsplit

import aiohttp
import discord
from discord.ext import commands

from core import theme
from core.command_ui import BriefUsageError

log = logging.getLogger(__name__)

MODULE = "screenshots"
WIDTH, HEIGHT = 1280, 720
MAX_LINK = 500
MAX_IMAGE = 8 * 1024 * 1024
MAX_LOOKUP = 64 * 1024
CONCURRENT_JOBS = 2
JOB_TIMEOUT = 50.0
API = "https://api.cloudflare.com/client/v4/accounts/{account}/browser-run/screenshot"
NO_ADULT = "https://family.cloudflare-dns.com/dns-query"
NO_MALWARE = "https://security.cloudflare-dns.com/dns-query"
HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})")
PRIVATE_ENDINGS = (".local", ".localhost", ".internal", ".lan", ".test", ".invalid", ".arpa", ".onion")


class ScreenshotError(BriefUsageError):
    pass


def configured():
    account = os.getenv("ACTUALIC_CLOUDFLARE_ACCOUNT", "").strip()
    token = os.getenv("ACTUALIC_CLOUDFLARE_BROWSER_TOKEN", "").strip()
    if not account or not token:
        return None
    if not re.fullmatch(r"[0-9a-f]{32}", account) or not re.fullmatch(r"[\w-]{20,200}", token, re.ASCII):
        log.warning("Screenshots disabled: the Cloudflare account ID or token isn't in the expected format.")
        return None
    return account, token


def website_link(text):
    link = (text or "").strip().strip("<>")
    if not link or len(link) > MAX_LINK or re.search(r"[\s<>\\\x00-\x1f]", link):
        raise ScreenshotError("Give one website link, such as `example.com`.")
    if "://" not in link:
        link = f"https://{link}"
    try:
        parts = urlsplit(link)
        host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        port = parts.port
    except ValueError:
        raise ScreenshotError("That isn't a website link.") from None
    if parts.scheme not in ("http", "https") or parts.username is not None or parts.password is not None:
        raise ScreenshotError("Use a normal http or https link without a username or password in it.")
    if port not in (None, 80, 443) or not HOST.fullmatch(host) or host.endswith(PRIVATE_ENDINGS):
        raise ScreenshotError("Only public websites can be screenshotted.")
    return urlunsplit((parts.scheme, host if port is None else f"{host}:{port}", parts.path or "/", parts.query, "")), host


async def read(response, limit):
    data = bytearray()
    async for chunk in response.content.iter_chunked(64 * 1024):
        data += chunk
        if len(data) > limit:
            raise ScreenshotError("That screenshot came out too large to post.")
    return bytes(data)


class WebScreenshots(commands.Cog, name="Website screenshots"):
    def __init__(self, bot):
        self.bot = bot
        self.slots = asyncio.Semaphore(CONCURRENT_JOBS)
        self.http = None

    async def cog_unload(self):
        if self.http is not None:
            await self.http.close()

    def session(self):
        if self.http is None or self.http.closed:
            self.http = aiohttp.ClientSession(trust_env=False)
        return self.http

    def check_access(self, guild, channel):
        if not self.bot.community.enabled(guild.id, MODULE):
            raise ScreenshotError("Screenshots are off in this server. The owner can turn them on with the screenshots module.")
        if configured() is None:
            raise ScreenshotError("Screenshots aren't available on this Actualic instance yet.")
        perms = channel.permissions_for(guild.me)
        if not (perms.send_messages and perms.embed_links and perms.attach_files):
            raise ScreenshotError("Actualic needs Send Messages, Embed Links and Attach Files in this channel.")

    async def check_site(self, host, adult):
        async with self.session().get(
            NO_MALWARE if adult else NO_ADULT, params={"name": host, "type": "A"},
            headers={"Accept": "application/dns-json"}, allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise ScreenshotError("Actualic couldn't check that site is safe. Try again later.")
            try:
                found = json.loads(await read(response, MAX_LOOKUP))
                status, answers = found["Status"], [item["data"] for item in found.get("Answer") or ()]
            except (ValueError, KeyError, TypeError):
                raise ScreenshotError("Actualic couldn't check that site is safe. Try again later.") from None
        if "0.0.0.0" in answers:
            raise ScreenshotError("That site is blocked because it's listed as unsafe." if adult else
                                  "That site is blocked because it's listed as adult or unsafe.")
        if status != 0:
            raise ScreenshotError("That website doesn't seem to exist. Check the spelling.")

    async def capture(self, link):
        account, token = configured()
        body = {
            "url": link,
            "viewport": {"width": WIDTH, "height": HEIGHT},
            "screenshotOptions": {"type": "jpeg", "quality": 85},
            "gotoOptions": {"waitUntil": "load", "timeout": 25000},
            "waitForTimeout": 1500,
        }
        async with self.session().post(API.format(account=account), json=body, allow_redirects=False,
                                       headers={"Authorization": f"Bearer {token}"}) as response:
            if response.status == 429:
                raise ScreenshotError("Too many screenshots, or today's allowance is used up. Try again later.")
            if response.status in (401, 403):
                log.warning("Cloudflare refused the screenshot token (HTTP %s).", response.status)
                raise ScreenshotError("Screenshots aren't set up correctly on this Actualic instance.")
            if response.status != 200:
                raise ScreenshotError("That page wouldn't load. It may be down, slow or blocking screenshots.")
            image = await read(response, MAX_IMAGE)
        if not image.startswith(b"\xff\xd8\xff"):
            raise ScreenshotError("That page wouldn't load. It may be down, slow or blocking screenshots.")
        return image

    @commands.command(aliases=["ss"])
    @commands.guild_only()
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def screenshot(self, ctx, *, link: str):
        """Take a screenshot of a public website."""
        self.check_access(ctx.guild, ctx.channel)
        link, host = website_link(link)
        if self.slots.locked():
            raise ScreenshotError("Two other screenshots are being taken. Try again in a moment.")
        adult, started = ctx.channel.is_nsfw(), time.perf_counter()
        async with self.slots:
            try:
                async with asyncio.timeout(JOB_TIMEOUT), ctx.typing():
                    await self.check_site(host, adult)
                    image = await self.capture(link)
            except TimeoutError:
                raise ScreenshotError("That page took too long to load.") from None
            except aiohttp.ClientError:
                raise ScreenshotError("The screenshot service couldn't be reached. Try again later.") from None
        took = time.perf_counter() - started
        self.check_access(ctx.guild, ctx.channel)
        if adult and not ctx.channel.is_nsfw():
            raise ScreenshotError("This channel's age restriction changed. Try again.")
        embed = discord.Embed(title=host, url=link, colour=theme.BRAND)
        size = f"{len(image) / 1024:,.0f} KB" if len(image) < 1024 * 1024 else f"{len(image) / 1024 / 1024:.1f} MB"
        embed.set_footer(text=f"Took {took:.1f}s · {WIDTH}×{HEIGHT} · {size}")
        embed.set_image(url="attachment://screenshot.jpg")
        await ctx.send(embed=embed, file=discord.File(BytesIO(image), "screenshot.jpg"), as_written=True)
