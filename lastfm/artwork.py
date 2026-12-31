import asyncio
from collections import OrderedDict
from io import BytesIO
import logging
import math
import re
import time
from urllib.parse import urlsplit

import aiohttp

LOG = logging.getLogger(__name__)

ARTWORK_HOSTS = {
    "lastfm-img.freetls.fastly.net",
    "lastfm.freetls.fastly.net",
    "lastfm-img2.akamaized.net",
    "userserve-ak.last.fm",
}
MUSIC_HOSTS = ARTWORK_HOSTS | {f"is{n}-ssl.mzstatic.com" for n in range(1, 6)} | {
    "i1.sndcdn.com", "a1.sndcdn.com", "i.ytimg.com", "i.scdn.co", "yt3.googleusercontent.com", "lh3.googleusercontent.com"}
MAX_BYTES = 2 * 1024 * 1024
SHOWN_BYTES = 8 * 1024 * 1024
HEADER = 256 * 1024
MAX_PIXELS = 4_000_000
SHARP = 600
ALIKE = 0.12


def trusted_artwork(url, *, hosts=ARTWORK_HOSTS):
    if not isinstance(url, str) or len(url) > 2048:
        return False
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname in hosts
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        return False


def placeholder_artwork(url):
    return isinstance(url, str) and "2a96cbd8b46e442fc41c2b86b821562f" in url


def ranked_covers(images):
    sizes = {"small": 1, "medium": 2, "large": 3, "extralarge": 4, "mega": 5}
    candidates = []
    for item in images:
        if not isinstance(item, dict):
            continue
        url = item.get("#text")
        if not trusted_artwork(url) or placeholder_artwork(url):
            continue
        size = item.get("size")
        candidates.append((sizes.get(size, 0) if isinstance(size, str) else 0, url))
    return sorted(candidates, key=lambda item: item[0], reverse=True)


def oklab(rgb):
    red, green, blue = (c / 3294.6 if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in rgb)
    long = (0.4122214708 * red + 0.5363325363 * green + 0.0514459929 * blue) ** (1 / 3)
    medium = (0.2119034982 * red + 0.6806995451 * green + 0.1073969566 * blue) ** (1 / 3)
    short = (0.0883024619 * red + 0.2817188376 * green + 0.6299787005 * blue) ** (1 / 3)
    return (0.2104542553 * long + 0.7936177850 * medium - 0.0040720468 * short,
            1.9779984951 * long - 2.4285922050 * medium + 0.4505937099 * short,
            0.0259040371 * long + 0.7827717662 * medium - 0.8086757660 * short)


def main_colour(counted):
    groups = []
    for pixels, rgb in sorted(counted, reverse=True):
        place = oklab(rgb)
        near = min(groups, key=lambda group: math.dist(group[0], place), default=None)
        if near is not None and math.dist(near[0], place) < ALIKE:
            near[1].append((pixels, rgb))
        else:
            groups.append((place, [(pixels, rgb)]))
    _, shades = max(groups, key=lambda group: sum(n for n, _ in group[1]) * (1 + 1.2 * math.hypot(*group[0][1:])))
    total = sum(pixels for pixels, _ in shades)
    return tuple(round(sum(pixels * rgb[part] for pixels, rgb in shades) / total) for part in range(3))


def inspect_artwork(data):
    from PIL import Image

    if len(data) > MAX_BYTES:
        return 0, None
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if min(width, height) < 16 or width * height > MAX_PIXELS:
                return 0, None
            if image.format not in {"JPEG", "PNG", "WEBP", "GIF"}:
                return 0, None
            sample = image.convert("RGBA")
            sample.thumbnail((64, 64), Image.Resampling.BOX)
            pixels = [pixel[:3] for pixel in sample.get_flattened_data() if pixel[3] >= 128]
            if not pixels:
                return 0, None
            strip = Image.new("RGB", (len(pixels), 1))
            strip.putdata(pixels)
            indexed = strip.quantize(colors=32, kmeans=2)
            palette = indexed.getpalette()
            if not palette:
                return min(width, height), None
            red, green, blue = main_colour(
                [(count, tuple(palette[3 * index : 3 * index + 3])) for count, index in indexed.getcolors()])
            return min(width, height), (red << 16) | (green << 8) | blue
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return 0, None


