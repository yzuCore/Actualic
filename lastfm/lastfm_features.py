from core import application_emojis as icons
from core import theme
import asyncio
from datetime import datetime, timezone
import logging
from weakref import WeakValueDictionary
import json
from pathlib import Path
import re
import time
import uuid

import discord
from discord.ext import commands
from community.music_ui import song_bar
from database.configuration import Configuration
from core.command_ui import usage_text
from lastfm.lastfm_client import LastFmError, SessionStore, valid_auth_value
from database.storage import _connection
from lastfm.artwork import ArtworkColours
from lastfm.listening import ListeningIndex, clear_index
from lastfm.account_views import (
    objects,
    text_value,
    public_url,
    count,
    username_value,
    track_query,
    AccountGeneration,
    SettingsView,
    TrackView,
    LoginView,
    settings_card,
)

DEFAULT_SETTINGS = {
    "layout": "compact",
    "color": "auto",
    "artwork": "thumbnail",
    "album": True,
    "scrobbles": True,
    "buttons": True,
    "reactions": "off",
    "bar": False,
}
PERIOD_LABELS = {"7day": "Last 7 days", "1month": "Last month", "3month": "Last 3 months", "6month": "Last 6 months",
                 "12month": "Last year", "overall": "All time"}
PERIODS = set(PERIOD_LABELS)


SYNC_IDLE_SECONDS = 10
SYNC_BUSY_SECONDS = 1
SYNC_BATCH = 4
SYNC_TURN_PAGES = 3


