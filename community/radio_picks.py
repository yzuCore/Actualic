import asyncio
import copy
import math
import random
import re
import time
from collections import OrderedDict, deque
from typing import NamedTuple

import aiohttp

from community.music_library import playable_track
from community.track_matching import AGREEMENT, CREDIT, REMASTER, agreed_lengths, length_gap, name_key
from community.track_search import SEARCH, known_song, match_song
from community import youtube_music as youtube
from core.command_input import ServiceError
from lastfm.profile_cards import optional_data

KNOWN = 1000
FAVOURITES = 300
SIMILAR = 50
NEW_POOL = 300
NEW_SHARE = {"mix": 0.3, "favourites": 0.0, "new": 1.0, "group": 0.3}
RECENT_SECONDS = 3 * 3600
SHORTEST, LONGEST = 60_000, 12 * 60_000
REMEMBERED = 500
OLDEST = 1_000_000_000
PRODUCER = re.compile(r"\bprod(?:uced)?\b", re.I)


class Song(NamedTuple):
    title: str
    artist: str

    @property
    def key(self):
        return f"{name_key(clean_title(self.title))}|{name_key(self.artist)}"


class Pick(NamedTuple):
    song: Song
    user: int
    new: bool
    because: Song | None = None
    last: int | None = None


def clean_title(title):
    return " ".join(CREDIT.sub(" ", REMASTER.sub("", title)).split()) or title


def songs_in(body, key):
    rows = (body or {}).get(key)
    rows = rows.get("track") if isinstance(rows, dict) else None
    found = []
    for row in [rows] if isinstance(rows, dict) else rows or []:
        artist = row.get("artist") if isinstance(row, dict) else None
        artist = artist.get("name") if isinstance(artist, dict) else artist
        if not isinstance(artist, str) or not isinstance(row.get("name"), str):
            continue
        song = Song(row["name"][:200], artist[:200])
        if song.key.startswith("|") or song.key.endswith("|"):
            continue
        numbers = []
        for name in ("playcount", "match"):
            try:
                numbers.append(max(0.0, float(row.get(name) or 0)))
            except (TypeError, ValueError):
                numbers.append(0.0)
        found.append((song, *numbers))
    return found


class Taste:
    def __init__(self, top, recent, loved):
        self.known = {song.key for song, _, _ in (*top, *recent, *loved)}
        self.songs = {}
        for rows, weigh in ((top[:FAVOURITES], lambda plays: math.log2(1 + plays)),
                            (recent, lambda plays: 1.5 * math.log2(1 + plays)), (loved, lambda plays: 4)):
            for song, plays, _ in rows:
                self.songs[song.key] = (song, self.songs.get(song.key, (song, 0))[1] + weigh(plays))
        self.fresh = {}


async def load_taste(service, user):
    username = service.account(user)
    top, recent, loved = await asyncio.gather(
        service.request("user.getTopTracks", user=username, period="overall", limit=KNOWN),
        optional_data(service, "user.getTopTracks", user=username, period="3month", limit=100),
        optional_data(service, "user.getLovedTracks", user=username, limit=200))
    return Taste(songs_in(top, "toptracks"), songs_in(recent, "toptracks"), songs_in(loved, "lovedtracks"))


async def last_played(service, user, song):
    try:
        async with asyncio.timeout(4):
            body = await optional_data(service, "user.getTrackScrobbles", user=service.account(user),
                                       artist=song.artist, track=song.title, limit=1)
        rows = body["trackscrobbles"]["track"]
        when = int((rows[0] if isinstance(rows, list) else rows)["date"]["uts"])
    except (ServiceError, TimeoutError, LookupError, TypeError, ValueError):
        return None
    return when if when > OLDEST else None