def dominant_colour(data):
    return inspect_artwork(data)[1]


def valid_dimensions(data):
    return inspect_artwork(data)[0] > 0



def cover_copy(url, size=None):
    if not trusted_artwork(url) or placeholder_artwork(url):
        return None
    parsed = urlsplit(url)
    image = re.fullmatch(r"/i/u/(?:\d+(?:x\d+|s)/)?([a-f0-9]{32})\.(jpg|jpeg|png|webp|gif)", parsed.path)
    if not image or parsed.query:
        return None
    return f"https://{parsed.hostname}/i/u/{size + '/' if size else ''}{image[1]}.{'gif' if image[2] == 'gif' else 'jpg'}"


class ArtworkColours:
    def __init__(self):
        self.images = OrderedDict()
        self.inflight = {}
        self.download_slots = asyncio.Semaphore(4)
        self.capacity_changed = asyncio.Event()
        self.measured = OrderedDict()
        self.measuring = {}
        self.measure_slots = asyncio.Semaphore(12)

    def trusted(self, url):
        return trusted_artwork(url, hosts=MUSIC_HOSTS) and not placeholder_artwork(url)

    async def fetch(self, url):
        return await download_artwork(url)

    async def load(self, url):
        async with self.download_slots:
            data = await self.fetch(url)
            size, colour = await asyncio.to_thread(inspect_artwork, data) if data else (0, None)
            if not size:
                data = None
            result = data, size, colour
            self.images[url] = (time.monotonic() + (600 if data else 60), result)
            self.images.move_to_end(url)
            while len(self.images) > 24 or sum(
                len(cached[0] or b"") for _, cached in self.images.values()
            ) > 8 * 1024 * 1024:
                self.images.popitem(last=False)
            return result

    async def lookup(self, url):
        if not self.trusted(url):
            return None, 0, None
        admission_deadline = asyncio.get_running_loop().time() + 2.5
        while True:
            cached = self.images.get(url)
            if cached and cached[0] > time.monotonic():
                self.images.move_to_end(url)
                return cached[1]
            task = self.inflight.get(url)
            if task is not None:
                return await asyncio.shield(task)
            if len(self.inflight) < 16:
                break
            try:
                async with asyncio.timeout_at(admission_deadline):
                    await self.capacity_changed.wait()
            except TimeoutError:
                return None, 0, None
        task = asyncio.create_task(self.load(url))
        self.inflight[url] = task

        def forget(finished):
            self.inflight.pop(url, None)
            changed = self.capacity_changed
            self.capacity_changed = asyncio.Event()
            changed.set()
            if not finished.cancelled() and finished.exception():
                LOG.warning("Artwork processing failed (%s).", type(finished.exception()).__name__)

        task.add_done_callback(forget)
        return await asyncio.shield(task)

    async def download(self, url):
        return (await self.lookup(url))[0]

    async def resolution(self, url):
        if not self.trusted(url):
            return 0
        known = self.measured.get(url)
        if known and known[0] > time.monotonic():
            self.measured.move_to_end(url)
            return known[1]
        task = self.measuring.get(url)
        if task is None:
            if len(self.measuring) >= 32:
                return 0
            task = self.measuring[url] = asyncio.create_task(self.measure(url))
            task.add_done_callback(lambda _: self.measuring.pop(url, None))
        return await asyncio.shield(task)

    async def measure(self, url):
        async with self.measure_slots:
            side, moves = await measure_artwork(url)
        self.measured[url] = time.monotonic() + (86400 if side else 60), side, moves
        self.measured.move_to_end(url)
        while len(self.measured) > 2000:
            self.measured.popitem(last=False)
        return side

    def animated(self, url):
        return url in self.measured and self.measured[url][2]

    async def best(self, urls, *, timeout=2.5):
        advertised = {}
        for url in urls[:4]:
            if self.trusted(url):
                advertised.setdefault(cover_copy(url) or url, url)
        candidates = list(dict.fromkeys([*advertised, *advertised.values()]))
        if not candidates:
            return None, 0
        deadline = asyncio.get_running_loop().time() + timeout
        url, size = await self.sharpest(candidates, timeout)
        moving = next((copy for copy in advertised if copy.endswith(".gif")), None)
        if moving and url != moving:
            smaller = [copy for part in ("770x0", "500x500") if (copy := cover_copy(moving, part))]
            other, wide = await self.sharpest(smaller, max(0, deadline - asyncio.get_running_loop().time()))
            if wide > size:
                return other, wide
        return url, size

    async def sharpest(self, candidates, timeout):
        tasks = [asyncio.create_task(self.resolution(url)) for url in candidates]
        try:
            await asyncio.wait(tasks, timeout=timeout)
            sizes = [task.result() if task.done() and not task.cancelled() and task.exception() is None else 0 for task in tasks]
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        best = max(range(len(sizes)), key=sizes.__getitem__)
        return (candidates[best], sizes[best]) if sizes[best] else (None, 0)

    async def get(self, url):
        small = cover_copy(url, "174s") or url
        colour = (await self.lookup(small))[2]
        return colour if colour is not None or small == url else (await self.lookup(url))[2]


