import asyncio
from collections import OrderedDict
from io import BytesIO
import logging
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
MUSIC_HOSTS = {"i1.sndcdn.com", "a1.sndcdn.com", "i.ytimg.com", "i.scdn.co", "yt3.googleusercontent.com", "lh3.googleusercontent.com"}
MAX_BYTES = 2 * 1024 * 1024
MAX_PIXELS = 4_000_000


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
            indexed = strip.quantize(colors=8)
            palette = indexed.getpalette()
            if not palette:
                return min(width, height), None

            def score(entry):
                count, index = entry
                rgb = palette[3 * index : 3 * index + 3]
                return count * (1 + (max(rgb) - min(rgb)) / 510)

            _, index = max(indexed.getcolors(), key=score)
            red, green, blue = palette[3 * index : 3 * index + 3]
            return min(width, height), (red << 16) | (green << 8) | blue
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return 0, None


def dominant_colour(data):
    return inspect_artwork(data)[1]


def valid_dimensions(data):
    return inspect_artwork(data)[0] > 0



def cover_variants(url):
    if not trusted_artwork(url) or placeholder_artwork(url):
        return ()
    parsed = urlsplit(url)
    image = re.fullmatch(r"/i/u/(?:\d+(?:x\d+|s)/)?([a-f0-9]{32}\.(?:jpg|jpeg|png|webp))", parsed.path)
    if not image or parsed.query:
        return ()
    base = f"{parsed.scheme}://{parsed.netloc}/i/u/"
    return base + image[1], base + "770x0/" + image[1]


class ArtworkColours:
    def __init__(self):
        self.images = OrderedDict()
        self.inflight = {}
        self.download_slots = asyncio.Semaphore(4)
        self.capacity_changed = asyncio.Event()

    def trusted(self, url):
        return trusted_artwork(url) and not placeholder_artwork(url)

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
        return (await self.lookup(url))[1]

    async def best(self, urls, *, timeout=2.5):
        advertised = [url for url in urls[:4] if trusted_artwork(url) and not placeholder_artwork(url)]
        originals, resized = [], []
        for url in advertised:
            variants = cover_variants(url)
            if variants:
                originals.append(variants[0])
                resized.append(variants[1])
        candidates = list(dict.fromkeys([*originals[:2], *advertised, *resized[:2]]))
        if not candidates:
            return None, 0
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        preferred = advertised[0]
        primary = asyncio.create_task(self.resolution(preferred))
        tasks = {preferred: primary}
        try:
            await asyncio.wait((primary,), timeout=timeout * 0.6)
            for url in candidates:
                if url != preferred:
                    tasks[url] = asyncio.create_task(self.resolution(url))
            done, _ = await asyncio.wait(tasks.values(), timeout=max(0, deadline - loop.time()))
            sizes = []
            for url in candidates:
                task = tasks[url]
                sizes.append(
                    task.result() if task in done and not task.cancelled() and task.exception() is None else 0
                )
        finally:
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
        best = max(range(len(sizes)), key=sizes.__getitem__)
        return (candidates[best], sizes[best]) if sizes[best] else (None, 0)

    async def get(self, url):
        return (await self.lookup(url))[2]


def large_cover(url):
    if not isinstance(url, str):
        return url
    url = re.sub(r"-(?:original|large|t\d+x\d+)(\.\w+)$", r"-t500x500\1", url)
    return re.sub(r"=w\d+-h\d+[\w-]*$", "=w544-h544", url)


class MusicColours(ArtworkColours):
    def trusted(self, url):
        return trusted_artwork(url, hosts=MUSIC_HOSTS)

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
            connector=aiohttp.TCPConnector(limit=8, ttl_dns_cache=300),
        )
        _sessions[loop] = session
    return session


async def close_artwork_session():
    session = _sessions.pop(asyncio.get_running_loop(), None)
    if session is not None and not session.closed:
        await session.close()


async def download_artwork(url, *, hosts=ARTWORK_HOSTS):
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