class Picker:
    def __init__(self, service, mode, clock=time.monotonic, rng=random):
        self.service, self.mode, self.clock, self.rng = service, mode, clock, rng
        self.tastes = OrderedDict()
        self.never = {}
        self.missing = set()
        self.mood = {}
        self.recent = deque(maxlen=200)
        self.last_artist = ""
        self.turns = deque()

    def add(self, user, taste, never=()):
        self.tastes[user], self.never[user] = taste, set(never)

    def drop(self, user):
        self.tastes.pop(user, None)
        self.never.pop(user, None)

    def heard(self, song, liked):
        artist = name_key(song.artist)
        self.mood[artist] = min(2.0, max(0.1, self.mood.get(artist, 1.0) * (1.1 if liked else 0.5)))

    def choose(self, rows):
        now = self.clock()
        barred = self.missing.union(*self.never.values())
        played = [key for key, at in self.recent if now - at < RECENT_SECONDS]
        for skip, same_artist in ((played, False), (played, True), (played[-3:], False), (played[-1:], True)):
            left = [(key, row) for key, row in rows.items() if key not in barred and key not in skip
                    and (same_artist or name_key(row[0].artist) != self.last_artist)]
            if left:
                weights = [max(0.01, row[1]) * self.mood.get(name_key(row[0].artist), 1.0)
                           * max(1, sum(key in taste.known for taste in self.tastes.values())) for key, row in left]
                return self.rng.choices(left, weights)[0]
        return None

    def turn(self, users):
        self.turns = deque(user for user in self.turns if user in users)
        self.turns.extend(user for user in users if user not in self.turns)
        self.turns.rotate(-1)
        return self.turns[-1]

    async def look_for_new(self, taste):
        seeds = [self.choose(taste.songs) for _ in range(2)]
        for seed in {pick[0]: pick[1][0] for pick in seeds if pick}.values():
            body = await optional_data(self.service, "track.getSimilar", artist=seed.artist,
                                       track=clean_title(seed.title), autocorrect=1, limit=SIMILAR)
            for song, _, match in songs_in(body, "similartracks"):
                if song.key not in taste.known and len(taste.fresh) < NEW_POOL:
                    taste.fresh.setdefault(song.key, (song, match, seed))

    async def new_song(self, taste):
        for attempt in range(3):
            unheard = {key: row for key, row in taste.fresh.items()
                       if key not in self.missing and key not in {played for played, _ in self.recent}}
            if len(unheard) >= 10 or (attempt == 2 and unheard):
                return self.choose(unheard)
            taste.fresh = unheard
            await self.look_for_new(taste)
        return self.choose(taste.fresh)

    async def next(self, users):
        users = [user for user in users if user in self.tastes]
        if not users:
            return None
        user = self.turn(users)
        taste = self.tastes[user]
        new = self.rng.random() < NEW_SHARE[self.mode]
        found = await self.new_song(taste) if new else self.choose(taste.songs)
        if found is None and self.mode in {"mix", "group"}:
            new = not new
            found = await self.new_song(taste) if new else self.choose(taste.songs)
        if found is None:
            return None
        key, row = found
        self.recent.append((key, self.clock()))
        self.last_artist = name_key(row[0].artist)
        return Pick(row[0], user, new, row[2] if new else None)


def trusted_copies(tracks, copies, song):
    lengths = agreed_lengths(tracks, clean_title(song.title), song.artist)
    return [track for track in copies if not PRODUCER.search(track.title)
            and (gap := length_gap(track, lengths)) is not None and gap <= AGREEMENT]


def right_length(track):
    return SHORTEST <= (getattr(track, "duration", 0) or 0) <= LONGEST


def copies_of(tracks):
    copies = [copy.copy(track) for track in tracks]
    for track in copies:
        track.extra = {}
    return copies


class Finder:
    def __init__(self):
        self.found = OrderedDict()

    def forget(self, song):
        self.found.pop(song.key, None)

    async def find(self, client, song, catalogue):
        if song.key in self.found and youtube.from_youtube(self.found[song.key][0]) and not youtube.available():
            self.forget(song)
        if song.key not in self.found:
            uploads = await self.on_youtube(client, song, catalogue) or await self.on_soundcloud(client, song, catalogue)
            if not uploads:
                return []
            self.found[song.key] = uploads
            while len(self.found) > REMEMBERED:
                self.found.popitem(last=False)
        self.found.move_to_end(song.key)
        copies = copies_of(self.found[song.key])
        if youtube.from_youtube(copies[0]):
            async def backup():
                return copies_of(await self.on_soundcloud(client, song, catalogue))

            copies[0].extra["backup"] = backup
        return copies

    async def on_youtube(self, client, song, catalogue):
        title = clean_title(song.title)
        tracks = await youtube.search(client, f"{song.artist} {title}")
        if not tracks:
            return []
        _, length = await known_song(catalogue, title, song.artist)
        track = youtube.official(tracks, title, song.artist, length)
        return [track] if track is not None and right_length(track) else []

    async def on_soundcloud(self, client, song, catalogue):
        from lavalink.errors import LavalinkError

        title, tracks = clean_title(song.title), []
        for query in (f"{song.artist} {title}", title):
            try:
                result = await client.get_tracks(SEARCH + re.sub(r"[\x00-\x1f\\]", " ", query)[:300])
            except (LavalinkError, aiohttp.ClientError, TimeoutError):
                raise ServiceError("SoundCloud is unavailable. Try again shortly.") from None
            if getattr(result, "error", None):
                raise ServiceError("SoundCloud is unavailable. Try again shortly.")
            tracks.extend(track for track in result.tracks[:50] if playable_track(track))
            match = await match_song(tracks, title, song.artist, catalogue)
            found = trusted_copies(tracks, match, song) if isinstance(match, list) else [match] if match else []
            if uploads := [track for track in found if right_length(track)][:3]:
                return uploads
        return []