def large_cover(url, side=544):
    if not isinstance(url, str):
        return url
    url = re.sub(r"-(?:original|large|t\d+x\d+)(\.\w+)$", r"-t500x500\1", url)
    return re.sub(r"=w\d+-h\d+[\w-]*$", f"=w{side}-h{side}", url)


class MusicColours(ArtworkColours):
    async def fetch(self, url):
        return await download_artwork(url, hosts=MUSIC_HOSTS)

    async def get(self, url):
        if self.trusted(url):
            url = re.sub(r"-(?:original|large|t\d+x\d+)(\.\w+)$", r"-t300x300\1", url)
            url = re.sub(r"=w\d+-h\d+[\w-]*$", "=w300-h300", url)
        return await super().get(url)



_sessions = {}


def artwork_session():
    loop = asyncio.get_running_loop()
    for other in [key for key, item in _sessions.items() if key.is_closed() or item.closed]:
        _sessions.pop(other, None)
    session = _sessions.get(loop)
    if session is None:
        session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=4),
            connector=aiohttp.TCPConnector(limit=16, ttl_dns_cache=300),
        )
        _sessions[loop] = session
    return session


async def close_artwork_session():
    session = _sessions.pop(asyncio.get_running_loop(), None)
    if session is not None and not session.closed:
        await session.close()


async def measure_artwork(url):
    from PIL import Image, ImageFile

    try:
        async with artwork_session().get(url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=10)) as response:
            if response.status != 200 or (response.content_length or 0) > SHOWN_BYTES:
                return 0, False
            parser, read = ImageFile.Parser(), 0
            async for chunk in response.content.iter_chunked(8192):
                parser.feed(chunk)
                read += len(chunk)
                if parser.image is not None or read > HEADER:
                    break
            image = parser.image
            if image is None or image.format not in {"JPEG", "PNG", "WEBP", "GIF"} or min(image.size) < 16:
                return 0, False
            return min(image.size), image.format == "GIF"
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        LOG.debug("Artwork measuring failed (%s).", type(exc).__name__)
        return 0, False


async def download_artwork(url, *, hosts=MUSIC_HOSTS):
    if not trusted_artwork(url, hosts=hosts):
        return None
    try:
        session = artwork_session()
        async with session.get(url, allow_redirects=False) as response:
            if response.status != 200 or (response.content_length or 0) > MAX_BYTES:
                return None
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data) > MAX_BYTES:
                    return None
            return bytes(data)
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        LOG.debug("Artwork request failed (%s).", type(exc).__name__)
        return None
