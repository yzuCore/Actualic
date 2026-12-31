import asyncio
from bisect import bisect_right
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
import json
import logging
import re
import time

import aiohttp

from community.track_matching import CREDIT, REMASTER, name_key, words
from core.command_ui import safe

log = logging.getLogger(__name__)
ADDRESS = "https://lrclib.net/api/"
SECOND = "https://api.lrcmux.dev/compat/lrclib/api/"
AGENT = "Actualic/1.0 (https://github.com/yzuCore/Actualic)"
STAMP = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
BRACKETS = re.compile(r"\s*[\[(](?:official|lyrics?|audio|video|visuali[sz]er)[^\])]*[\])]", re.I)
MAX_BYTES = 2 * 1024 * 1024
MAX_LINES = 600
LENGTH_GAP = 3
PACE = 0.5
EDITS, WINDOW = 4, 5.5
LEAD = 500

recent = {}


def edited(channel):
    now = time.monotonic()
    if channel not in recent and len(recent) >= 256:
        for key in [key for key, times in recent.items() if now - times[-1] >= WINDOW]:
            del recent[key]
    recent.setdefault(channel, deque(maxlen=EDITS)).append(now)


def room(channel):
    times = recent.get(channel, ())
    return max(0, times[0] + WINDOW - time.monotonic()) if len(times) == EDITS else 0


@dataclass(frozen=True)
class Lyrics:
    lines: tuple = ()
    times: tuple = ()
    instrumental: bool = False
    source: str = "LRCLIB"

    @property
    def timed(self):
        return bool(self.times)

    def at(self, position):
        return bisect_right(self.times, position) - 1

    def wait(self, position, soonest=None):
        following = self.at(position) + 1
        if following >= len(self.times):
            return 30
        return min(30, max(PACE if soonest is None else soonest, (self.times[following] - position) / 1000))

    def excerpt(self, index):
        def line(number, blank):
            text = self.lines[number].strip() if 0 <= number < len(self.lines) else ""
            return safe(text, 160) if text else blank
        return f"-# {line(index - 1, '\u200b')}\n### {line(index, '♪')}\n-# {line(index + 1, '\u200b')}"

    def search(self, phrase):
        wanted, wanted_words = name_key(phrase), words(phrase)
        if not wanted:
            return None
        for test in (lambda text: wanted in name_key(text), lambda text: wanted_words <= words(text)):
            for number, text in enumerate(self.lines):
                if test(text):
                    return number
        return None


def parse_timed(text):
    rows = []
    for raw in str(text or "").splitlines()[:MAX_LINES]:
        stamps, rest = [], raw.strip()
        while found := STAMP.match(rest):
            minutes, seconds, part = found.groups()
            stamps.append((int(minutes) * 60 + int(seconds)) * 1000 + int((part or "0").ljust(3, "0")))
            rest = rest[found.end():].strip()
        rows.extend((stamp, rest[:300]) for stamp in stamps)
    rows.sort(key=lambda row: row[0])
    return rows[:MAX_LINES]


def read(record):
    if not isinstance(record, dict):
        return None
    if record.get("instrumental") is True:
        return Lyrics(instrumental=True)
    if rows := parse_timed(record.get("syncedLyrics")):
        return Lyrics(tuple(text for _, text in rows), tuple(stamp for stamp, _ in rows))
    plain = [line.strip()[:300] for line in str(record.get("plainLyrics") or "").splitlines() if line.strip()]
    return Lyrics(tuple(plain[:MAX_LINES])) if plain else None


def clean_title(title, artist):
    title = " ".join(str(title or "").split())
    front, dash, rest = title.partition(" - ")
    if dash and name_key(front) == name_key(artist):
        title = rest
    for pattern in (BRACKETS, CREDIT, REMASTER):
        title = pattern.sub("", title).strip() or title
    return title


def best(records, title, artist, seconds):
    found = []
    for record in records if isinstance(records, list) else ():
        if not isinstance(record, dict):
            continue
        name, credit = record.get("trackName"), record.get("artistName")
        if name_key(clean_title(name, credit)) != name_key(title) or not words(artist) & words(credit):
            continue
        length = record.get("duration")
        gap = abs(length - seconds) if seconds and isinstance(length, (int, float)) else 0
        if gap <= LENGTH_GAP and (lyrics := read(record)):
            found.append((not lyrics.timed, gap, len(found), lyrics))
    return min(found)[3] if found else None


