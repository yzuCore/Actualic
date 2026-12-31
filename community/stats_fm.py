import asyncio
from collections import OrderedDict, deque
from datetime import datetime
import json
import re
import sqlite3
from statistics import median
import time
from urllib.parse import quote

import aiohttp
import discord
from discord.ext import commands

from community.lyrics import clean_title
from community.song_clock import (
    FAILED, LAG, REFRESH, Playing, Reading, lastfm_name, look, on_profile, same_song, start_from, untouched,
)
from community.track_matching import name_key
from core import application_emojis as icons
from core.command_ui import OwnedView, UsageError, card
from core.modules import Module
from database.storage import _connection

ADDRESS = "https://api.stats.fm/api/v1/"
APPLE_SEARCH = "https://itunes.apple.com/search"
AGENT = "Actualic/1.0 (https://github.com/yzuCore/Actualic)"
GREEN = 0x1ED760
MAX_BYTES = 1024 * 1024
RENOWN = 20
EVERY = 2
LINK = re.compile(r"(?:https?://)?(?:www\.)?stats\.fm/(?:user/)?([^/?#\s]{1,64})/?(?:[?#]\S*)?", re.I)
SHORT_RELEASE = re.compile(r"\s+-\s+(?:single|ep)$", re.I)
NAME = re.compile(r"[^/?#\s]{1,64}")
STORES = {
    "spotify": ("Spotify", re.compile(r"[A-Za-z0-9]{22}"), "https://open.spotify.com/track/{}", "https://open.spotify.com/search/{}"),
    "apple": ("Apple Music", re.compile(r"\d{1,20}"), "https://music.apple.com/us/song/{}", "https://music.apple.com/us/search?term={}"),
}


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS stats_fm_links (
        member INTEGER PRIMARY KEY, profile TEXT NOT NULL, since INTEGER NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS stats_fm_zones (member INTEGER PRIMARY KEY, zone TEXT NOT NULL)")


def run(root, work):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        return work(db)


def linked_profile(db, member):
    try:
        row = db.execute("SELECT profile FROM stats_fm_links WHERE member=?", (member,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def saved_zone(db, member):
    try:
        row = db.execute("SELECT zone FROM stats_fm_zones WHERE member=?", (member,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def save_zone(db, member, zone):
    return db.execute("INSERT OR REPLACE INTO stats_fm_zones SELECT member, ? FROM stats_fm_links WHERE member=?",
                      (zone, member)).rowcount > 0


def forget_member(db, member):
    prepare(db)
    db.execute("DELETE FROM stats_fm_links WHERE member=?", (member,))
    db.execute("DELETE FROM stats_fm_zones WHERE member=?", (member,))


def profile_name(text):
    text = str(text or "").strip().strip("<>").removeprefix("@")
    if found := LINK.fullmatch(text):
        return found[1]
    return text if NAME.fullmatch(text) else None


def first_id(ids, store):
    pattern = STORES["apple" if store == "appleMusic" else store][1]
    return next((str(value) for value in (ids.get(store) or ()) if pattern.fullmatch(str(value))), None)


class StatsFm:
    def __init__(self, root):
        self.root = root
        self.seen = OrderedDict()
        self.lags = {}
        self.places = {}
        self.asking = {}
        self.covers = OrderedDict()
        self.artists = OrderedDict()

    async def linked(self, member):
        def read():
            with _connection(self.root) as db:
                return linked_profile(db, member)
        return await asyncio.to_thread(read)

    async def zone(self, member):
        def read():
            with _connection(self.root) as db:
                return saved_zone(db, member)
        return await asyncio.to_thread(read)

    async def set_zone(self, member, zone):
        return await asyncio.to_thread(run, self.root, lambda db: save_zone(db, member, zone))

    async def link(self, member, profile):
        await asyncio.to_thread(run, self.root, lambda db: db.execute(
            "INSERT OR REPLACE INTO stats_fm_links VALUES (?,?,?)", (member, profile, int(time.time()))))

    async def unlink(self, member):
        await asyncio.to_thread(run, self.root, lambda db: forget_member(db, member))

    async def ask(self, url, **params):
        timeout = aiohttp.ClientTimeout(total=6)
        async with aiohttp.ClientSession(headers={"User-Agent": AGENT}, timeout=timeout) as session:
            async with session.get(url, params=params, allow_redirects=False) as response:
                if response.status == 404:
                    return None, True
                response.raise_for_status()
                if response.status != 200:
                    raise ValueError("unexpected answer")
                body = b""
                async for part in response.content.iter_chunked(65536):
                    body += part
                    if len(body) > MAX_BYTES:
                        raise ValueError("too long")
                fresh = response.headers.get("CF-Cache-Status", "").upper() in {"MISS", "EXPIRED", "DYNAMIC", "BYPASS"}
                return json.loads(body), fresh

    async def profile(self, name):
        answer, _ = await self.ask(f"{ADDRESS}users/{quote(name, safe='')}")
        return answer["item"] if answer else None

    async def connect(self, member, text):
        name = profile_name(text)
        if name is None:
            raise UsageError("Paste your stats.fm link, such as `https://stats.fm/yourname`.")
        try:
            profile = await self.profile(name)
        except FAILED:
            raise UsageError("stats.fm isn't responding right now. Try again in a minute.") from None
        if profile is None:
            raise UsageError("stats.fm has no profile with that name. Copy the link from your profile's share button.")
        shows = profile.get("privacySettings") or {}
        if not (shows.get("profile") and shows.get("currentlyPlaying")):
            raise UsageError("That profile is private. In stats.fm's privacy settings, make your profile and what you're "
                             "currently playing public, then try again.")
        await self.link(member, str(profile["id"]))

    async def reading(self, member):
        profile = await self.linked(member)
        if profile is None:
            return None
        if profile not in self.asking:
            task = self.asking[profile] = asyncio.create_task(self.look(profile))
            task.add_done_callback(lambda _: self.asking.pop(profile, None))
        return await asyncio.shield(self.asking[profile])

    async def look(self, profile):
        looked, item, earliest, latest = self.seen.get(profile, (0, None, 0, 0))
        if time.time() - looked >= EVERY:
            asked = time.time()
            answer, fresh = await self.ask(f"{ADDRESS}users/{quote(profile, safe='')}/streams/current")
            now, new = time.time(), (answer or {}).get("item")
            if fresh:
                earliest, latest = asked - LAG, now
                if new:
                    self.learn(profile, new, earliest, latest)
            elif new != item or not looked:
                earliest, latest = max(looked, now - REFRESH), now
            item = new
            self.seen[profile] = now, item, earliest, latest
            self.seen.move_to_end(profile)
            while len(self.seen) > 200:
                gone, _ = self.seen.popitem(last=False)
                self.lags.pop(gone, None)
                self.places.pop(gone, None)
        return self.read(item, earliest, latest, self.lag(profile), self.places.get(profile)) if item else None

    async def start_over(self, member):
        profile = await self.linked(member)
        self.seen.pop(profile, None)
        self.places.pop(profile, None)

    def lag(self, profile):
        return median(self.lags.get(profile) or [LAG])

    def learn(self, profile, item, earliest, latest):
        if item["isPlaying"] is not True:
            return
        progress, changed = item["progressMs"] / 1000, datetime.fromisoformat(item["date"]).timestamp()
        if untouched(progress, changed, earliest, latest):
            self.lags.setdefault(profile, deque(maxlen=5)).append(min(3, max(0, latest - progress - changed)))
            return
        if profile not in self.places or abs(self.places[profile][0] - changed) > 0.5:
            self.places[profile] = changed, deque(maxlen=5)
        began = start_from(progress, changed, earliest, latest, self.lag(profile))
        if began is not None:
            self.places[profile][1].append(began)

    @staticmethod
    def read(item, earliest, latest, lag=LAG, placed=None):
        track, playing = item["track"], item["isPlaying"] is True
        ids, albums = track.get("externalIds") or {}, track.get("albums") or ()
        changed = datetime.fromisoformat(item["date"]).timestamp()
        progress = item["progressMs"] / 1000
        began = start_from(progress, changed, earliest, latest, lag) if playing else None
        if playing and placed and abs(placed[0] - changed) <= 0.5 and placed[1] and not untouched(progress, changed, earliest, latest):
            began = median(placed[1])
        return Reading(track["name"], ", ".join(artist["name"] for artist in track["artists"]), began,
                       track["durationMs"] / 1000 if track.get("durationMs") else None,
                       albums[0].get("image") if albums else None, playing, latest,
                       first_id(ids, "spotify"), first_id(ids, "appleMusic"), (earliest - lag - progress, latest - progress))

    async def cover(self, album, artist):
        def name(text):
            return name_key(SHORT_RELEASE.sub("", text))

        key = name(album), name_key(artist)
        if not all(key):
            return None
        until, address = self.covers.get(key, (0, None))
        if time.time() < until:
            return address
        answer, _ = await self.ask(f"{ADDRESS}search", query=SHORT_RELEASE.sub("", album)[:200], type="album", limit="20")
        address = next((row["image"] for row in ((answer or {}).get("items") or {}).get("albums", ())
                        if row.get("image") and name(row["name"]) == key[0]
                        and any(name_key(person["name"]) == key[1] for person in row["artists"])), None)
        self.covers[key] = time.time() + (86400 if address else 3600), address
        while len(self.covers) > 500:
            self.covers.popitem(last=False)
        return address

    async def artist(self, artist):
        key = name_key(artist)
        if not key:
            return None, []
        until, found = self.artists.get(key, (0, None))
        if time.time() < until:
            return found
        answer, _ = await self.ask(f"{ADDRESS}search", query=artist[:200], type="artist", limit="20")
        same = sorted((row for row in ((answer or {}).get("items") or {}).get("artists", ()) if name_key(row["name"]) == key),
                      key=lambda row: row.get("followers") or 0, reverse=True)
        clear = same and (len(same) == 1 or (same[0].get("followers") or 0) >= RENOWN * max(same[1].get("followers") or 0, 1))
        found = (same[0].get("image"), list(same[0].get("genres") or ())) if clear else (None, [])
        self.artists[key] = time.time() + (86400 if clear else 3600), found
        while len(self.artists) > 1000:
            self.artists.popitem(last=False)
        return found

    async def find(self, store, title, artist):
        title = clean_title(title, artist)
        answer, _ = await self.ask(f"{ADDRESS}search", query=title[:200], type="track", limit="20")
        for row in ((answer or {}).get("items") or {}).get("tracks", ()):
            credit = ", ".join(person["name"] for person in row["artists"])
            if same_song(Playing(row["name"], credit, 0), title, artist) and \
                    (found := first_id(row["externalIds"], "appleMusic" if store == "apple" else store)):
                return found
        if store == "apple":
            answer, _ = await self.ask(APPLE_SEARCH, term=f"{title} {artist}"[:200], entity="song", limit="10")
            for row in (answer or {}).get("results", ()):
                address = str(row.get("trackViewUrl", ""))
                if same_song(Playing(row.get("trackName", ""), row.get("artistName", ""), 0), title, artist) and \
                        address.startswith("https://music.apple.com/"):
                    return address.partition("&uo=")[0]
        return None


class ProfileForm(discord.ui.Modal, title="Connect stats.fm"):
    profile = discord.ui.TextInput(label="Your stats.fm link or username", placeholder="https://stats.fm/yourname", max_length=200)

    def __init__(self, panel):
        super().__init__(timeout=600)
        self.panel = panel

    async def on_submit(self, interaction):
        await interaction.response.defer()
        try:
            await self.panel.stats.connect(interaction.user.id, self.profile.value)
        except UsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await self.panel.redraw(interaction, True)


class LinkPanel(OwnedView):
    def __init__(self, ctx, stats, linked, *, without=None, then=None):
        super().__init__(ctx)
        self.timeout = 600
        self.stats, self.linked, self.without, self.then = stats, linked, without, then
        self.connect.emoji = icons.icon("statsfm_logo")
        self.arrange()

    def arrange(self):
        self.clear_items()
        self.connect.label = "Change profile" if self.linked else "Connect"
        self.connect.style = discord.ButtonStyle.secondary if self.linked else discord.ButtonStyle.success
        self.add_item(self.connect)
        if self.linked:
            self.add_item(self.disconnect)
        else:
            self.add_item(discord.ui.Button(label="Get stats.fm", url="https://stats.fm"))
        if self.without and not self.linked:
            self.skip.label = self.without[0]
            self.add_item(self.skip)

    def embed(self):
        p = getattr(self.ctx, "clean_prefix", ".")
        if self.linked:
            return card(None, icons.prefix("statsfm_logo", "**stats.fm is connected**") + "\n\n"
                        + (self.then or f"Play something, then use `{p}lyrics`, or press **Lyrics** on `{p}fm`."), colour=GREEN)
        return card(None, icons.prefix("statsfm_logo", "**Connect stats.fm**") + "\n\n"
                    "This shows Actualic which song you're playing on Spotify or Apple Music, and how far in you are, so lyrics "
                    f"keep time. `{p}listening` can show your listening time too.\n\n"
                    f"**It doesn't track your listening.** It's only checked when you use lyrics, a song link or `{p}listening`, and "
                    "nothing you play is saved. Your profile isn't shown to anyone here.\n\n"
                    "-# On stats.fm, your profile and what you're currently playing need to be public.", colour=GREEN)

    async def redraw(self, interaction, linked):
        self.linked = linked
        self.arrange()
        await interaction.edit_original_response(embed=self.embed(), view=self)

    @discord.ui.button(label="Connect", style=discord.ButtonStyle.success)
    async def connect(self, interaction, button):
        await interaction.response.send_modal(ProfileForm(self))

    @discord.ui.button(label="Disconnect", style=discord.ButtonStyle.danger)
    async def disconnect(self, interaction, button):
        await interaction.response.defer()
        await self.stats.unlink(interaction.user.id)
        await self.redraw(interaction, False)

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary)
    async def skip(self, interaction, button):
        await self.without[1](interaction)


class StatsFmCommands(commands.Cog):
    def __init__(self, bot, root):
        self.bot = bot
        self.stats = bot.stats_fm = StatsFm(root)

    async def cog_load(self):
        await asyncio.to_thread(run, self.stats.root, lambda db: db.execute("DROP TABLE IF EXISTS web_scrobbler_links"))

    @commands.command(aliases=["stats.fm"])
    @commands.cooldown(3, 30, commands.BucketType.user)
    async def statsfm(self, ctx):
        """Connect stats.fm, so lyrics keep time with Spotify or Apple Music."""
        view = LinkPanel(ctx, self.stats, await self.stats.linked(ctx.author.id) is not None)
        view.message = await ctx.send(embed=view.embed(), view=view, as_written=True)

    async def song_link(self, ctx, store):
        label, _, address, search = STORES[store]
        async with ctx.typing():
            for activity in getattr(ctx.author, "activities", ()):
                if store == "spotify" and isinstance(activity, discord.Spotify) and activity.track_id:
                    return address.format(activity.track_id)
            song, found = on_profile(self.bot, ctx.author.id, ctx.guild), None
            if song is None:
                try:
                    sight = await look(self.bot, ctx.author.id)
                except FAILED:
                    raise UsageError("I couldn't check what you're playing. Try again in a minute.") from None
                if sight is None:
                    p = ctx.clean_prefix
                    linked = lastfm_name(self.bot, ctx.author.id) or await self.stats.linked(ctx.author.id)
                    raise UsageError("You're not playing anything right now." if linked else
                                     f"Connect stats.fm with `{p}statsfm` or Last.fm with `{p}fmlogin` first.")
                song, found = sight.current, getattr(sight.reading, store, None)
            if found is None:
                try:
                    found = await self.stats.find(store, song.title, song.artist)
                except FAILED:
                    found = None
        if found is None:
            wanted = quote(f"{clean_title(song.title, song.artist)} {song.artist}"[:200], safe="")
            return f"I couldn't find the exact song on {label}, so here's a search: {search.format(wanted)}"
        return found if found.startswith("https://") else address.format(found)

    @commands.command()
    @commands.cooldown(3, 15, commands.BucketType.user)
    async def spotify(self, ctx):
        """Send a Spotify link to the song you're playing."""
        await ctx.send(await self.song_link(ctx, "spotify"), as_written=True)

    @commands.command()
    @commands.cooldown(3, 15, commands.BucketType.user)
    async def applemusic(self, ctx):
        """Send an Apple Music link to the song you're playing."""
        await ctx.send(await self.song_link(ctx, "apple"), as_written=True)


MODULE = Module(
    name="stats-fm",
    title="stats.fm",
    summary="Keep lyrics in time through stats.fm, see your listening time, and share links to your song.",
    category="Music",
    cogs=(lambda ctx: StatsFmCommands(ctx.bot, ctx.runtime),),
    files=("community/stats_fm.py", "community/song_clock.py"),
    forget_member=forget_member,
    configurable=False,
)
