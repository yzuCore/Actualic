"""Finds the picture in a message: an attachment, a forwarded one, a linked one, or a GIF from Discord's picker.

GIFs from the picker are links to Tenor, Klipy or Giphy, not files. Tenor and Giphy pages name their real .gif.
Klipy's pages turn scripts away, but Discord's preview of one already holds the address of its moving .webp.
Actualic only ever fetches from those sites and from Discord, never from other links: Discord has already made its
own copy of any other picture it shows.
"""

import html
import re
from urllib.parse import urljoin, urlsplit

import aiohttp

from core.command_ui import BriefUsageError

IMAGE_TYPES = {"image/gif", "image/jpeg", "image/png", "image/webp"}
MAX_BYTES = 8 * 1024 * 1024
MAX_PAGE = 2 * 1024 * 1024
REDIRECTS = 3
TIMEOUT = 10
AGENT = "ActualicBot (+https://actualic.net)"
PAGES = {"tenor.com", "www.tenor.com", "giphy.com", "www.giphy.com"}
GIF_FILES = re.compile(r"(?:(?:media\d*|c)\.tenor|static\d*\.klipy|(?:media\d*|i)\.giphy)\.com")
DISCORD_FILES = re.compile(r"cdn\.discordapp\.com|media\.discordapp\.net|images-ext-\d+\.discordapp\.net")
LINK = re.compile(r"https://[^\s<>]+")
PREVIEW = re.compile(r"<meta\b[^>]*\bproperty=[\"']og:image[\"'][^>]*>", re.I)
CONTENT = re.compile(r"\bcontent=[\"']([^\"']+)[\"']", re.I)


def host(url):
    """The host of a plain https link, or None for anything unusual."""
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


def linked(message):
    """The best link to a picture in a message's previews or text, or None."""
    embeds = getattr(message, "embeds", None) or []
    links = [embed.url for embed in embeds] + LINK.findall(getattr(message, "content", None) or "")
    for embed in embeds:
        links += [embed.image.url, embed.thumbnail.url]
    for wanted in (is_gif_file, is_page, is_webp_file):
        found = next(filter(wanted, links), None)
        if found:
            return found
    for embed in embeds:
        if embed.type != "gifv":  # Its picture is one still frame, which isn't what was posted.
            for picture in (embed.image, embed.thumbnail):
                if is_file(picture.proxy_url):
                    return picture.proxy_url
    return None


def find(message):
    """(attachment, None), (None, link) or (None, None)."""
    if message is None:
        return None, None
    for item in (message, *(getattr(message, "message_snapshots", None) or ())):
        attachment = next((file for file in item.attachments if file.content_type in IMAGE_TYPES), None)
        if attachment is not None:
            return attachment, None
        url = linked(item)
        if url:
            return None, url
    return None, None


async def fetch(session, url, allowed, limit):
    """(address, bytes) from an allowed host. Every redirect is checked against the same list."""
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
                    raise BriefUsageError("That GIF is over 8 MB. Try a shorter or smaller one.")
            return url, bytes(data)
    raise BriefUsageError("I couldn't get that GIF from its website. Download it, then attach the file.")


def gif_on(page):
    """The .gif that a Tenor or Giphy page gives as its preview."""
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
        raise BriefUsageError("I couldn't get that GIF from its website. Try again in a moment, "
                              "or attach the file.") from None


async def read(message):
    """The bytes of the picture in a message."""
    attachment, url = find(message)
    if attachment is not None:
        if attachment.size > MAX_BYTES:
            raise BriefUsageError("That file is over 8 MB. Try a smaller one.")
        return await attachment.read()
    if url is None:
        if any(embed.type == "gifv" for embed in getattr(message, "embeds", None) or ()):
            raise BriefUsageError("I couldn't get that GIF from its website. Download it, then attach the file.")
        raise BriefUsageError("Attach a GIF, PNG, JPEG or WebP, or reply to one. GIFs from Discord's GIF picker work too.")
    return await download(url)