class LyricsFinder:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.cache = OrderedDict()
        self.waiting = {}
        self.slots = asyncio.Semaphore(2)
        self.resting = {}

    async def for_track(self, track):
        length = getattr(track, "duration", None)
        live = getattr(track, "is_stream", False) is True
        if track is None or live:
            return None
        return await self.find(track.title, getattr(track, "author", None),
                               length / 1000 if isinstance(length, (int, float)) and length > 0 else None)

    async def find(self, title, artist, seconds=None):
        title, artist = clean_title(title, artist)[:200], " ".join(str(artist or "").split())[:200]
        if not title or not artist:
            return None
        key = name_key(title), name_key(artist), round(seconds) if seconds else None
        kept = self.cache.get(key)
        if kept and kept[0] > self.clock():
            self.cache.move_to_end(key)
            return kept[1]
        if key not in self.waiting:
            task = self.waiting[key] = asyncio.create_task(self.look_up(key, title, artist, seconds))
            task.add_done_callback(lambda _: self.waiting.pop(key, None))
        return await asyncio.shield(self.waiting[key])

    async def length(self, title, artist):
        title = clean_title(title, artist)[:200]
        try:
            async with self.slots, asyncio.timeout(4):
                records = await self.ask("search", {"track_name": title, "artist_name": str(artist)[:200]})
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return None
        lengths = sorted(
            record["duration"] for record in (records if isinstance(records, list) else ()) if isinstance(record, dict)
            and isinstance(record.get("duration"), (int, float)) and record["duration"] > 0
            and name_key(clean_title(record.get("trackName"), record.get("artistName"))) == name_key(title)
            and words(artist) & words(record.get("artistName")))
        return lengths[len(lengths) // 2] if lengths else None

    async def look_up(self, key, title, artist, seconds):
        lyrics, failed = None, False
        for source in (self.first, self.second):
            try:
                async with self.slots, asyncio.timeout(6):
                    lyrics = await source(title, artist, seconds)
            except (aiohttp.ClientError, TimeoutError, ValueError) as error:
                failed = True
                log.info("Lyrics weren't available (%s).", type(error).__name__)
            if lyrics:
                break
        self.cache[key] = self.clock() + (6 * 3600 if lyrics else 60 if failed else 1800), lyrics
        while len(self.cache) > 200:
            self.cache.popitem(last=False)
        return lyrics

    async def first(self, title, artist, seconds):
        exact = {"track_name": title, "artist_name": artist}
        if seconds:
            exact["duration"] = str(round(seconds))
        lyrics = read(await self.ask("get", exact))
        if lyrics is None or not (lyrics.timed or lyrics.instrumental):
            others = await self.ask("search", {"track_name": title, "artist_name": artist})
            found = best(others, title, artist, seconds)
            if found is None and seconds:
                found = best(await self.ask("search", {"q": f"{title} {artist.split()[-1]}"}), title, artist, seconds)
            lyrics = found or lyrics
        return lyrics

    async def second(self, title, artist, seconds):
        wanted = {"track_name": title, "artist_name": artist}
        if seconds:
            wanted["duration"] = str(round(seconds))
        found = best([await self.ask("get", wanted, SECOND)], title, artist, seconds)
        return replace(found, source="LRCMux") if found else None

    async def ask(self, page, params, address=ADDRESS):
        if self.clock() < self.resting.get(address, 0):
            raise ValueError("resting")
        async with aiohttp.ClientSession(headers={"User-Agent": AGENT}) as session:
            async with session.get(address + page, params=params, allow_redirects=False) as response:
                if response.status == 404:
                    return None
                if response.status in {429, 503}:
                    asked = response.headers.get("Retry-After", "")
                    self.resting[address] = self.clock() + min(3600, max(60, int(asked) if asked.isdecimal() else 60))
                    raise ValueError("resting")
                response.raise_for_status()
                body = await response.content.read(MAX_BYTES + 1)
                while len(body) <= MAX_BYTES and (more := await response.content.read(MAX_BYTES + 1 - len(body))):
                    body += more
                if len(body) > MAX_BYTES:
                    raise ValueError("too long")
                return json.loads(body)
