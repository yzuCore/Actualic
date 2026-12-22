"""Score music search against a fixed list of songs, using a running audio server.

    py -3.14 scripts/music_benchmark.py --port 2399 [--list] [--plain]

The server's password comes from LAVALINK_PASSWORD and the optional Last.fm key from LASTFM_API_KEY.
It only searches: nothing is played. Song lengths in music_benchmark_songs.json come from Deezer's public
catalogue, not from Last.fm, so the matcher isn't marked against its own source.
"""

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from community.track_matching import altered, by_artist  # noqa: E402
from community.track_search import SearchSuggestions, select_track  # noqa: E402
from core.command_input import ServiceError  # noqa: E402
from core.command_ui import UsageError  # noqa: E402
from lastfm.lastfm_client import LastFmClient  # noqa: E402

CLOSE = 5  # seconds
AT_ONCE = 4
OUTCOMES = {
    "right": "Plays the artist's own upload",
    "copy": "Offers same-length uploads, labelled as other people's",
    "labelled": "Says it couldn't find the original, and shows other versions",
    "unsure": "Offers a menu without saying what is in it",
    "nothing": "Finds nothing, and says so",
    "wrong": "Plays or vouches for the wrong recording",
}


class Server:
    """The one part of the Lavalink client that search uses."""

    def __init__(self, session, port, password):
        self.session, self.port, self.password = session, port, password

    async def get_tracks(self, query):
        async with self.session.get(
            f"http://127.0.0.1:{self.port}/v4/loadtracks", params={"identifier": query},
            headers={"Authorization": self.password},
        ) as response:
            response.raise_for_status()
            result = await response.json()
        kind, data = result["loadType"], result["data"]
        found = [data] if kind == "track" else data if kind == "search" else []
        tracks = [
            SimpleNamespace(
                title=item["info"]["title"], author=item["info"]["author"], uri=item["info"]["uri"],
                duration=item["info"]["length"], source_name=item["info"]["sourceName"], extra={},
            )
            for item in found
        ]
        return SimpleNamespace(tracks=tracks, error=SimpleNamespace(**data) if kind == "error" else None)


def judge(song, found):
    first = found[0] if isinstance(found, list) else found
    length = song.get("seconds")
    changed = altered(first, f"{song['title']} {song['artist']}")
    off = bool(length) and abs(first.duration / 1000 - length) > CLOSE
    if not isinstance(found, list):
        return "wrong" if changed or off or not by_artist(first, song["artist"]) else "right"
    if not isinstance(found, SearchSuggestions):
        return "unsure"
    if found.heading == "Couldn't find the original":
        return "labelled"
    return "wrong" if changed or off else "copy"


async def main():
    options = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    options.add_argument("--port", type=int, default=2334)
    options.add_argument("--list", action="store_true", help="show every song")
    options.add_argument("--songs", type=Path, default=Path(__file__).with_name("music_benchmark_songs.json"))
    options.add_argument("--plain", action="store_true", help='search "artist title" instead of "title by artist"')
    options = options.parse_args()
    songs = json.loads(options.songs.read_text(encoding="utf-8"))
    key = os.getenv("LASTFM_API_KEY")
    catalogue = LastFmClient(key) if key else None
    totals = Counter()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            server = Server(session, options.port, os.environ["LAVALINK_PASSWORD"])
            busy = asyncio.Semaphore(AT_ONCE)
            query = "{artist} {title}" if options.plain else "{title} by {artist}"

            async def score(song):
                async with busy:
                    try:
                        found = await select_track(server, query.format(**song), catalogue=catalogue)
                    except (UsageError, ServiceError) as problem:
                        return "nothing", str(problem)
                first = found[0] if isinstance(found, list) else found
                note = f" [{found.heading}]" if isinstance(found, SearchSuggestions) else ""
                return judge(song, found), (
                    f"{first.title} | {first.author} | {first.duration // 1000}s of {song['seconds']}s{note}"
                )

            for song, (outcome, shown) in zip(songs, await asyncio.gather(*map(score, songs))):
                totals[outcome] += 1
                if options.list:
                    print(f"{outcome:9}{song['title']} by {song['artist']}: {shown}")
    finally:
        if catalogue:
            await catalogue.close()
    print(f"\n{len(songs)} songs, Last.fm {'on' if catalogue else 'off'}")
    for outcome, meaning in OUTCOMES.items():
        print(f"{totals[outcome]:4}  {meaning}")
    return 1 if totals["wrong"] else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
