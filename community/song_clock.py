import asyncio
from collections import OrderedDict
import math
import time
from typing import NamedTuple

import aiohttp
import discord

from community.lyrics import clean_title
from community.track_matching import name_key, words
from lastfm.account_views import objects, text_value
from lastfm.artwork import ranked_covers
from lastfm.track_lookup import recent_tracks

SLACK = 5
UNSURE = 20
REFRESH = 32
LAG = 0.3
AHEAD = 0.4
BROWSER_LAG = 0.8
CATCH_UP = 15
PAUSE_KEPT = 900
CLOSE = 3
FAILED = (aiohttp.ClientError, TimeoutError, ValueError, LookupError, TypeError, AttributeError)


class Playing(NamedTuple):
    title: str
    artist: str
    began: float | None
    seconds: float | None = None
    cover: str | None = None


class Reading(NamedTuple):
    title: str
    artist: str
    began: float | None
    seconds: float | None
    cover: str | None
    playing: bool
    taken: float
    spotify: str | None = None
    apple: str | None = None
    between: tuple[float, float] | None = None


class Sight(NamedTuple):
    current: Playing
    before: Playing | None
    reading: Reading | None
    silent: bool = False


class Heard(NamedTuple):
    title: str
    artist: str
    seconds: float | None
    playing: bool
    began: float | None
    held: float | None
    at: float
    sent: float | None


def number(value, most=86400):
    return value if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= most else None


class BrowserSongs:
    EVENTS = {"nowplaying": True, "resumedplaying": True, "paused": False}

    def __init__(self):
        self.latest = OrderedDict()

    def forget(self, member):
        self.latest.pop(member, None)

    def get(self, member):
        heard, now = self.latest.get(member), time.time()
        if heard is None:
            return None
        until = heard.at + PAUSE_KEPT
        if heard.playing and heard.began is not None and heard.seconds:
            until = heard.began + heard.seconds + 2 * SLACK
        if now <= until:
            return heard
        self.forget(member)
        return None

    def hear(self, member, message):
        playing = self.EVENTS.get(message["eventName"])
        if playing is None:
            return
        song = message["data"]["song"]
        parsed, better = song["parsed"], song.get("processed") or {}
        title, artist = better.get("track") or parsed.get("track"), better.get("artist") or parsed.get("artist")
        if not isinstance(title, str) or not isinstance(artist, str):
            raise ValueError("no song")
        title, artist = title[:200], artist[:200]
        now, sent = time.time(), number(message.get("time"), 1e14)
        last = self.get(member)
        if last and last.sent and sent and sent < last.sent and now - last.at < 60:
            return
        same = last is not None and same_song(last, title, artist)
        position = number(parsed.get("currentTime")) or None
        seconds = number(parsed.get("duration")) or number(better.get("duration")) or (last.seconds if same else None)
        began = held = None
        if not playing:
            held = position if position is not None else now - last.began if same and last.began else last.held if same else None
        elif position is not None:
            began = now - position - BROWSER_LAG
        elif same:
            began = last.began or (now - last.held if last.held is not None else None)
        elif last is not None and last.playing and message["eventName"] == "nowplaying" and sent:
            started = number((song.get("metadata") or {}).get("startTimestamp"), 1e11)
            waited = number(sent / 1000 - started, 60) if started else None
            began = now - waited if waited is not None else None
        self.latest[member] = Heard(title, artist, seconds, playing, began, held, now, sent)
        self.latest.move_to_end(member)
        while len(self.latest) > 5000:
            self.latest.popitem(last=False)


def in_browser(bot, user_id):
    songs = getattr(bot, "browser_songs", None)
    return songs.get(user_id) if isinstance(songs, BrowserSongs) else None


def same_song(playing, title, artist):
    return (name_key(clean_title(playing.title, playing.artist)) == name_key(clean_title(title, artist))
            and bool(words(playing.artist) & words(artist)))


def on_profile(bot, user_id, guild=None):
    return newest(on_discord(bot, user_id, guild), in_browser(bot, user_id))


def newest(shown, heard):
    if heard is None:
        return shown
    fresh = time.time() - heard.at < CATCH_UP
    same = shown is not None and same_song(shown, heard.title, heard.artist)
    if not heard.playing:
        paused = same and (fresh if heard.held is None else shown.began <= heard.at - heard.held + CLOSE)
        return None if paused else shown
    if heard.began is None:
        return shown
    song = Playing(heard.title, heard.artist, heard.began, heard.seconds)
    if shown is None:
        return song
    if same:
        return song if fresh and heard.began > shown.began + CLOSE else shown
    return song if heard.began > shown.began else shown


