import os
import re
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import aiohttp

from community.track_matching import (
    REMASTER, SNIPPET_TOLERANCE, AGREEMENT, altered, by_artist, extra_words, has_title, length_gap, name_key,
)
from core.command_ui import UsageError

SEARCH = "ytmsearch:"
HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
LINK = re.compile(r"(?:https?://)?(?:(?:[\w-]+\.)*youtube\.com|youtu\.be)(?:[/:?#]|$)", re.I)
FAILURES = 3
REST_SECONDS = 600
NORMAL = 60_000, 600_000


class Health:
    def __init__(self, clock=time.monotonic):
        self.clock, self.failures, self.until = clock, 0, 0.0

    def failed(self):
        self.failures += 1
        if self.failures >= FAILURES:
            self.failures, self.until = 0, self.clock() + REST_SECONDS

    def worked(self):
        self.failures = 0

    def resting(self):
        return self.clock() < self.until


health = Health()


def enabled():
    return os.getenv("ACTUALIC_YOUTUBE_MUSIC", "").strip().casefold() == "on"


def available():
    return enabled() and not health.resting()


def places():
    return "YouTube or SoundCloud" if enabled() else "SoundCloud"


def from_youtube(track):
    return getattr(track, "source_name", None) == "youtube"


def youtube_link(query):
    query = query.strip().strip("<>")
    if not enabled() or not LINK.match(query):
        return None
    problem = UsageError("Use a link to one YouTube song, such as `https://youtu.be/dQw4w9WgXcQ`.")
    if len(query) > 500 or "\\" in query or any(ord(ch) <= 32 for ch in query):
        raise problem
    try:
        link = urlsplit(query if "://" in query else "https://" + query)
        if link.username or link.password or link.port:
            raise problem
        host, path = (link.hostname or "").casefold(), [part for part in link.path.split("/") if part]
        if host == "youtu.be" and len(path) == 1:
            video = path[0]
        elif host in HOSTS and path == ["watch"]:
            video = parse_qs(link.query).get("v", [""])[0]
        elif host in HOSTS and len(path) == 2 and path[0] in {"shorts", "live"}:
            video = path[1]
        else:
            raise problem
    except ValueError:
        raise problem from None
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        raise problem
    return f"https://www.youtube.com/watch?v={video}"


async def search(client, text):
    from lavalink.errors import LavalinkError

    if not available():
        return []
    try:
        result = await client.get_tracks(SEARCH + re.sub(r"[\x00-\x1f\\]", " ", text)[:300])
    except (LavalinkError, aiohttp.ClientError, TimeoutError):
        return []
    if getattr(result, "error", None):
        return []
    return [track for track in result.tracks[:20] if from_youtube(track)]


def official(tracks, title, artist, length=None):
    lengths, asked_for, found = (length,) if length else (), f"{title} {artist}", []
    for place, track in enumerate(tracks):
        plain = SimpleNamespace(title=REMASTER.sub("", track.title), author=track.author)
        if not has_title(plain, title) or altered(plain, asked_for) or extra_words(plain, title, artist):
            continue
        gap = length_gap(track, lengths)
        if not by_artist(track, artist):
            if place or gap is None or gap > AGREEMENT or name_key(plain.title) != name_key(title):
                continue
        elif gap is not None and gap > SNIPPET_TOLERANCE:
            if name_key(plain.title) != name_key(title) or not NORMAL[0] <= track.duration <= NORMAL[1]:
                continue
        found.append(((gap or 0) > AGREEMENT, place, track))
    return min(found, key=lambda row: row[:2])[2] if found else None