class LastFmFeatures:
    def __init__(self, bot, root, client, request, users, save_users):
        self.bot, self.root, self.client = bot, Path(root), client
        self.request, self.users, self.save_users = request, users, save_users
        self.settings_path = self.root / "lastfm_settings.json"
        self.preferences = Configuration(self.settings_path)
        self.sessions = SessionStore(self.root / ".lastfm_sessions.json")
        self.pending = {}
        self.generations = WeakValueDictionary()
        self.sync_worker = None
        self.write_lock = asyncio.Lock()
        self.artwork_colours = ArtworkColours()
        self.index = ListeningIndex(self)

    def generation(self, user_id):
        key = str(user_id)
        generation = self.generations.get(key)
        if generation is None:
            generation = self.generations[key] = AccountGeneration()
        return generation

    def invalidate_generation(self, user_id):
        self.generations.pop(str(user_id), None)

    def require_generation(self, user_id, epoch):
        if epoch is not self.generation(user_id):
            raise LastFmError("That Last.fm panel expired. Open a new panel.")

    def start_sync_worker(self):
        if self.sync_worker is None or self.sync_worker.done():
            self.sync_worker = asyncio.create_task(self.sync_in_background())

    async def sync_in_background(self):
        logger = logging.getLogger(__name__)
        delay = SYNC_IDLE_SECONDS
        while True:
            await asyncio.sleep(delay)
            delay = SYNC_IDLE_SECONDS
            if not self.client.can_auth or self.index.retry_until > time.time():
                continue
            try:
                users = await asyncio.to_thread(
                    self.index.checkpoints.due, int(time.time()), SYNC_BATCH
                )
                for user in users:
                    try:
                        await self.index.sync(user, pages=SYNC_TURN_PAGES)
                    except LastFmError:
                        if self.index.retry_until > time.time():
                            break
                if users:
                    delay = SYNC_BUSY_SECONDS
            except OSError:
                logger.warning("Could not run the Last.fm sync batch.")

    def persist_link(self, user_id, username, key, record):
        root = self.root
        session = {
            "username": username,
            "protected_key": self.sessions.protector.protect(key),
        }
        with _connection(root) as db:
            db.execute("BEGIN IMMEDIATE")
            clear_index(db, user_id)
            db.executemany(
                """INSERT INTO state VALUES (?,?,?) ON CONFLICT(collection,record_key)
                   DO UPDATE SET value=excluded.value""",
                [
                    (name, str(user_id), json.dumps(value))
                    for name, value in (
                        ("user_data.json", record),
                        (".lastfm_sessions.json", session),
                    )
                ],
            )

    async def link(self, user_id, username, key):
        self.invalidate_generation(user_id)
        record = dict(self.users().get(str(user_id), {}))
        record.update(lastfm_username=username, verified=True, authenticated=True)
        work = asyncio.create_task(
            asyncio.to_thread(self.persist_link, user_id, username, key, record)
        )
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:
            await work
            self.users()[str(user_id)] = record
            self.pending.pop(user_id, None)
            raise
        self.users()[str(user_id)] = record
        self.client.invalidate()

    async def restore_legacy_authorization(self, user_id, record):
        username = record.get("lastfm_username")
        if not record.get("verified") or not username:
            return record
        try:
            key = await asyncio.to_thread(self.sessions.get, user_id, username)
        except LastFmError, OSError, ValueError, KeyError, TypeError:
            return record
        if not valid_auth_value(key):
            return record
        updated = {**record, "authenticated": True}

        def persist():
            with _connection(self.root) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "UPDATE state SET value=? WHERE collection='user_data.json' AND record_key=?",
                    (json.dumps(updated), str(user_id)),
                )

        work = asyncio.create_task(asyncio.to_thread(persist))
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:
            await work
            self.users()[str(user_id)] = updated
            raise
        self.users()[str(user_id)] = updated
        return updated

    def revoke_session(self, user_id, record):
        with _connection(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            clear_index(db, user_id)
            db.execute(
                "DELETE FROM state WHERE collection='.lastfm_sessions.json' AND record_key=?",
                (str(user_id),),
            )
            if record:
                db.execute(
                    "UPDATE state SET value=? WHERE collection='user_data.json' AND record_key=?",
                    (json.dumps(record), str(user_id)),
                )

    async def update_from_view(self, epoch, user_id, option, value):
        async with self.write_lock:
            self.require_generation(user_id, epoch)
            work = asyncio.create_task(
                asyncio.to_thread(self.update_setting, user_id, option, value)
            )
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                await work
                raise

    def account(self, user_id, explicit=None):
        if explicit:
            return username_value(explicit)
        record = self.users().get(str(user_id), {})
        if not record.get("verified"):
            raise LastFmError("Use .fmlogin to link your Last.fm account.")
        return username_value(record.get("lastfm_username"))

    def settings(self, user_id):
        values = self.preferences.data.get(str(user_id), {})
        if not isinstance(values, dict):
            raise LastFmError("Your Last.fm settings could not be read.")
        settings = dict(DEFAULT_SETTINGS)
        for key, value in values.items():
            if key in settings:
                settings[key] = self.parse_setting(key, str(value))
        return settings

    @staticmethod
    def parse_setting(option, value):
        value = (value or "").strip().lower()
        choices = {
            "layout": {"detailed", "compact", "minimal"},
            "artwork": {"thumbnail", "large", "off"},
            "reactions": {"off", "heart", "thumbs"},
        }
        if option == "color":
            if value == "auto":
                return value
            if not re.fullmatch(r"#?[0-9a-f]{6}", value):
                raise LastFmError("Use `auto`, or a colour code such as #9B59B6.")
            return "#" + value.lstrip("#")
        if option in choices:
            if value not in choices[option]:
                raise LastFmError(
                    f'Choose {", ".join(sorted(choices[option]))} for {option}.'
                )
            return value
        if option in {"album", "scrobbles", "buttons", "bar"}:
            if value not in {"on", "off", "true", "false"}:
                raise LastFmError("Choose on or off.")
            return value in {"on", "true"}
        raise LastFmError(
            "Choose one of these: layout, colour, artwork, album, scrobbles, buttons, bar, reactions, reset or preview."
        )

    def update_setting(self, user_id, option, value):
        option = {"colour": "color", "style": "layout", "cover": "artwork"}.get(
            option.lower(), option.lower()
        )
        if option == "reset":
            self.preferences.remove(user_id)
        else:
            self.preferences.patch(user_id, {option: self.parse_setting(option, value)})

    @staticmethod
    def embed_colour(settings, artwork_colour=theme.BRAND):
        if settings["color"] == "auto":
            return artwork_colour
        return int(settings["color"][1:], 16)

    async def track_colour(self, user_id, track):
        settings = self.settings(user_id)
        auto = settings["color"] == "auto"
        if not auto and settings["artwork"] == "off":
            return None
        urls = [url for url in track.get("covers") or [track.get("cover")] if self.artwork_colours.trusted(url)]
        early = asyncio.create_task(self.artwork_colours.get(urls[0])) if auto and urls else None
        try:
            cover = await self.find_cover(user_id, settings, track, urls)
            track["cover"] = cover
            return await self.cover_colour(cover, early) if auto else None
        finally:
            if early is not None:
                early.cancel()

    async def cover_colour(self, cover, early):
        for find in (lambda: early, lambda: self.artwork_colours.get(cover) if cover else None):
            if (task := find()) is None:
                continue
            try:
                async with asyncio.timeout(2):
                    if (colour := await task) is not None:
                        return colour
            except TimeoutError:
                pass
        return None

    async def track_images(self, user_id, track):
        try:
            body = await self.request("track.getInfo", username=self.account(user_id), artist=track["artist"],
                                      track=track["song"], autocorrect=1)
        except (LastFmError, KeyError):
            return []
        info = body.get("track")
        album = info.get("album") if isinstance(info, dict) else None
        return objects(album.get("image")) if isinstance(album, dict) else []

    async def find_cover(self, user_id, settings, track, urls):
        from lastfm.artwork import SHARP, ranked_covers
        from lastfm.profile_cards import album_cover

        deadline = asyncio.get_running_loop().time() + 4
        cover, size = await self.artwork_colours.best(urls, timeout=1.5)
        if not cover and urls:
            cover = urls[0]
        album, artist = track.get("album"), track.get("artist")
        minimum = 16 if settings["artwork"] == "off" else 300
        if size < minimum and album and album != "Unknown Album" and artist:
            try:
                async with asyncio.timeout_at(deadline):
                    body = await self.request("album.getInfo", artist=artist, album=album, autocorrect=0)
            except (LastFmError, TimeoutError):
                body = {}
            info = body.get("album")
            if isinstance(info, dict) and (
                text_value(info.get("name"), "").strip().casefold() == album.strip().casefold()
                and text_value(info.get("artist"), "").strip().casefold() == artist.strip().casefold()
            ):
                extra = [url for _, url in ranked_covers(objects(info.get("image")))]
                fallback, fallback_size = await self.artwork_colours.best(
                    extra, timeout=max(0, deadline - asyncio.get_running_loop().time())
                )
                if fallback_size > size:
                    cover, size = fallback, fallback_size
        if not cover:
            try:
                async with asyncio.timeout_at(deadline):
                    extra = [url for _, url in ranked_covers(await self.track_images(user_id, track))]
                    cover, size = await self.artwork_colours.best(extra, timeout=1.5)
            except TimeoutError:
                pass
        if cover:
            deadline = min(deadline, asyncio.get_running_loop().time() + 1)
        if settings["artwork"] != "off" and size < SHARP and not (cover and self.artwork_colours.animated(cover)):
            try:
                async with asyncio.timeout_at(deadline):
                    other = await album_cover(self, album, artist)
                    if other and await self.artwork_colours.resolution(other) > size:
                        cover = other
            except TimeoutError:
                pass
        return cover

    def render_track(
        self,
        user_id,
        username,
        track,
        scrobbles,
        avatar=None,
        *,
        artwork_colour=None,
        track_scrobbles=None,
        display_name=None,
    ):
        settings = self.settings(user_id)
        artist = f"**{discord.utils.escape_markdown(track['artist'][:400])}**"
        album = discord.utils.escape_markdown(track.get("album", "Unknown Album"))[:800]
        song = discord.utils.escape_markdown(track["song"])[:252].rstrip("\\")
        embed = discord.Embed(
            title=f"**{song}**",
            url=public_url(track.get("url")),
            color=self.embed_colour(settings, artwork_colour),
        )
        album_line = f"\n*{album}*" if settings["album"] and album else ""
        if settings["layout"] == "detailed":
            embed.description = artist + album_line
        elif settings["layout"] == "compact":
            embed.description = artist + (f" · *{album}*" if album_line else "")
        else:
            embed.description = artist + album_line
        status = "Now playing" if track.get("now_playing", True) else "Last played"
        embed.set_author(
            name=f"{display_name or username} · {status}"[:256], icon_url=avatar
        )
        if settings["scrobbles"]:
            counts = []
            for count, label in (
                (scrobbles, "artist scrobbles"),
                (track_scrobbles, "track scrobbles"),
            ):
                if (
                    count is not None
                    and str(count).isascii()
                    and str(count).isdigit()
                    and len(str(count)) <= 20
                ):
                    counts.append(f"{int(count):,} {label}")
            if counts:
                embed.set_footer(text="  ·  ".join(counts))
        cover = public_url(track.get("cover"))
        if cover and settings["artwork"] == "thumbnail":
            embed.set_thumbnail(url=cover)
        elif cover and settings["artwork"] == "large":
            embed.set_image(url=cover)
        return embed

    def preview(self, user_id):
        embed = self.render_track(
            user_id,
            "your-profile",
            {
                "song": "Example track",
                "artist": "Example artist",
                "album": "Example album",
                "cover": None,
                "url": None,
            },
            42,
            track_scrobbles=8,
            artwork_colour=theme.BRAND,
        )
        if self.settings(user_id)["bar"]:
            embed.description += "\n\n" + song_bar(75_000, 180_000)
        return embed

    def settings_embeds(self, user_id):
        settings = self.settings(user_id)
        return [settings_card(settings, self.embed_colour(settings)), self.preview(user_id)]

    def track_view(self, user_id, track, loved=None):
        return (
            TrackView(self, user_id, track["artist"], track["song"], loved)
            if self.settings(user_id)["buttons"]
            else None
        )

    async def react(self, user_id, message):
        mode = self.settings(user_id)["reactions"]
        for emoji in {"off": (), "heart": ("❤️",), "thumbs": ("👍", "👎")}[mode]:
            try:
                await message.add_reaction(emoji)
            except discord.HTTPException:
                break

    async def latest(self, user_id):
        result = await self.request(
            "user.getrecenttracks", user=self.account(user_id), limit=1
        )
        tracks = objects(result.get("recenttracks", {}).get("track"))
        if not tracks:
            raise LastFmError(
                "Last.fm shows nothing played recently. Add an artist, or `artist | track`."
            )
        return text_value(tracks[0].get("artist")), text_value(tracks[0].get("name"))

    async def track_metadata(self, username, artist, track, *, fresh=False):
        result = await self.request(
            "track.getInfo",
            username=username,
            artist=artist,
            track=track,
            _fresh=fresh,
            autocorrect=1,
        )
        info = result.get("track")
        if not isinstance(info, dict):
            return None, None
        raw = str(info.get("userloved"))
        loved = raw == "1" if raw in {"0", "1"} else None
        return info.get("userplaycount"), loved

    async def toggle_love(self, user_id, artist, track, displayed, *, epoch):
        async with self.write_lock:
            self.require_generation(user_id, epoch)
            username = self.account(user_id)
            _, loved = await self.track_metadata(username, artist, track, fresh=True)
            if loved is None:
                raise LastFmError(
                    "Last.fm did not report the love status. Try again shortly."
                )
            if displayed is not loved:
                return loved, False
            await self._set_love(user_id, username, artist, track, not loved)
            return not loved, True

    async def love(self, user_id, artist, track, loved, *, epoch=None):
        async with self.write_lock:
            if epoch is not None:
                self.require_generation(user_id, epoch)
            await self._set_love(user_id, self.account(user_id), artist, track, loved)

    async def _set_love(self, user_id, username, artist, track, loved):
        if not self.client.can_auth:
            raise LastFmError("Last.fm sign-in isn't set up on this copy of Actualic. The person who runs it can turn it on.")
        session = await asyncio.to_thread(self.sessions.get, user_id, username)
        try:
            await self.request(
                "track.love" if loved else "track.unlove",
                _signed=True,
                _post=True,
                artist=artist,
                track=track,
                sk=session,
            )
        except LastFmError as error:
            if error.code == 9:
                await asyncio.to_thread(self.sessions.remove, user_id)
            raise
        self.client.invalidate()

    async def login(self, ctx, *, expected=None):
        if not self.client.can_auth:
            raise LastFmError(
                "Last.fm sign-in isn't set up on this copy of Actualic. The person who runs it can turn it on."
            )
        nonce = uuid.uuid4().hex
        async with self.write_lock:
            self.pending[ctx.author.id] = nonce
        try:
            await self._deliver_login(ctx, nonce, expected)
        except Exception, asyncio.CancelledError:
            if self.pending.get(ctx.author.id) == nonce:
                self.pending.pop(ctx.author.id, None)
            raise

    async def _deliver_login(self, ctx, nonce, expected):
        interaction = getattr(ctx, "interaction", None)
        try:
            if interaction:
                message = await ctx.send("Preparing your private Last.fm authorisation link…", ephemeral=True, as_written=True)
            else:
                message = await ctx.author.send(
                    "Preparing your private Last.fm authorisation link…",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except discord.Forbidden:
            raise LastFmError(
                "Enable direct messages from this bot, then run .fmlogin again."
            ) from None
        result = await self.request("auth.getToken", _signed=True)
        if self.pending.get(ctx.author.id) != nonce:
            raise LastFmError(
                "That sign-in link has been replaced. Use the newest one."
            )
        token = result.get("token")
        if not valid_auth_value(token):
            raise LastFmError(
                "Last.fm didn't send back a sign-in link. Try again in a minute."
            )
        view = LoginView(self, ctx.author.id, token, nonce, expected)
        try:
            await message.edit(
                content="Authorise Actualic on Last.fm using the link below, then click **Finish linking** here. This lets Actualic love/unlove tracks when you ask. The controls expire in 10 minutes. Never share this private link.",
                view=view,
            )
        except discord.HTTPException:
            view.token = None
            view.stop()
            raise LastFmError(
                "Actualic couldn't DM you the sign-in link. Allow DMs from this server, then run .fmlogin again."
            ) from None
        if ctx.guild is not None and not interaction:
            await ctx.send("📬 Check your DMs for the Last.fm authorisation link.")

    async def dress(self, user_id, artist, *embeds):
        from lastfm.profile_cards import artist_picture

        picture, colour = await artist_picture(self, artist)
        if picture:
            for embed in embeds:
                embed.set_thumbnail(url=picture)
        for embed in embeds:
            embed.colour = self.embed_colour(self.settings(user_id), colour)

    async def weekly(self, ctx, query):
        parts = [part.strip() for part in (query or "").split("|", 1)]
        artist = parts[0]
        username = self.account(ctx.author.id, parts[1] if len(parts) > 1 else None)
        result = await self.request("user.getWeeklyArtistChart", user=username)
        chart = result.get("weeklyartistchart", {})
        items = objects(chart.get("artist"))
        attrs = chart.get("@attr", {})
        start, end = count(attrs.get("from")), count(attrs.get("to"))
        if not start or not end or end <= start:
            raise LastFmError(
                "Last.fm did not provide a dated weekly chart for this user yet."
            )
        period = f"<t:{start}:D> – <t:{end}:D>"
        embed = discord.Embed(
            title=icons.prefix("lastfm_top", f"{username}'s week in artists", limit=256),
            color=self.embed_colour(self.settings(ctx.author.id)),
        )
        if artist:
            info = (
                await self.request("artist.getInfo", artist=artist, autocorrect=1)
            ).get("artist", {})
            canonical = info.get("name")
            if not canonical:
                raise LastFmError("Last.fm could not find that artist.")
            matched = next(
                (
                    item
                    for item in items
                    if str(item.get("name", "")).casefold() == canonical.casefold()
                ),
                None,
            )
            plays = count(matched.get("playcount")) if matched else 0
            embed.description = (
                f"## {plays:,}\n-# scrobbles of **{discord.utils.escape_markdown(canonical)[:200]}** · {period}"
            )
        else:
            ranked = sorted(
                items, key=lambda item: count(item.get("playcount")), reverse=True
            )[:10]
            rows = "\n".join(
                f'`{index:>2}`  {discord.utils.escape_markdown(text_value(item.get("name")))[:160]} · **{count(item.get("playcount")):,}**'
                for index, item in enumerate(ranked, 1)
            )
            embed.description = f"-# {period}\n\n" + (rows or "No scrobbles in this chart period.")
            total = sum(count(item.get("playcount")) for item in items)
            if items:
                embed.set_footer(text=f"{total:,} scrobbles")
        await self.dress(ctx.author.id, canonical if artist else text_value(ranked[0].get("name")) if ranked else None, embed)
        await ctx.send(embed=embed)

    async def global_artist(self, ctx, artist):
        if not artist:
            artist, _ = await self.latest(ctx.author.id)
        result = await self.request("artist.getInfo", artist=artist, autocorrect=1)
        info = result.get("artist", {})
        stats = info.get("stats", {})
        if not info.get("name") or "playcount" not in stats:
            raise LastFmError(
                "Last.fm could not provide global totals for that artist."
            )
        plays, listeners = count(stats.get("playcount")), count(stats.get("listeners"))
        embed = discord.Embed(
            title=icons.prefix("lastfm_brand", str(info["name"]), limit=256),
            url=public_url(info.get("url")),
            description=f"## {plays:,}\n-# scrobbles from **{listeners:,}** listeners worldwide",
            color=self.embed_colour(self.settings(ctx.author.id)),
        )
        await self.dress(ctx.author.id, str(info["name"]), embed)
        await ctx.send(embed=embed)

    async def listing(self, ctx, kind, username=None, period="7day"):
        from lastfm.listening import name_key
        from lastfm.profile_cards import DetailPages, glyph

        crown, star = glyph("lastfm_top") or "👑 ", glyph("starboard_star") or "🌍 "
        generation = self.generation(ctx.author.id)
        username = self.account(ctx.author.id, username)
        if kind in {"topartists", "toptracks", "topalbums"}:
            from lastfm.profile_cards import chart_period

            period = chart_period(period)
            if period not in PERIODS:
                raise LastFmError(
                    "Choose a period: 7day, 1month, 3month, 6month, 12month or overall."
                )
            method = {
                "topartists": "user.getTopArtists",
                "toptracks": "user.getTopTracks",
                "topalbums": "user.getTopAlbums",
            }[kind]
            result = await self.request(method, user=username, period=period, limit=30)
            items = objects(
                result.get(kind, {}).get(
                    {
                        "topartists": "artist",
                        "toptracks": "track",
                        "topalbums": "album",
                    }[kind]
                )
            )
            title = icons.prefix("lastfm_top", f'{kind.replace("top", "Top ").title()} · {username}', limit=256)
        else:
            method = (
                "user.getRecentTracks" if kind == "recent" else "user.getLovedTracks"
            )
            result = await self.request(method, user=username, limit=10)
            items = objects(
                result.get(
                    "recenttracks" if kind == "recent" else "lovedtracks", {}
                ).get("track")
            )
            title = f"{kind.title()} tracks · {username}"
        first = {name_key(text_value(item.get("name"))) for item in items[:30]} if kind == "topartists" else ()
        here, everywhere, notes = set(), set(), []
        if first:
            target = next((uid for uid, record in self.users().items() if record.get("authenticated")
                           and name_key(record.get("lastfm_username", "")) == name_key(username)), None)
            if target is not None:
                here, everywhere, crowns = await self.index.top_spots(target, getattr(ctx, "guild", None), sorted(first))
                if crowns:
                    notes.append(f"{crown}**{crowns:,}** crown{'s' * (crowns != 1)} in this server")
        lines = []
        for index, item in enumerate(
            items[:30] if kind.startswith("top") else items[:10], 1
        ):
            key = name_key(text_value(item.get("name")))
            name = f'**{discord.utils.escape_markdown(text_value(item.get("name")))[:150]}**'
            if kind != "topartists":
                name += f' · {discord.utils.escape_markdown(text_value(item.get("artist")))[:120]}'
            extra = (
                f' · {count(item.get("playcount")):,} plays'
                if kind.startswith("top")
                else ""
            )
            if key in here:
                extra += f" {crown}".rstrip()
            if key in everywhere:
                extra += f" {star}".rstrip()
            if item.get("@attr", {}).get("nowplaying") == "true":
                extra = " · ▶ Now playing"
            lines.append(f"`{index:>2}` {name}{extra}")
        if here:
            notes.append(f"{crown}#1 in this server")
        if everywhere:
            notes.append(f"{star}#1 on Actualic")
        if kind.startswith("top"):
            notes.insert(0, PERIOD_LABELS[period])
        note = "-# " + " · ".join(notes) + "\n\n" if notes else ""
        colour = self.embed_colour(self.settings(ctx.author.id))
        pages = [
            discord.Embed(
                title=title[:256],
                description=note + "\n".join(lines[i : i + 10]),
                colour=colour,
            )
            for i in range(0, len(lines), 10)
        ] or [
            discord.Embed(
                title=title[:256],
                description=(
                    "No entries for this period."
                    if kind.startswith("top")
                    else "No tracks found."
                ),
                colour=colour,
            )
        ]
        if kind == "topartists" and items:
            await self.dress(ctx.author.id, text_value(items[0].get("name")), *pages)
        self.require_generation(ctx.author.id, generation)
        if len(pages) == 1:
            await ctx.send(embed=pages[0])
        else:
            view = DetailPages(ctx, pages, self, generation)
            view.message = await ctx.send(embed=view.embed(), view=view)

    async def track_info(self, ctx, query):
        generation = self.generation(ctx.author.id)
        artist, track = (
            track_query(query) if query else await self.latest(ctx.author.id)
        )
        params = {"artist": artist, "track": track, "autocorrect": 1}
        try:
            params["username"] = self.account(ctx.author.id)
        except LastFmError:
            pass
        result = await self.request("track.getInfo", **params)
        self.require_generation(ctx.author.id, generation)
        info = result.get("track", {})
        if not info.get("name"):
            raise LastFmError("Last.fm could not find that track.")
        from lastfm.profile_cards import choose_art, readable_count

        album = info.get("album") or {}
        cover, colour = await choose_art(self, album.get("image"), album.get("title"), text_value(info.get("artist"), artist))
        self.require_generation(ctx.author.id, generation)
        embed = discord.Embed(
            title=str(info["name"])[:256],
            url=public_url(info.get("url")),
            description=text_value(info.get("artist"))[:1500],
            color=self.embed_colour(self.settings(ctx.author.id), colour),
        )
        if cover:
            embed.set_thumbnail(url=cover)
        embed.add_field(
            name="Global scrobbles", value=readable_count(info.get("playcount"))
        )
        embed.add_field(name="Listeners", value=readable_count(info.get("listeners")))
        if "username" in params:
            embed.add_field(
                name="Your scrobbles",
                value=f'{count(info.get("userplaycount")):,}',
            )
            embed.add_field(
                name="Loved on Last.fm",
                value=(
                    icons.replace_leading("❤️ Yes")
                    if str(info.get("userloved")) == "1"
                    else "No"
                ),
            )
        await ctx.send(
            embed=embed,
            view=TrackView(self, ctx.author.id, params["artist"], str(info["name"])),
        )


async def defer_lastfm_interaction(ctx):
    interaction = ctx.interaction
    if interaction is not None and not interaction.response.is_done():
        await ctx.defer(ephemeral=getattr(getattr(ctx, "command", None), "name", "") == "fmlogin")


def index_card(mode, prefix, colour, *, state=None, retry=0, synced=0, partial=False, now=None):
    from lastfm.listening import lane_summary

    title = icons.prefix("lastfm_scrobble", "Listening index", limit=256)
    if mode == "on":
        return discord.Embed(description=icons.prefix(
            "reply_success", f"You've joined. Use `{prefix}fmindex sync` to add your scrobbles to Who Knows."),
            colour=colour)
    if mode == "off":
        return discord.Embed(description=icons.prefix(
            "reply_success", "You've left. Your synced scrobbles were deleted."), colour=theme.NEUTRAL)
    if mode == "sync":
        return discord.Embed(colour=colour, description=f"**{synced:,}** scrobbles synced."
                             + (" Still importing the rest." if partial else ""))
    if state is None:
        return discord.Embed(colour=theme.NEUTRAL, description=(
            f"You haven't joined yet. Use `{prefix}fmindex on` to appear in Who Knows and win crowns."))
    moment = int(time.time()) if now is None else now
    progress = state.get("progress", {})
    lines = [f"## {state['published_plays']:,}", "-# scrobbles synced"]
    if retry > moment:
        lines.append(f"-# Last.fm is busy · retrying <t:{int(retry)}:R>")
    embed = discord.Embed(title=title, colour=colour, description="\n".join(lines))
    embed.add_field(name="Older history", value=(
        lane_summary(progress["history"], moment) if "history" in progress
        else "Importing" if state["history_page"] else "Complete"))
    embed.add_field(name="New listens", value=(
        lane_summary(progress["recent"], moment) if "recent" in progress else "Up to date"))
    if "review" in progress:
        embed.add_field(name="Edits and deletions", value=lane_summary(progress["review"], moment), inline=False)
    if state["refreshed"]:
        embed.set_footer(text="Last sync")
        embed.timestamp = datetime.fromtimestamp(state["refreshed"], timezone.utc)
    else:
        embed.set_footer(text="Waiting for the first sync")
    return embed


def install_lastfm_commands(bot, service):
    installed = []

    def register(name, help_text, aliases=(), *, slash=False, user_install=False, slash_name=None):
        def decorate(callback):
            burst = (
                1 if name in {"fmlogin", "fmlogout", "love", "unlove", "fmindex"} else 3
            )
            callback = commands.cooldown(burst, 5, commands.BucketType.user)(callback)
            callback = commands.max_concurrency(
                4, per=commands.BucketType.default, wait=False
            )(callback)
            if user_install:
                from discord import app_commands
                callback = app_commands.allowed_installs(guilds=True, users=True)(callback)
                callback = app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)(callback)
            factory = commands.hybrid_command if slash else commands.command
            command = factory(
                name=slash_name or name,
                help=help_text,
                aliases=list(aliases),
                extras={"lastfm": True},
            )(callback)
            command.name = name
            bot.add_command(command)
            if slash:
                command.before_invoke(defer_lastfm_interaction)
            installed.append(command)
            return command

        return decorate

    from lastfm.music_profiles import register_profiles

    register_profiles(register, service)
    from lastfm.wrapped import register_wrapped

    register_wrapped(register, service)
    from lastfm.discovery import register_discovery

    register_discovery(register, service)
    from lastfm.music_games import register_music_games

    register_music_games(register, service)

    @register(
        "globalartist", "Worldwide all-time artist scrobbles: .globalartist [artist]"
    )
    async def gwk(ctx, *, artist: str = None):
        await service.global_artist(ctx, artist)

    @register(
        "weeklyartists",
        "Weekly artist chart: .weeklyartists [artist] [| Last.fm username]",
    )
    async def wk(ctx, *, query: str = None):
        await service.weekly(ctx, query)

    def register_board(name, kind, global_scope):
        scope = "Actualic-wide" if global_scope else "server"
        search = "artist" if kind == "artist" else "artist | title"

        @register(
            name,
            f"Rank opted-in {scope} listeners by {kind}. Example: ?{name} {search}",
        )
        async def board(ctx, *, query: str = None):
            await service.index.report(ctx, kind, global_scope, query)

    for suffix, kind in (("", "artist"), ("t", "track"), ("a", "album")):
        register_board("wk" + suffix, kind, False)
        register_board("gwk" + suffix, kind, True)

    @register(
        "fmindex",
        "Opt in, opt out, or sync your indexed listening history: .fmindex on|off|sync|status",
    )
    async def fmindex(ctx, mode: str = ""):
        mode = mode.casefold() or "status"
        colour = service.embed_colour(service.settings(ctx.author.id))
        if mode in ("on", "off"):
            await service.index.participation(
                ctx.author.id, mode == "on", prefix=ctx.clean_prefix
            )
            embed = index_card(mode, ctx.clean_prefix, colour)
        elif mode == "status":
            async with service.write_lock:
                state = await asyncio.to_thread(
                    service.index.checkpoints.status, ctx.author.id
                )
            embed = index_card(
                "status", ctx.clean_prefix, colour, state=state,
                retry=max(state["retry_at"], service.index.retry_until) if state else 0,
            )
        elif mode == "sync":
            count, partial = await service.index.sync(ctx.author.id)
            embed = index_card("sync", ctx.clean_prefix, colour, synced=count, partial=partial)
        else:
            raise LastFmError(f"Use `{ctx.clean_prefix}fmindex on|sync|status|off`.")
        await ctx.send(embed=embed)

    @register(
        "fmsettings",
        "Customise your Last.fm embeds: .fmsettings [option] [value]",
        ("fmmode",),
    )
    async def fmsettings(ctx, option: str = None, *, value: str = None):
        if option and option.lower() == "preview":
            await ctx.send(embed=service.preview(ctx.author.id))
            return
        if option:
            await service.update_from_view(
                service.generation(ctx.author.id), ctx.author.id, option, value
            )
        await ctx.send(
            embeds=service.settings_embeds(ctx.author.id),
            view=SettingsView(service, ctx.author.id),
        )

    @register("fmlogin", "Authorise Last.fm privately to love/unlove tracks.", slash=True, user_install=True)
    async def fmlogin(ctx):
        await service.login(ctx)

    @register(
        "fmlogout",
        "Forget your saved Last.fm authorisation; keep your username and settings.",
    )
    async def fmlogout(ctx):
        async with service.write_lock:
            service.pending.pop(ctx.author.id, None)
            service.invalidate_generation(ctx.author.id)
            user_id = str(ctx.author.id)
            record = dict(service.users().get(user_id, {}))
            if record:
                record.pop("authenticated", None)
            await asyncio.to_thread(service.revoke_session, ctx.author.id, record)
            if record:
                service.users()[user_id] = record
            service.client.invalidate()
        await ctx.send(
            "Saved Last.fm authorisation removed. To revoke the app at Last.fm too, visit https://www.last.fm/settings/applications"
        )

    @register("love", "Love a track on Last.fm: .love [artist | track]", ("heart",))
    async def love(ctx, *, query: str = None):
        epoch = service.generation(ctx.author.id)
        artist, track = (
            track_query(query) if query else await service.latest(ctx.author.id)
        )
        await service.love(ctx.author.id, artist, track, True, epoch=epoch)
        await ctx.send("❤️ Track loved on your Last.fm account.")

    @register("unlove", "Unlove a track on Last.fm: .unlove [artist | track]")
    async def unlove(ctx, *, query: str = None):
        epoch = service.generation(ctx.author.id)
        artist, track = (
            track_query(query) if query else await service.latest(ctx.author.id)
        )
        await service.love(ctx.author.id, artist, track, False, epoch=epoch)
        await ctx.send("✅ Track removed from your Last.fm loved tracks.")

    @register("recent", "Your 10 recent scrobbles: .recent [Last.fm username]")
    async def recent(ctx, username: str = None):
        await service.listing(ctx, "recent", username)

    @register("loved", "Your 10 latest loved tracks: .loved [Last.fm username]")
    async def loved(ctx, username: str = None):
        await service.listing(ctx, "loved", username)

    @register(
        "topartists",
        "Top artists: .topartists [7day/1month/3month/6month/12month/overall] [username]",
        ("ta",),
    )
    async def topartists(ctx, period: str = "7day", username: str = None):
        await service.listing(ctx, "topartists", username, period.lower())

    @register(
        "toptracks",
        "Top tracks: .toptracks [7day/1month/3month/6month/12month/overall] [username]",
        ("tt",),
    )
    async def toptracks(ctx, period: str = "7day", username: str = None):
        await service.listing(ctx, "toptracks", username, period.lower())

    @register("topalbums", "Top albums: .topalbums [period] [username]", ("talbums",))
    async def topalbums(ctx, period: str = "7day", username: str = None):
        await service.listing(ctx, "topalbums", username, period.lower())

    @register("fmcolour", "Show which colour setting your Last.fm cards currently use.")
    async def fmcolour(ctx):
        configured = service.settings(ctx.author.id)["color"]
        prefix = ctx.clean_prefix
        if configured != "auto":
            await ctx.send(
                f"Manual colour is set to `{configured}`. Run `{prefix}fmsettings color auto` to use artwork colours."
            )
        else:
            await ctx.send(
                "Automatic artwork colour is enabled. When Last.fm supplies no usable cover, the card uses Actualic’s accent colour."
            )

    @register("track", "Track details: .track [artist | track]")
    async def track(ctx, *, query: str = None):
        await service.track_info(ctx, query)

    async def error_handler(ctx, error):
        original = getattr(error, "original", error)
        if isinstance(original, LastFmError):
            message = str(original)
        elif isinstance(error, commands.CommandOnCooldown):
            message = f"Please wait {error.retry_after:.0f} seconds before trying this Last.fm command again."
        elif isinstance(error, commands.MaxConcurrencyReached):
            message = "Last.fm commands are busy. Please try again shortly."
        elif isinstance(error, commands.UserInputError):
            message = "Check the command arguments with .help."
        else:
            message = "This Last.fm command could not complete. Please try again later."
        await ctx.send(
            usage_text(ctx, message), allowed_mentions=discord.AllowedMentions.none()
        )

    for command in installed:
        command.error(error_handler)
