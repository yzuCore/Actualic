import asyncio
import logging
import random

import aiohttp
from discord.ext import commands

from community import youtube_music as youtube
from community.player_controls import PlaybackStartError, signal_player
from community.radio import before_radio, queue_place
from community.radio_picks import songs_in
from community.track_matching import split_request
from core.command_input import ServiceError
from core.command_ui import UsageError, safe
from lastfm.lastfm_client import LastFmError

log = logging.getLogger(__name__)
MOST = 50
PAUSE = 0.5
ORDERS = {
    "shuffle": "shuffle", "shuffled": "shuffle", "random": "shuffle",
    "least popular": "least", "least": "least", "reverse": "least",
    "most popular": "most", "popular": "most", "most": "most",
}


def split_order(text):
    text = " ".join(text.split())[:200]
    for ending, order in ORDERS.items():
        if text.casefold().endswith(" " + ending):
            return text[:-len(ending)].rstrip(" ,-"), order
    return text, None


class Songs:
    def __init__(self, name, songs, user):
        self.name, self.user = name, user
        self.songs = list({song.key: song for song in songs}.values())[:MOST]
        self.missing = 0

    def note(self, position):
        text = f"{self.name} · {position} of {len(self.songs)}"
        return text + (f"\n-# {self.missing} couldn't be found" if self.missing else "")


def place_after(queue, songs):
    mine = [index for index, track in enumerate(queue) if (getattr(track, "extra", None) or {}).get("set", (None,))[0] is songs]
    return mine[-1] + 1 if mine else before_radio(queue)


async def album_songs(service, text):
    title, artist = split_request(text)
    if not artist:
        body = await service.request("album.search", album=title, limit=1)
        found = ((body.get("results") or {}).get("albummatches") or {}).get("album") or []
        found = found[0] if isinstance(found, list) and found else found
        if not found:
            raise UsageError("No album found with that name. Add the artist, such as `Blonde by Frank Ocean`.")
        title, artist = found["name"], found["artist"]
    album = (await service.request("album.getInfo", album=title, artist=artist, autocorrect=1)).get("album") or {}
    songs = [song for song, *_ in songs_in(album, "tracks")]
    title, artist = str(album.get("name") or title), str(album.get("artist") or artist)
    if not songs:
        raise UsageError(f"Last.fm has no track list for **{safe(title, 100)}** by {safe(artist, 80)}.")
    return f"**{safe(title, 120)}** · {safe(artist, 80)}", songs


async def artist_songs(service, text, order):
    body = await service.request("artist.getTopTracks", artist=text, limit=MOST, autocorrect=1)
    songs = [song for song, *_ in songs_in(body, "toptracks")]
    if not songs:
        raise UsageError(f"Last.fm has no songs for **{safe(text, 100)}**.")
    kind = {"least": "least popular first", "shuffle": "shuffled"}.get(order, "most popular first")
    return f"**{safe(songs[0].artist, 120)}** · {kind}", songs[::-1] if order == "least" else songs


class MusicSets:
    def __init__(self, bot, *, locks, backend, run_music, finder, check):
        self.bot, self.locks, self.backend, self.run_music = bot, locks, backend, run_music
        self.finder, self.check = finder, check
        self.tasks = {}

    def stop(self, guild_id):
        if task := self.tasks.pop(guild_id, None):
            task.cancel()

    async def track(self, songs, position):
        uploads = await self.finder.find(await self.backend(), songs.songs[position], self.bot.lastfm_service)
        if not uploads:
            songs.missing += 1
            return None
        uploads[0].extra.update({"set": (songs, position + 1), "alternatives": uploads[1:]})
        return uploads[0]

    async def play(self, ctx, find):
        guild = ctx.guild
        voice = self.check(guild, ctx.author)
        if guild.id in self.tasks:
            raise UsageError(f"Still adding the last one. Give it a moment, or stop it with `{ctx.clean_prefix}clearqueue`.")
        task = self.tasks[guild.id] = asyncio.current_task()
        try:
            async with ctx.typing():
                try:
                    name, listed, order = await find()
                except (LastFmError, aiohttp.ClientError, TimeoutError) as error:
                    raise UsageError(str(error) or "Last.fm isn't answering. Try again in a minute.") from None
                songs = Songs(name, listed, ctx.author.id)
                if order == "shuffle":
                    random.shuffle(songs.songs)
                started = await self.first(ctx, songs, voice)
            player = self.bot.audio.player_manager.get(guild.id)
            if player is None or started == len(songs.songs) or self.tasks.get(guild.id) is not task:
                return
            following = self.tasks[guild.id] = asyncio.create_task(self.fill(guild, player, songs, started))
            following.add_done_callback(lambda done: self.finished(guild.id, done))
        finally:
            if self.tasks.get(guild.id) is task:
                del self.tasks[guild.id]

    async def first(self, ctx, songs, voice):
        for position in range(min(len(songs.songs), 10)):
            track = await self.track(songs, position)
            if track is None:
                continue
            try:
                await self.run_music(ctx, "play", "", ctx.guild, voice, track)
                return position + 1
            except PlaybackStartError:
                songs.missing += 1
        raise UsageError(f"I couldn't find those songs on {youtube.places()}.")

    def finished(self, guild_id, task):
        if self.tasks.get(guild_id) is task:
            del self.tasks[guild_id]
        if not task.cancelled() and task.exception():
            log.warning("The rest of an album couldn't be lined up (%s).", type(task.exception()).__name__)

    async def fill(self, guild, player, songs, position):
        from lavalink.errors import LavalinkError

        for position in range(position, len(songs.songs)):
            await asyncio.sleep(PAUSE)
            try:
                track = await self.track(songs, position)
            except ServiceError:
                songs.missing += 1
                continue
            if track is None:
                continue
            async with self.locks.setdefault(guild.id, asyncio.Lock()):
                if (self.bot.audio.player_manager.get(guild.id) is not player or len(player.queue) >= 100
                        or not self.bot.community.enabled(guild.id, "music")):
                    return
                fair = self.bot.community.config(guild.id).get("music_fair_queue") is True
                place = queue_place(player, songs.user, fair) if fair else place_after(player.queue, songs)
                player.add(track, requester=songs.user, **({} if place is None else {"index": place}))
                if not player.is_playing and player._next is None:
                    try:
                        await player.play()
                    except (LavalinkError, aiohttp.ClientError, TimeoutError):
                        songs.missing += 1
                signal_player(player)


def install_sets(bot, **parts):
    sets = bot.music_sets = MusicSets(bot, **parts)

    def service():
        if getattr(bot, "lastfm_service", None) is None:
            raise UsageError("Albums and artists need Last.fm, which isn't set up on this copy of Actualic.")
        return bot.lastfm_service

    @bot.command(aliases=["pa"], help="Play a whole album: .playalbum Blonde by Frank Ocean. Add shuffle to mix it up.")
    @commands.guild_only()
    @commands.cooldown(2, 20, commands.BucketType.member)
    async def playalbum(ctx, *, album: str):
        name, order = split_order(album)

        async def find():
            return *await album_songs(service(), name), order

        await sets.play(ctx, find)

    @bot.command(aliases=["discography"], help="Play an artist's songs, most popular first. Add least popular or shuffle to change the order.")
    @commands.guild_only()
    @commands.cooldown(2, 20, commands.BucketType.member)
    async def playartist(ctx, *, artist: str):
        name, order = split_order(artist)

        async def find():
            return *await artist_songs(service(), name, order), order

        await sets.play(ctx, find)

    return sets
