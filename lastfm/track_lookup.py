"""Read recent tracks and play counts from the shared Last.fm client."""

import asyncio

import aiohttp

from lastfm.artwork import ranked_covers
from lastfm.lastfm_features import objects, text_value


def recent_tracks(result):
    recent = result.get("recenttracks") if isinstance(result, dict) else None
    return objects(recent.get("track")) if isinstance(recent, dict) else []


async def current_track(request, lastfm_username, *, include_recent=False, fresh=False):
    tracks = recent_tracks(
        await request(
            "user.getrecenttracks", user=lastfm_username, limit=1, _fresh=fresh
        )
    )
    if not tracks:
        return None
    track = tracks[0]
    attributes = track.get("@attr")
    playing = isinstance(attributes, dict) and attributes.get("nowplaying") == "true"
    if not playing and not include_recent:
        return None
    covers = ranked_covers(objects(track.get("image")))
    rank, cover = covers[0] if covers else (0, None)
    return {
        "artist": text_value(track.get("artist"), "Unknown Artist"),
        "song": text_value(track.get("name"), "Unknown Track"),
        "album": text_value(track.get("album"), "Unknown Album"),
        "url": track.get("url"),
        "cover": cover,
        "cover_rank": rank,
        "covers": [url for _, url in covers],
        "now_playing": playing,
    }


async def artist_total(request, username, artist):
    try:
        result = await request("artist.getInfo", username=username, artist=artist, autocorrect=1)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return "Unavailable"
    info = result.get("artist") if isinstance(result, dict) else None
    stats = info.get("stats") if isinstance(info, dict) else None
    return stats.get("userplaycount", "Unavailable") if isinstance(stats, dict) else "Unavailable"


async def track_total(request, username, artist, track):
    try:
        result = await request("track.getInfo", username=username, artist=artist, track=track)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return "Unavailable"
    info = result.get("track") if isinstance(result, dict) else None
    return info.get("userplaycount", 0) if isinstance(info, dict) else "Unavailable"