def on_discord(bot, user_id, guild=None):
    member = guild.get_member(user_id) if guild is not None else None
    if member is None:
        user = bot.get_user(user_id)
        member = next((shared.get_member(user_id) for shared in user.mutual_guilds), None) if user else None
    for activity in getattr(member, "activities", ()):
        try:
            if isinstance(activity, discord.Spotify):
                return Playing(activity.title, activity.artists[0], activity.start.timestamp(),
                               activity.duration.total_seconds(), activity.album_cover_url or None)
            if (isinstance(activity, discord.Activity) and activity.type is discord.ActivityType.listening
                    and activity.details and activity.state and activity.start):
                length = (activity.end - activity.start).total_seconds() if activity.end else None
                return Playing(activity.details, activity.state, activity.start.timestamp(), length)
        except (LookupError, TypeError, ValueError, OverflowError):
            continue
    return None


async def song_length(bot, title, artist):
    try:
        body = await bot.lastfm_service.request("track.getInfo", artist=artist, track=title, autocorrect=1)
        if seconds := int(body["track"]["duration"]) / 1000:
            return seconds
    except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
        pass
    return await bot.lyrics.length(title, artist)


def untouched(progress, changed, earliest, latest):
    return earliest - 2 <= changed + progress <= latest + AHEAD


def start_from(progress, changed, earliest, latest, lag=LAG):
    if untouched(progress, changed, earliest, latest):
        return changed
    if latest - earliest <= CLOSE:
        return latest - max(lag, (latest - earliest) / 2) - progress
    return None


async def on_lastfm(bot, username):
    rows = recent_tracks(await bot.lastfm_service.request("user.getrecenttracks", user=username, limit=2, _fresh=True))
    if not rows or (rows[0].get("@attr") or {}).get("nowplaying") != "true":
        return None
    images = ranked_covers(objects(rows[0].get("image")))
    current = Playing(text_value(rows[0].get("name")), text_value(rows[0].get("artist")), None, None, images[0][1] if images else None)
    before = next((row for row in rows[1:] if (row.get("date") or {}).get("uts")), None)
    if before is None:
        return current, None
    before = Playing(text_value(before.get("name")), text_value(before.get("artist")), int(before["date"]["uts"]))
    return current, before


def scrobbled(current, before, seconds):
    if before is None or not seconds or not same_song(before, current.title, current.artist):
        return None
    return before.began if 0 <= time.time() - before.began < seconds else None


def carried_on(song, before, seconds, looked, known=None):
    now = time.time()
    if now - looked > UNSURE:
        return None
    for start in (known, before.began if before is not None and same_song(before, *song) else None):
        if start and seconds and looked - SLACK <= start + seconds <= now:
            return start + seconds
    return (looked + now) / 2


def lastfm_name(bot, user_id):
    return bot.now_playing.users().get(str(user_id), {}).get("lastfm_username")


async def on_stats_fm(bot, user_id):
    service = getattr(bot, "stats_fm", None)
    return await service.reading(user_id) if service else None


async def look(bot, user_id):
    async def lastfm():
        username = lastfm_name(bot, user_id)
        return await on_lastfm(bot, username) if username else None

    found, reading = await asyncio.gather(lastfm(), on_stats_fm(bot, user_id), return_exceptions=True)
    for answer in (found, reading):
        if isinstance(answer, BaseException) and not isinstance(answer, FAILED):
            raise answer
    heard = in_browser(bot, user_id)
    if heard is not None and not heard.playing and (
            not isinstance(reading, Reading) or (same_song(reading, heard.title, heard.artist)
                                                 and (not reading.playing or time.time() - heard.at < REFRESH))):
        now = time.time()
        reading = Reading(heard.title, heard.artist, None, heard.seconds, None, False, now,
                          between=(now - heard.held, now - heard.held) if heard.held is not None else None)
    silent = reading is None
    if isinstance(reading, BaseException):
        reading = None
    if reading is not None and reading.began and reading.seconds and time.time() > reading.began + reading.seconds + SLACK:
        reading = None
    if isinstance(found, BaseException):
        if reading is None:
            raise found
        found = None
    if found is None:
        if reading is None:
            return None
        return Sight(Playing(reading.title, reading.artist, None, reading.seconds, reading.cover), None, reading)
    current, before = found
    return Sight(current, before, reading if reading is not None and same_song(reading, current.title, current.artist) else None, silent)


def moved(reading, began):
    return (reading is not None and reading.playing and reading.began is None and reading.between is not None
            and not reading.between[0] - CLOSE <= began <= reading.between[1] + CLOSE)


def place(sight, seconds):
    if sight.reading is not None and (sight.reading.began or not sight.reading.playing):
        return sight.reading.began, bool(sight.reading.began)
    return scrobbled(sight.current, sight.before, seconds), False
