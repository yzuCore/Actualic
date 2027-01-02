import html
import re
import time
from urllib.parse import parse_qs, urljoin, urlsplit

import aiohttp
import discord

from core.command_ui import BriefUsageError

IMAGE_TYPES = {"image/gif", "image/jpeg", "image/png", "image/webp"}
MAX_BYTES = 25 * 1024 * 1024
MAX_PAGE = 2 * 1024 * 1024
REDIRECTS = 3
TIMEOUT = 30
AGENT = "ActualicBot (+https://actualic.net)"
PAGES = {"tenor.com", "www.tenor.com", "giphy.com", "www.giphy.com"}
GIF_FILES = re.compile(r"(?:(?:media\d*|c)\.tenor|static\d*\.klipy|(?:media\d*|i)\.giphy)\.com")
DISCORD_FILES = re.compile(r"cdn\.discordapp\.com|media\.discordapp\.net|images-ext-\d+\.discordapp\.net")
LINK = re.compile(r"https://[^\s<>]+")
PREVIEW = re.compile(r"<meta\b[^>]*\bproperty=[\"']og:image[\"'][^>]*>", re.I)
CONTENT = re.compile(r"\bcontent=[\"']([^\"']+)[\"']", re.I)


class Unavailable(BriefUsageError):
    pass


def host(url):
    try:
        parts = urlsplit(url or "")
        if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
            return None
    except ValueError:
        return None
    return parts.hostname


def is_page(url):
    return host(url) in PAGES


def is_file(url):
    name = host(url) or ""
    return bool(GIF_FILES.fullmatch(name) or DISCORD_FILES.fullmatch(name))


def is_gif_file(url):
    return is_file(url) and urlsplit(url).path.lower().endswith(".gif")


def is_webp_file(url):
    return bool(GIF_FILES.fullmatch(host(url) or "")) and urlsplit(url).path.lower().endswith(".webp")


def expired(url):
    parts = urlsplit(url)
    if parts.hostname not in ("cdn.discordapp.com", "media.discordapp.net") or "attachments/" not in parts.path:
        return False
    try:
        return int(parse_qs(parts.query)["ex"][0], 16) <= time.time()
    except (KeyError, ValueError):
        return True


def linked(message):
    embeds = getattr(message, "embeds", None) or []
    links = [embed.url for embed in embeds] + LINK.findall(getattr(message, "content", None) or "")
    for embed in embeds:
        links += [embed.image.url, embed.thumbnail.url]
    found = [link for wanted in (is_gif_file, is_page, is_webp_file) for link in filter(wanted, links)]
    for embed in embeds:
        if embed.type != "gifv":
            found += [picture.proxy_url for picture in (embed.image, embed.thumbnail) if is_file(picture.proxy_url)]
    return sorted(dict.fromkeys(found), key=expired)


def find(message):
    if message is None:
        return None, []
    for item in (message, *(getattr(message, "message_snapshots", None) or ())):
        attachment = next((file for file in item.attachments if file.content_type in IMAGE_TYPES), None)
        if attachment is not None:
            return attachment, []
        links = linked(item)
        if links:
            return None, links
    return None, []


async def fetch(session, url, allowed, limit):
    for _ in range(REDIRECTS + 1):
        if not allowed(url):
            break
        async with session.get(url, allow_redirects=False) as response:
            if response.status in (301, 302, 303, 307, 308):
                url = urljoin(url, response.headers.get("Location", ""))
                continue
            if response.status != 200:
                break
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                data += chunk
                if len(data) > limit:
                    raise BriefUsageError(f"That GIF is over {MAX_BYTES >> 20} MB. Try a shorter or smaller one.")
            return url, bytes(data)
    raise Unavailable("I couldn't get that GIF from its website. Download it, then attach the file.")


def gif_on(page):
    for tag in PREVIEW.findall(page):
        content = CONTENT.search(tag)
        url = html.unescape(content[1]) if content else ""
        if is_gif_file(url):
            return url
    return None


async def download(url):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT),
                                         headers={"User-Agent": AGENT}) as session:
            if is_page(url):
                _, page = await fetch(session, url, is_page, MAX_PAGE)
                url = gif_on(page.decode("utf-8", "replace"))
            _, data = await fetch(session, url, is_file, MAX_BYTES)
            return data
    except (aiohttp.ClientError, TimeoutError):
        raise Unavailable("I couldn't get that GIF from its website. Try again in a moment, "
                          "or attach the file.") from None


async def read(message):
    try:
        return await picture(message)
    except (Unavailable, discord.NotFound, discord.Forbidden) as problem:
        try:
            message = await message.fetch()
        except (AttributeError, discord.HTTPException):
            raise problem from None
    return await picture(message)


async def picture(message):
    attachment, links = find(message)
    if attachment is not None:
        if attachment.size > MAX_BYTES:
            raise BriefUsageError(f"That file is over {MAX_BYTES >> 20} MB. Try a smaller one.")
        return await attachment.read()
    if not links:
        if any(embed.type == "gifv" for embed in getattr(message, "embeds", None) or ()):
            raise BriefUsageError("I couldn't get that GIF from its website. Download it, then attach the file.")
        raise BriefUsageError("Attach a GIF, PNG, JPEG or WebP, or reply to one. GIFs from Discord's GIF picker work too.")
    for url in links[:4]:
        try:
            return await download(url)
        except Unavailable as error:
            problem = error
    if all(map(expired, links)):
        raise Unavailable("That Discord link has expired. Save the GIF, then attach the file.")
    raise problem
