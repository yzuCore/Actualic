import asyncio
import os
import re
import time
from weakref import WeakValueDictionary

import aiohttp

import discord
from discord.ext import commands, tasks
from core.command_input import RoleReference, ServiceError, send_command_error
from core.paths import RUNTIME
from core import theme
from database.storage import get_record, update_record
from community.music_library import (
    LIBRARY,
    MAX_TRACKS,
    add_favourite,
    install_library,
    packed,
    record_play,
    save_queue,
    soundcloud_track,
)
from core.command_ui import PagesView, UsageError, card, safe
from community.music_ui import PlaybackControls, music_card, refresh_playback_card


def move_queued_track(queue, query):
    parts = query.split()
    if len(parts) != 2 or any(
        not token.isascii() or not token.isdecimal() or len(token) > 3
        for token in parts
    ):
        raise UsageError("Enter two queue positions, such as 3 1.")
    start, end = map(int, parts)
    if not 1 <= start <= len(queue) or not 1 <= end <= len(queue):
        raise UsageError("Both positions must refer to tracks in the queue.")
    track = queue.pop(start - 1)
    queue.insert(end - 1, track)
    return track, end


def identifier(query):
    query = query.strip()
    if not query or len(query) > 500:
        raise UsageError(
            "Enter a song title and optionally its artist (up to 500 characters)."
        )
    if any(ord(ch) < 32 for ch in query) or "\\" in query:
        raise UsageError("Invalid song search.")
    if re.search(
        r"(?:[a-z][a-z0-9+.-]*://|www\.|(?:youtu\.be|youtube\.com|soundcloud\.com)/)",
        query,
        re.I,
    ) or query.startswith("//"):
        raise UsageError(
            "Experimental music accepts song searches only. Enter the title and artist."
        )
    return "scsearch:" + query


def source_problem(error):
    detail = " ".join(
        str(getattr(error, k, "") or "")
        for k in ("message", "cause", "cause_stacktrace")
    ).lower()
    if any(
        x in detail
        for x in ("supported formats", "unsupported format", "unsupported codec")
    ):
        return "The source offered no audio format this player supports."
    if any(
        x in detail
        for x in (
            "private track",
            "geo-block",
            "country",
            "age-restricted",
            "login required",
            "not available in your region",
        )
    ):
        return "The source restricts access to this track."
    if "429" in detail or "too many requests" in detail:
        return "The audio provider is temporarily rate-limiting playback."
    if "403" in detail:
        return "The source denied the audio server access to this track."
    if "404" in detail or "track not found" in detail:
        return "The source could not find that track."
    return "The audio backend reported an error while loading this track."


async def select_track(client, query):
    from lavalink.errors import LavalinkError

    search = identifier(query)
    tracks = []
    problem = None
    try:
        result = await client.get_tracks(search)
    except (LavalinkError, aiohttp.ClientError, TimeoutError):
        problem = "SoundCloud search is unavailable. Try again shortly."
    else:
        if getattr(result, "error", None):
            problem = source_problem(result.error)
        tracks = result.tracks[:25]
    try:
        if tracks:
            return rank_tracks(query, tracks)
    except UsageError:
        pass
    segments = re.split(r"\s+by\s+", query.strip(), flags=re.I)
    title, artist = (
        (" by ".join(segments[:-1]), segments[-1:])
        if len(segments) > 1
        else (query, [])
    )
    if artist and title and artist[0]:
        try:
            result = await client.get_tracks("scsearch:" + title)
            if result.tracks:
                # Keep the original artist constraint when ranking the broader search.
                return rank_tracks(query, [*tracks, *result.tracks[:25]])
            if result.error:
                problem = source_problem(result.error)
        except (LavalinkError, aiohttp.ClientError, TimeoutError):
            pass
    if problem:
        raise ServiceError(problem)
    raise UsageError("No close match. Check the title and artist or try the exact upload name.")


def words(text):
    return set(re.findall(r"\w+", text.casefold()))


def rank_tracks(query, tracks):
    tracks = [track for track in tracks if soundcloud_track(track)]
    query = query.strip()
    literal = [track for track in tracks if words(track.title) == words(query)]
    parts = re.split(r"\s+by\s+", query, flags=re.I)
    if len(parts) > 2:
        parts = [" by ".join(parts[:-1]), parts[-1]]
    if literal and len(parts) == 2 and not any(
        words(parts[1]) <= words(track.author) and words(parts[0]) <= words(track.title)
        for track in tracks if track not in literal
    ):
        parts = [query]
    if len(parts) == 1 and not re.search(r"\s+by\s+", query, flags=re.I):
        tokens = query.split()
        for index in range(len(tokens) - 1, max(0, len(tokens) - 5), -1):
            title, uploader = " ".join(tokens[:index]), " ".join(tokens[index:])
            if words(uploader) and any(
                words(track.title) == words(title) and words(uploader) <= words(track.author)
                for track in tracks
            ):
                parts = [title, uploader]
                break
    wanted = words(parts[0])
    artist = words(parts[1]) if len(parts) == 2 else set()
    ranked = []
    seen = set()
    for track in tracks:
        title = words(track.title)
        author = words(getattr(track, "author", ""))
        overlap = wanted & title
        covered = wanted & (title | author)
        if not overlap or len(covered) < 0.75 * len(wanted):
            continue
        credited_match = bool(artist and artist <= (author | title) and wanted <= title)
        if not credited_match and len(overlap) < 0.5 * len(title) and title - wanted - {
            "official",
            "audio",
            "video",
            "lyrics",
        }:
            continue
        if artist and not artist <= (author | title):
            continue
        # Ignore presentation labels when grouping alternate uploads of a recording.
        artist_words = author - {"vevo", "topic"}
        artist_words = {word.removesuffix("vevo") for word in artist_words}
        recording = re.sub(
            r"\s*[\[(](?:official (?:music )?(?:video|audio)|lyrics? video)[\])]",
            "",
            track.title,
            flags=re.I,
        )
        key = (
            frozenset(words(recording) - artist_words) or frozenset(title),
            frozenset(artist_words),
        )
        identity = getattr(track, "uri", None) or key
        if identity in seen:
            continue
        seen.add(identity)
        score = (
            artist <= author,
            covered == wanted,
            len(covered),
            not bool((title - wanted) & {"cover", "remix", "flip", "slowed", "sped", "nightcore", "karaoke"}),
            -len(title - wanted),
        )
        ranked.append((score, key, track))
    if not ranked:
        raise UsageError(
            "No close match. Try the song title followed by ‘by’ and the artist."
        )
    ranked.sort(key=lambda row: row[0], reverse=True)
    choices = {}
    for _, key, track in ranked:
        if key in choices:
            first = choices[key]
            if hasattr(first, "extra"):
                alternatives = first.extra.setdefault("alternatives", [])
                if len(alternatives) < 3:
                    alternatives.append(track)
        else:
            choices[key] = track
    best_score, best_key, best = ranked[0]
    tied = any(score == best_score and key != best_key for score, key, _ in ranked)
    extra_title = (
        words(best.title) - wanted - artist - {"official", "audio", "video", "lyrics"}
    )
    if len(choices) == 1 and best_score[0] and best_score[1] and not extra_title and not tied:
        return choices[best_key]
    return list(choices.values())[:5]


class TrackPicker(discord.ui.View):
    def __init__(self, requester, tracks):
        super().__init__(timeout=45)
        self.requester = requester
        self.track = None
        menu = discord.ui.Select(
            placeholder="Choose a recording",
            options=[
                discord.SelectOption(
                    label=t.title[:100],
                    description=(t.author or "Unknown artist")[:100],
                    value=str(i),
                )
                for i, t in enumerate(tracks)
            ],
        )

        async def choose(interaction):
            if interaction.user.id != requester:
                await interaction.response.send_message(
                    "Only the requester can choose.", ephemeral=True
                )
                return
            choice = tracks[int(interaction.data["values"][0])]
            await interaction.response.defer()
            if self.track is None and not self.is_finished():
                self.track = choice
                self.stop()

        menu.callback = choose
        self.add_item(menu)


class Voice(discord.VoiceProtocol):
    def __init__(self, client, channel):
        super().__init__(client, channel)
        self.connected = asyncio.Event()
        self.server = False
        self.state = False
        self.inactive = None

    async def connect(self, *, timeout, reconnect, self_deaf=False, self_mute=False):
        try:
            await self.channel.guild.change_voice_state(
                channel=self.channel, self_deaf=True, self_mute=False
            )
            await asyncio.wait_for(self.connected.wait(), timeout)
        except (Exception, asyncio.CancelledError):
            # discord.py only automatically cleans up timeouts. Other failures
            # must release the protocol too or every future join looks connected.
            await self.disconnect(force=True)
            raise

    async def on_voice_server_update(self, data):
        await self.client.audio.voice_update_handler(
            {"t": "VOICE_SERVER_UPDATE", "d": data}
        )
        self.server = bool(data.get("endpoint"))
        if not self.server:
            self.connected.clear()
        if self.server and self.state:
            self.connected.set()

    async def on_voice_state_update(self, data):
        await self.client.audio.voice_update_handler(
            {"t": "VOICE_STATE_UPDATE", "d": data}
        )
        if data.get("channel_id"):
            channel = self.channel.guild.get_channel(int(data["channel_id"]))
            if channel:
                self.channel = channel
            self.state = True
            if self.server:
                self.connected.set()
        else:
            await self.release()

    async def release(self):
        if self.channel.guild.voice_client is not self:
            return
        from lavalink.errors import ClientError, RequestError

        self.cleanup()
        try:
            await self.client.audio.player_manager.destroy(self.channel.guild.id)
        except (ClientError, RequestError, aiohttp.ClientError, TimeoutError):
            # The local player is already gone. A stale node must not undo Discord disconnect.
            from logging import getLogger

            getLogger(__name__).warning("Disconnected from Discord; Lavalink cleanup unavailable")

    async def disconnect(self, *, force=False):
        if self.channel.guild.voice_client is not self:
            return
        try:
            await self.channel.guild.change_voice_state(channel=None)
        finally:
            await self.release()


def search_player_type(lavalink):
    from lavalink.errors import RequestError

    class SearchPlayer(lavalink.DefaultPlayer):
        async def _voice_state_update(self, data):
            channel = data["channel_id"]
            moved = (
                channel
                and data["session_id"] == self._voice_state.get("sessionId")
                and str(channel) != self._voice_state.get("channelId")
            )
            await super()._voice_state_update(data)
            if moved:
                # Lavalink.py 5.11.1 only forwards this event when the session ID changes.
                self._voice_state["channelId"] = str(channel)
                await self._dispatch_voice_update()

        async def play(self, track=None, *args, **kwargs):
            if track is not None and not soundcloud_track(track):
                raise UsageError("Playback supports SoundCloud recordings only.")
            self.queue[:] = [entry for entry in self.queue if soundcloud_track(entry)]
            if self.current is not None and not soundcloud_track(self.current):
                self.current = None
            return await super().play(track, *args, **kwargs)

        async def play_track(self, track, *args, **kwargs):
            if not soundcloud_track(track):
                raise UsageError("Playback supports SoundCloud recordings only.")
            return await super().play_track(track, *args, **kwargs)

        async def set_pause(self, pause):
            track = self.current
            response = await self.node.update_player(
                guild_id=self._internal_id, paused=pause
            )
            self.paused = response["paused"]
            if track is self.current and self._next is None:
                await self.update_state(response["state"])

        async def handle_event(self, event):
            if isinstance(event, lavalink.events.TrackExceptionEvent) and event.track:
                event.track.extra["playback_exception"] = True
            if isinstance(event, lavalink.events.TrackStartEvent):
                # play() resets the position but Lavalink.py retains the previous
                # track's clock until the next periodic player update.
                self._last_update = int(time.monotonic() * 1000)
            failed_load = (
                isinstance(event, lavalink.events.TrackEndEvent)
                and (
                    event.reason.value == "loadFailed"
                    or (event.reason.value == "finished" and event.track is not None
                        and event.track.extra.pop("playback_exception", False))
                )
            )
            if (
                failed_load or isinstance(event, lavalink.events.TrackStuckEvent)
            ) and event.track:
                # A failed recording must not re-enter the queue through loop mode.
                self.current = None
                alternatives = [
                    track
                    for track in event.track.extra.pop("alternatives", [])
                    if soundcloud_track(track)
                ]
                if alternatives:
                    next_track = alternatives.pop(0)
                    next_track.requester = event.track.requester
                    next_track.extra["alternatives"] = alternatives
                    next_track.extra["recording_retry"] = event.track.extra.pop("recording_retry", None)
                    try:
                        await self.play(next_track)
                    except RequestError:
                        self.store(
                            "last_problem", "Could not start the alternate upload."
                        )
                        event.track.extra["recording_retry"] = next_track.extra.pop("recording_retry", None)
                    else:
                        return
                retry = self.fetch("offer_recording_retry")
                if retry:
                    retry(self, event.track)
            await super().handle_event(event)

    return SearchPlayer


VOTE_QUORUM = 50  # percent of listeners a vote skip needs unless the server sets another


def skip_listeners(channel):
    """Members whose vote counts: people, not bots, who can hear the music."""
    return {
        member.id for member in channel.members
        if not member.bot and not (member.voice and (member.voice.self_deaf or member.voice.deaf))
    }


def votes_needed(listeners, quorum):
    return max(1, -(-len(listeners) * quorum // 100))


def vote_bar(votes, needed):
    return "▰" * min(votes, needed) + "▱" * max(0, needed - votes)


def queue_matches(queue, search):
    """(position, track) for queued tracks whose title or uploader contains the search."""
    words = search.casefold().split()
    matches = []
    for position, track in enumerate(queue, 1):
        label = f"{track.title} {track.author}".casefold()
        if all(word in label for word in words):
            matches.append((position, track))
    return matches


def player_revision(player, tracks):
    from hashlib import sha256

    identity = [id(player), id(player.current), id(getattr(player, "_next", None)), player.paused]
    identity.extend(id(track) for track in tracks)
    return sha256(repr(identity).encode()).hexdigest()[:24]


def install(bot):
    locks = WeakValueDictionary()
    refreshes = {}
    retry_pickers = {}
    bot.music_card_refreshes = refreshes
    bot.music_retry_pickers = retry_pickers
    library_path = RUNTIME / LIBRARY
    mixtapes = RUNTIME / "guild_mixtape.json"

    def signal_player(player):
        wake = player.fetch("card_wake")
        if wake is not None:
            wake.set()

    async def track_changed(event):
        signal_player(event.player)

    def offer_recording_retry(player, track):
        if player.guild_id in retry_pickers:
            return
        retry = track.extra.pop("recording_retry", None)
        if not retry:
            return
        ctx, voice, choices = retry
        task = asyncio.create_task(retry_recording(ctx, voice, choices))
        retry_pickers[player.guild_id] = task

        def finished(done):
            if retry_pickers.get(player.guild_id) is done:
                retry_pickers.pop(player.guild_id, None)
            if not done.cancelled() and done.exception():
                from logging import getLogger

                getLogger(__name__).warning("Could not show the SoundCloud retry picker.")

        task.add_done_callback(finished)

    async def retry_recording(ctx, voice, choices):
        try:
            track = await choose_recording(ctx, choices, "That recording failed. Choose another within 45 seconds.")
            if track is None:
                return
            retry_pickers.pop(ctx.guild.id, None)
            remaining = [choice for choice in choices if choice is not track]
            if remaining:
                track.extra["recording_retry"] = (ctx, voice, remaining)
            await run_music(ctx, "play", "", ctx.guild, voice, track)
        except (UsageError, ServiceError) as error:
            await send_command_error(ctx, error)

    def start_card_refresh(message, player, shown, guild, voice, view):
        if not message.embeds or shown is None:
            return
        previous = refreshes.pop(guild.id, None)
        if previous:
            previous.cancel()

        def active():
            vc = guild.voice_client
            return (
                isinstance(vc, Voice)
                and vc.channel == voice
                and bot.community.enabled(guild.id, "music")
            )

        wake = asyncio.Event()
        player.store("card_wake", wake)

        async def run():
            try:
                await refresh_playback_card(
                    message, player, shown, active, follow_queue=True, displayed=view,
                    wake=wake,
                )
            finally:
                if player.fetch("card_wake") is wake:
                    player.store("card_wake", None)
                view.stop()
                try:
                    await message.edit(view=None)
                except discord.HTTPException:
                    pass

        task = asyncio.create_task(run())
        refreshes[guild.id] = task

        def finished(done):
            if refreshes.get(guild.id) is done:
                refreshes.pop(guild.id, None)

        task.add_done_callback(finished)

    async def backend():
        if not hasattr(bot, "audio"):
            try:
                import lavalink
            except ImportError:
                raise UsageError(
                    "Music requires the optional Lavalink client."
                ) from None
            password = os.getenv("LAVALINK_PASSWORD")
            if not password:
                raise UsageError("Configure the local Lavalink server first.")

            bot.audio = lavalink.Client(
                bot.user.id, player=search_player_type(lavalink)
            )

            async def failed(event):
                player = event.player
                if isinstance(event, lavalink.events.WebSocketClosedEvent):
                    problem = f"Voice connection closed (code {event.code})."
                elif isinstance(event, lavalink.events.TrackStuckEvent):
                    problem = "The audio stream stalled."
                else:
                    problem = source_problem(event)
                player.store("last_problem", problem)

            async def playback_history(event):
                user = event.track.requester
                if type(user) is not int or user <= 0:
                    return
                try:
                    await asyncio.to_thread(
                        record_play, library_path, user, event.track.title
                    )
                except OSError:
                    import logging

                    logging.getLogger(__name__).warning(
                        "Music history could not be recorded."
                    )

            bot.audio.add_event_hook(
                playback_history, event=lavalink.events.TrackStartEvent
            )
            for event_type in (lavalink.events.TrackStartEvent, lavalink.events.TrackEndEvent):
                bot.audio.add_event_hook(track_changed, event=event_type)
            for event_type in (
                lavalink.events.TrackExceptionEvent,
                lavalink.events.TrackStuckEvent,
                lavalink.events.WebSocketClosedEvent,
            ):
                bot.audio.add_event_hook(failed, event=event_type)
            from management.audio_node import HOME, PORT

            bot.audio.add_node(
                "127.0.0.1",
                int(os.getenv("ACTUALIC_LAVALINK_PORT") or (PORT if (HOME / "Lavalink.jar").is_file() else 2333)),
                password,
                "local",
                "Actualic",
            )
        for _ in range(20):
            if bot.audio.node_manager.available_nodes:
                return bot.audio
            await asyncio.sleep(0.1)
        raise ServiceError("The audio server is unavailable. Try again shortly.")

    @tasks.loop(seconds=30)
    async def sweep():
        for vc in list(bot.voice_clients):
            if not isinstance(vc, Voice):
                continue
            # One failing voice session must not stop the sweep for every server.
            try:
                g = vc.channel.guild
                player = bot.audio.player_manager.get(g.id)
                empty = not any(not m.bot for m in vc.channel.members)
                idle = empty or not player or not (player.current or player._next)
                vc.inactive = (vc.inactive or time.monotonic()) if idle else None
                if not bot.community.enabled(g.id, "music") or (
                    vc.inactive and time.monotonic() - vc.inactive >= 180
                ):
                    try:
                        await vc.disconnect(force=True)
                    except discord.HTTPException:
                        pass
            except Exception:
                import logging

                logging.getLogger(__name__).exception(
                    "Music idle sweep failed for one voice session."
                )

    bot.music_sweep = sweep

    def validate_voice(guild, member, voice):
        if (
            not bot.community.enabled(guild.id, "music")
            or not member.voice
            or member.voice.channel != voice
        ):
            raise UsageError(
                "Music must be enabled and you must still be in the same voice channel."
            )
        vc = guild.voice_client
        if vc and (not isinstance(vc, Voice) or vc.channel != voice):
            raise UsageError("Join Actualic’s current voice channel.")
        return vc

    def require_dj(guild, member):
        roles = bot.community.config(guild.id).get("music_dj_roles", [])
        if (
            roles
            and member.id != guild.owner_id
            and not (
                member.guild_permissions.manage_guild
                or any(role.id in roles for role in member.roles)
            )
        ):
            raise UsageError(
                "Playback changes require a configured DJ role or Manage Server."
            )

    async def library_voice(ctx, action, name, *, shared=None):
        guild = ctx.guild
        voice = ctx.author.voice.channel if ctx.author.voice else None
        if not isinstance(voice, discord.VoiceChannel):
            raise UsageError("Join Actualic’s voice channel first.")
        if not validate_voice(guild, ctx.author, voice):
            raise UsageError("Join Actualic’s active voice session first.")
        client = await backend()
        user = ctx.author.id
        # Resolve all recordings before acquiring the voice lock.
        tracks = None
        skipped = 0
        if action == "play":
            saved = await asyncio.to_thread(get_record, library_path, user) or {} if shared is None else {}
            rows = shared if shared is not None else (
                saved.get("favourites", []) if name == "favourites"
                else saved.get("queues", {}).get(name, [])
            )
            if not rows:
                raise UsageError("That playlist is empty or unavailable.")
            from lavalink.errors import LavalinkError

            try:
                tracks = await asyncio.wait_for(
                    client.decode_tracks([row[0] for row in rows[:MAX_TRACKS]]), 10
                )
            except (LavalinkError, aiohttp.ClientError, TimeoutError):
                raise UsageError(
                    "These recordings could not be loaded. Search for the songs again to update the playlist."
                ) from None
            tracks = [track for track in tracks if soundcloud_track(track)]
            skipped = len(rows) - len(tracks)
            if not tracks:
                raise UsageError(
                    "This library entry has no playable SoundCloud tracks. Your saved recordings were kept."
                )
        async with locks.setdefault(guild.id, asyncio.Lock()):
            member = guild.get_member(user)
            if member is None or not validate_voice(guild, member, voice):
                raise UsageError("Join Actualic’s active voice session first.")
            player = client.player_manager.get(guild.id)
            if not player:
                raise UsageError("The player is unavailable.")
            if action == "play":
                require_dj(guild, member)
                if len(player.queue) + len(tracks) > 100:
                    raise UsageError(
                        "There’s not enough room in the queue for that playlist."
                    )
                for track in tracks:
                    player.add(track, requester=user)
                if not player.is_playing and player._next is None:
                    await player.play()
                reply = f"Added {len(tracks)} saved SoundCloud tracks to the queue."
                if skipped:
                    reply += f" Skipped {skipped} unsupported or unavailable tracks. Your library was kept."
            elif action == "favourite":
                item = packed(player.current)
                if not item:
                    raise UsageError("No recordable track is playing.")
                await asyncio.to_thread(add_favourite, library_path, user, item)
                reply = "Track saved to your favourites."
            else:
                entries = ([player.current] if player.current else []) + list(
                    player.queue
                )
                if len(entries) > MAX_TRACKS:
                    raise UsageError(
                        f"Playlists hold up to {MAX_TRACKS} tracks. Shorten the queue before saving."
                    )
                items = [item for track in entries if (item := packed(track))]
                if not items or len(items) != len(entries):
                    raise UsageError(
                        "The current queue contains unavailable or unsaveable tracks."
                    )
                await asyncio.to_thread(save_queue, library_path, user, name, items)
                reply = f"Saved {len(items)} tracks to your private library."
        await ctx.send(reply)

    install_library(bot, library_path, library_voice)

    @bot.command(
        help="Server owner: set the music DJ role, or omit the role to clear the restriction."
    )
    @commands.guild_only()
    async def musicdj(ctx, role: RoleReference = None):
        if ctx.author.id != ctx.guild.owner_id:
            raise commands.CheckFailure()
        if role is not None:
            config = bot.community.config(ctx.guild.id)
            offered = set(config.get("rewards", {}).values())
            for panel in config.get("panels", {}).values():
                offered.update(panel.get("roles", []))
            if role.is_default() or role.id in offered:
                raise UsageError(
                    "Choose a dedicated DJ role outside self-service panels and level rewards."
                )
        await asyncio.to_thread(
            bot.community.change, ctx.guild.id, music_dj_roles=[role.id] if role else []
        )
        await ctx.send(
            "DJ role saved."
            if role
            else "Playback is available to members in the same voice channel."
        )

    async def skip_track(player):
        if player._next is not None:
            raise UsageError("The track is starting. Try skipping again in a moment.")
        previous = player.loop
        if previous == 1:
            player.set_loop(0)
        try:
            await player.skip()
        finally:
            player.set_loop(previous)

    def dashboard_controls(guild, actor):
        voice = actor.voice.channel if actor.voice else None
        try:
            if voice is not None and validate_voice(guild, actor, voice):
                require_dj(guild, actor)
                return True
        except UsageError:
            pass
        return False

    async def dashboard_playback(guild, actor, action, expected, index=None):
        async with locks.setdefault(guild.id, asyncio.Lock()):
            if bot.get_guild(guild.id) is not guild or guild.unavailable or guild.owner_id != actor.id:
                raise UsageError("Server access changed.")
            if bot.feature_state.data.get("maintenance") or not dashboard_controls(guild, actor):
                raise UsageError("Join Actualic’s active voice channel to use playback controls.")
            audio = vars(bot).get("audio")
            player = audio.player_manager.get(guild.id) if audio else None
            if not player or not player.is_connected:
                raise UsageError("The player is unavailable.")
            tracks = [track for track in player.queue if soundcloud_track(track)]
            if player_revision(player, tracks) != expected:
                raise UsageError("Playback changed. Refresh and try again.")
            if action == "toggle":
                await player.set_pause(not player.paused)
            elif action == "skip":
                await skip_track(player)
            elif action in {"remove", "up"} and type(index) is int and 0 <= index < len(tracks):
                track = tracks[index]
                raw_index = next(i for i, item in enumerate(player.queue) if item is track)
                if action == "up":
                    if index == 0:
                        raise UsageError("This track is already first.")
                    previous = next(i for i, item in enumerate(player.queue) if item is tracks[index - 1])
                    player.queue.insert(previous, player.queue.pop(raw_index))
                else:
                    player.queue.pop(raw_index)
            else:
                raise UsageError("Choose a valid playback action.")
            signal_player(player)

    bot.dashboard_playback = dashboard_playback
    bot.dashboard_music_controls = dashboard_controls

    async def set_audio_filter(player, preset):
        from lavalink import Equalizer

        if preset == "flat":
            await player.remove_filter(Equalizer)
        elif preset == "bass":
            await player.set_filter(Equalizer([0.15, 0.12, 0.08] + [0.0] * 12))
        else:
            raise UsageError("Choose flat or bass.")
        return f"SoundCloud audio preset set to {preset}."

    control_limits = commands.CooldownMapping.from_cooldown(
        5, 10, lambda i: (i.guild_id, i.user.id)
    )

    def controls(ctx, voice, player):
        guild = ctx.guild
        shown = player._next or player.current
        busy = False

        async def apply(interaction, action):
            nonlocal busy
            if busy:
                await interaction.followup.send(
                    "A playback change is already in progress.", ephemeral=True
                )
                return
            bucket = control_limits.get_bucket(interaction)
            retry = bucket.update_rate_limit() if bucket else None
            if retry:
                await interaction.followup.send(
                    f"Try again in {max(1,round(retry))} seconds.", ephemeral=True
                )
                return
            busy = True
            guard = getattr(bot, "feature_state", None)
            try:
                async with locks.setdefault(guild.id, asyncio.Lock()):
                    if interaction.guild_id != guild.id or (
                        guard and guard.data.get("maintenance")
                    ):
                        raise UsageError("Playback controls are unavailable here.")
                    member = guild.get_member(interaction.user.id)
                    if member is None or not validate_voice(guild, member, voice):
                        raise UsageError(
                            "Join Actualic’s voice channel to control playback."
                        )
                    require_dj(guild, member)
                    if (
                        player._next or player.current
                    ) is not view.displayed_track or view.displayed_track is None:
                        raise UsageError(
                            f"Playback changed. Open `{ctx.clean_prefix}nowplaying` for fresh controls."
                        )
                    if action == "toggle":
                        await player.set_pause(not player.paused)
                        reply = "Paused." if player.paused else "Resumed."
                    elif action == "skip":
                        await skip_track(player)
                        reply = "Skipped."
                    elif action.startswith("filter:"):
                        reply = await set_audio_filter(
                            player, action.removeprefix("filter:")
                        )
                    else:
                        raise UsageError("Choose a playback control.")
                    signal_player(player)
            except UsageError as error:
                reply = str(error)
            finally:
                busy = False
            await interaction.followup.send(reply, ephemeral=True)

        if shown is None:
            return None
        view = PlaybackControls(ctx, apply)
        view.displayed_track = shown
        return view

    @bot.command(help="View the shared SoundCloud mixtape. Use open, add, play, close, remove or reset.")
    @commands.guild_only()
    @commands.cooldown(3, 10, commands.BucketType.user)
    async def mixtape(ctx, action: str = "show", position: int = 0):
        action = action.casefold()
        guild = ctx.guild
        if not bot.community.enabled(guild.id, "music"):
            raise UsageError("Enable Music to use mixtapes.")
        saved = await asyncio.to_thread(get_record, mixtapes, guild.id) or {}
        if action == "suggest":
            voice = ctx.author.voice.channel if ctx.author.voice else None
            if voice is None or not validate_voice(guild, ctx.author, voice):
                raise UsageError("Join Actualic’s active voice channel first.")
            participants = [member.id for member in voice.members if not member.bot][:30]
            results = await asyncio.gather(*(asyncio.to_thread(
                get_record, RUNTIME / "passport.json", user) for user in participants))
            from collections import Counter
            names = {}
            for record in results:
                if record and not record.get("private") and record.get("artist"):
                    names.setdefault(record["artist"].casefold(), record["artist"])
            counts = Counter(record["artist"].casefold() for record in results if record and not record.get("private") and record.get("artist"))
            artists = [safe(names[key], 100) for key, count in counts.most_common(5) if count >= 2]
            await ctx.send(embed=card("Mixtape suggestions", ", ".join(artists)
                if artists else "Nobody shares a favourite artist on this voice channel’s Passports yet.", colour=theme.MUSIC))
            return
        if action in {"show", "recap"}:
            tracks = saved.get("tracks", ())
            text = "\n".join(f"{i}. {safe(title, 72)}" for i, (_, title) in enumerate(tracks, 1))
            heading = "Open for additions" if saved.get("open") else "Closed for additions"
            if action == "recap":
                heading = f"{len(tracks)} saved tracks · community listening recap"
            embed = card("Community mixtape", f"**{heading}**\n{text or 'No tracks yet.'}", colour=theme.MUSIC)
            embed.remove_footer()
            await ctx.send(embed=embed)
            return
        if action == "play":
            await library_voice(ctx, "play", "mixtape", shared=saved.get("tracks", []))
            return
        if action not in {"open", "add", "close", "reset", "remove"}:
            raise UsageError(f"Use {ctx.clean_prefix}mixtape show, open, add, play, close, suggest or recap.")
        if action != "add" and not ctx.author.guild_permissions.manage_guild:
            raise commands.MissingPermissions(["manage_guild"])
        track = None
        if action == "add":
            voice = ctx.author.voice.channel if ctx.author.voice else None
            if voice is None or not validate_voice(guild, ctx.author, voice):
                raise UsageError("Join Actualic’s active voice channel to add its current song.")
            client = vars(bot).get("audio")
            player = client.player_manager.get(guild.id) if client else None
            track = packed(player.current) if player else None
            if track is None:
                raise UsageError("There’s no recordable SoundCloud track playing.")
        def change(record):
            record = record or {"tracks": []}
            if action == "reset":
                return None
            if action == "open":
                record["open"] = True
            elif action == "close":
                record["open"] = False
            elif action == "remove":
                tracks = record["tracks"]
                if not 1 <= position <= len(tracks):
                    raise UsageError("Choose a track number from the mixtape.")
                tracks.pop(position - 1)
            else:
                if not record.get("open"):
                    raise UsageError("A server manager needs to open the mixtape first.")
                if any(row[0] == track[0] for row in record["tracks"]):
                    raise UsageError("That recording is already on the mixtape.")
                if len(record["tracks"]) >= MAX_TRACKS:
                    raise UsageError(f"The mixtape holds up to {MAX_TRACKS} tracks.")
                record["tracks"].append(track)
            return record
        if action == "reset":
            raise UsageError(f"Use {ctx.clean_prefix}mixtapeclear CLEAR to confirm clearing the shared list.")
        await asyncio.to_thread(update_record, mixtapes, guild.id, change)
        await ctx.send({"open": "Mixtape open. Members in Actualic’s voice channel can add tracks.",
                        "close": "Mixtape closed for additions. Saved tracks can still play.",
                        "remove": "Track removed from the server mixtape.",
                        "add": "Added the current track to the server mixtape."}[action])

    @bot.command(hidden=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def mixtapeclear(ctx, confirmation: str = ""):
        if confirmation != "CLEAR":
            raise UsageError(f"Type {ctx.clean_prefix}mixtapeclear CLEAR to confirm.")
        await asyncio.to_thread(update_record, mixtapes, ctx.guild.id, lambda _: None)
        await ctx.send("Server mixtape cleared.")

    @bot.command(
        help="Experimental music: ?music join, play SONG TITLE AND ARTIST, queue, pause, resume, skip, loop off|track|queue, disconnect."
    )
    @commands.guild_only()
    @commands.cooldown(12, 10, commands.BucketType.member)
    async def music(ctx, action: str = "queue", *, query: str = ""):
        action = action.casefold()
        if action == "musicfilter":
            action = "filter"
        if action == "play" and not query.strip():
            raise UsageError("Enter a song title. Add the artist if you know it.")
        guild = ctx.guild
        if not bot.community.enabled(guild.id, "music"):
            raise UsageError("The music module is disabled.")
        voice = ctx.author.voice.channel if ctx.author.voice else None
        if not isinstance(voice, discord.VoiceChannel):
            raise UsageError("Join a voice channel first.")
        if action == "play":
            matches = await select_track(await backend(), query)
            choices = list(matches) if isinstance(matches, list) else [matches]
            track = None if isinstance(matches, list) else matches
            while choices:
                if track is None:
                    track = await choose_recording(ctx, choices)
                    if track is None:
                        return
                choices.remove(track)
                if choices and hasattr(track, "extra"):
                    track.extra["recording_retry"] = (ctx, voice, choices.copy())
                try:
                    await run_music(ctx, action, query, guild, voice, track)
                except PlaybackStartError:
                    if not choices:
                        raise
                    await ctx.send("Couldn’t start that recording. Choose another below.")
                    track = None
                else:
                    return
        else:
            await run_music(ctx, action, query, guild, voice)

    async def choose_recording(ctx, tracks, description="Choose an upload within 45 seconds. Check the uploader and version before playing."):
        picker = TrackPicker(ctx.author.id, tracks)
        prompt = await ctx.send(
            embed=card(
                "Choose a track",
                description,
                ctx=ctx,
                colour=theme.MUSIC,
            ),
            view=picker,
        )
        try:
            return None if await picker.wait() else picker.track
        finally:
            picker.stop()
            try:
                await prompt.edit(view=None)
            except discord.HTTPException:
                pass

    class PlaybackStartError(ServiceError):
        pass

    async def run_music(ctx, action, query, guild, voice, track=None):
        live_track = None
        async with locks.setdefault(guild.id, asyncio.Lock()):
            if action == "play":
                member = guild.get_member(ctx.author.id)
                guard = getattr(bot, "feature_state", None)
                if member is None or (guard and guard.data.get("maintenance")):
                    raise UsageError("Playback is unavailable. Open a new search when music is available.")
            else:
                member = ctx.author
            vc = validate_voice(guild, member, voice)
            if action not in (
                "join",
                "play",
                "queue",
                "nowplaying",
                "seek",
                "shuffle",
                "volume",
                "filter",
                "remove",
                "clearqueue",
                "movequeue",
                "pause",
                "resume",
                "skip",
                "loop",
                "disconnect",
            ):
                raise UsageError(
                    "Use join, play, queue, pause, resume, skip, loop or disconnect."
                )
            if not vc and action not in ("join", "play"):
                raise UsageError("Actualic isn’t in voice.")
            if action in {
                "skip",
                "disconnect",
                "pause",
                "resume",
                "loop",
                "seek",
                "volume",
                "filter",
                "shuffle",
                "remove",
                "clearqueue",
                "movequeue",
            }:
                require_dj(guild, ctx.author)
            if action == "disconnect":
                await vc.disconnect(force=True)
                await ctx.send("Disconnected.")
                return
            client = await backend()
            if not vc:
                perms = voice.permissions_for(guild.me)
                if not perms.connect or not perms.speak:
                    raise UsageError("Actualic needs Connect and Speak.")
            player = client.player_manager.create(guild.id)
            if not vc:
                vc = await voice.connect(cls=Voice, self_deaf=True, self_mute=False)
                if not sweep.is_running():
                    sweep.start()
            if action == "play":
                validate_voice(guild, member, voice)
                if not soundcloud_track(track):
                    raise UsageError("Choose a SoundCloud recording.")
                player.store("offer_recording_retry", offer_recording_retry)
                if len(player.queue) >= 100:
                    raise UsageError("The queue is full.")
                player.add(track, requester=ctx.author.id)
                # Lavalink acknowledges play before its TrackStart event arrives.
                if not player.is_playing and player._next is None:
                    from lavalink.errors import LavalinkError, RequestError

                    player.store("last_problem", None)
                    try:
                        await player.play()
                    except RequestError as error:
                        if error.status in {400, 422}:
                            rejected = player._next
                            player._next = None
                            if rejected is not track:
                                raise ServiceError("The audio server rejected the next queued track.") from None
                            raise PlaybackStartError(
                                "This recording could not be started. Try another upload."
                            ) from None
                        raise ServiceError(
                            "The audio server rejected playback. Try again shortly."
                        ) from None
                    except (LavalinkError, aiohttp.ClientError, TimeoutError):
                        raise ServiceError(
                            "SoundCloud playback could not be confirmed. Check the queue, then try another recording."
                        ) from None
                    message = (
                        "Starting track"
                        if player._next or not player.current
                        else "Now playing"
                    )
                else:
                    message = "Added to queue"
            elif action in ("queue", "nowplaying"):
                message = None
            elif action in ("pause", "resume"):
                await player.set_pause(action == "pause")
                message = "Paused" if action == "pause" else "Resumed"
            elif action == "skip":
                await skip_track(player)
                message = "Track skipped"
            elif action == "remove":
                if (
                    not query.isascii()
                    or not query.isdecimal()
                    or len(query) > 3
                    or not 1 <= int(query) <= len(player.queue)
                ):
                    raise UsageError("Choose a queue position from the queue command.")
                removed = player.queue.pop(int(query) - 1)
                message = f"Removed {removed.title[:130]} from the queue."
            elif action == "movequeue":
                moved, position = move_queued_track(player.queue, query)
                message = f"Moved {moved.title[:130]} to queue position {position}."
            elif action == "clearqueue":
                player.queue.clear()
                message = "Queue cleared. The current track will continue."
            elif action == "seek":
                parts = query.strip().split(":")
                if (
                    len(parts) > 2
                    or any(
                        not p.isascii() or not p.isdecimal() or len(p) > 6
                        for p in parts
                    )
                    or (len(parts) == 2 and int(parts[-1]) >= 60)
                ):
                    raise UsageError("Enter seconds or minutes:seconds, such as 1:30.")
                seconds = int(parts[-1]) + (
                    60 * int(parts[0]) if len(parts) == 2 else 0
                )
                current = player.current
                if (
                    player._next is not None
                    or current is None
                    or not current.is_seekable
                    or seconds * 1000 >= current.duration
                ):
                    raise UsageError(
                        "Pick a time within the current track. Live streams can’t be seeked."
                    )
                await player.seek(seconds * 1000)
                message = f"Seeked to {seconds//60}:{seconds%60:02}."
            elif action == "volume":
                if (
                    not query.isascii()
                    or not query.isdecimal()
                    or len(query) > 3
                    or not 0 <= int(query) <= 100
                ):
                    raise UsageError("Choose a volume from 0 to 100.")
                await player.set_volume(int(query))
                message = f"Volume set to {player.volume}%."
            elif action == "filter":
                message = await set_audio_filter(player, query.strip().casefold())
            elif action == "shuffle":
                player.set_shuffle(not player.shuffle)
                message = "Shuffle enabled." if player.shuffle else "Shuffle disabled."
            elif action == "loop":
                modes = {"off": 0, "track": 1, "queue": 2}
                if query not in modes:
                    raise UsageError("Choose off, track or queue.")
                player.set_loop(modes[query])
                message = f"Loop: {query}"
            else:
                message = f"Connected to {voice.name}."
            if action in {"play", "pause", "resume", "seek", "skip", "remove", "movequeue", "clearqueue"}:
                signal_player(player)
            if action == "queue" and query.strip():
                from community.music_ui import track_line
                from core import application_emojis as icons

                found = queue_matches(player.queue, query[:100])
                lines = [f"`{position:>3}.` {track_line(entry)}" for position, entry in found[:15]]
                page = card(
                    f"{icons.icon('music_queue', '🎵')} Queue search · {safe(query, 60)}",
                    "\n".join(lines) if lines else "Nothing in the queue matches that.",
                    colour=icons.ACCENTS["music_queue"],
                )
                if found:
                    first = found[0][0]
                    page.add_field(
                        name="Next steps",
                        value=f"`{ctx.clean_prefix}movequeue {first} 1` plays it next · "
                              f"`{ctx.clean_prefix}remove {first}` takes it out",
                        inline=False,
                    )
                more = f" · showing 15 of {len(found)}" if len(found) > 15 else ""
                page.set_footer(text=f"{len(player.queue)} queued{more} · Positions as of now")
                await ctx.send(embed=page)
                return
            if action == "queue" and sum(soundcloud_track(t) for t in player.queue) > 8:
                snapshot = [track for track in player.queue if soundcloud_track(track)]
                from community.music_ui import track_line
                from core import application_emojis as icons

                pages = []
                for offset in range(0, len(snapshot), 8):
                    page = card(
                        f"{icons.icon('music_queue', '🎵')} Music queue",
                        "\n".join(
                            f"{index}. {track_line(entry)}"
                            for index, entry in enumerate(
                                snapshot[offset : offset + 8], offset + 1
                            )
                        ),
                        colour=icons.ACCENTS["music_queue"],
                    )
                    page.set_footer(text=f"{len(snapshot)} queued · Snapshot")
                    pages.append(page)
                if pages:
                    pager = PagesView(ctx, pages)
                    pager.message = await ctx.send(embed=pager.embed(), view=pager)
                    return
            if action in ("play", "queue", "nowplaying", "pause", "resume", "skip"):
                embed = music_card(player, action, track=track, status=message)
                view = None
                if action == "nowplaying" or (
                    action == "play" and message != "Added to queue"
                ):
                    live_track = player._next or player.current
                    view = controls(ctx, voice, player)
            else:
                embed = card("Music", message, ctx=ctx, colour=theme.MUSIC)
                view = None
        if view is None:
            await ctx.send(embed=embed)
        else:
            view.message = await ctx.send(embed=embed, view=view)
            if live_track is not None:
                start_card_refresh(view.message, player, live_track, guild, voice, view)

    def add_shortcut(name, description, aliases=(), takes_query=False):
        if takes_query:

            async def shortcut(ctx, *, query: str = ""):
                await music.callback(ctx, name, query=query)

        else:

            async def shortcut(ctx):
                await music.callback(ctx, name)

        command = commands.Command(
            shortcut, name=name, aliases=list(aliases), help=description
        )
        command.add_check(commands.guild_only().predicate)
        command._buckets = music._buckets
        bot.add_command(command)

    add_shortcut(
        "play",
        "Search by song and artist and add a track to the queue.",
        takes_query=True,
    )
    add_shortcut(
        "queue", "See the queue, or search it: queue <title or uploader>.", ("qmusic",),
        takes_query=True,
    )
    add_shortcut("nowplaying", "Show the current track and playback controls.", ("np",))
    add_shortcut(
        "seek",
        "Jump to a point in the current track, for example 1:30.",
        takes_query=True,
    )
    add_shortcut("volume", "Set playback volume from 0 to 100.", takes_query=True)
    add_shortcut(
        "musicfilter", "Set the audio preset to flat or bass.", takes_query=True
    )
    add_shortcut("shuffle", "Switch queue shuffle on or off.")
    add_shortcut(
        "remove", "Remove a queued track by its queue position.", takes_query=True
    )
    add_shortcut(
        "movequeue", "Move a queued track, for example movequeue 3 1.", takes_query=True
    )
    add_shortcut("clearqueue", "Remove queued tracks while keeping the current track.")
    add_shortcut("skip", "Skip the current track.")
    add_shortcut("pause", "Pause playback.")
    add_shortcut("resume", "Resume playback.")
    add_shortcut("loop", "Set repeat mode to off, track, or queue.", takes_query=True)
    add_shortcut(
        "disconnect", "Disconnect Actualic from your voice channel.", ("leavevoice",)
    )
    add_shortcut("join", "Connect Actualic to your voice channel.", ("joinvoice",))

    skip_votes = {}  # guild id -> (track, voter ids); a different track starts a fresh vote

    def skip_card(heading, text, colour=theme.MUSIC):
        from core import application_emojis as icons

        return card(icons.prefix("music_skip", heading, limit=256), text, colour=colour)

    @bot.command(
        name="voteskip",
        aliases=["vs"],
        help="Vote to skip the current track. Server staff: voteskip quorum 25-100 sets the share of listeners needed.",
    )
    @commands.guild_only()
    @commands.cooldown(3, 10, commands.BucketType.member)
    async def voteskip(ctx, setting: str = "", value: str = ""):
        guild = ctx.guild
        if setting.casefold() == "quorum":
            if not (ctx.author.id == guild.owner_id or ctx.author.guild_permissions.manage_guild):
                raise commands.MissingPermissions(["manage_guild"])
            if not value.isascii() or not value.isdecimal() or not 25 <= int(value) <= 100:
                raise UsageError("Choose a quorum from 25 to 100 percent.")
            await asyncio.to_thread(bot.community.change, guild.id, music_vote_quorum=int(value))
            await ctx.send(embed=skip_card(
                "Vote skip quorum set",
                f"A skip now needs **{int(value)}%** of the listeners in Actualic's voice channel.",
                theme.SUCCESS,
            ))
            return
        if setting:
            raise UsageError(f"Use `{ctx.clean_prefix}voteskip`, or `{ctx.clean_prefix}voteskip quorum <25-100>`.")
        if not bot.community.enabled(guild.id, "music"):
            raise UsageError("The music module is disabled.")
        voice = ctx.author.voice.channel if ctx.author.voice else None
        if not isinstance(voice, discord.VoiceChannel):
            raise UsageError("Join Actualic's voice channel to vote.")
        async with locks.setdefault(guild.id, asyncio.Lock()):
            if not validate_voice(guild, ctx.author, voice):
                raise UsageError("Actualic isn’t in voice.")
            audio = vars(bot).get("audio")
            player = audio.player_manager.get(guild.id) if audio else None
            current = player.current if player else None
            if current is None or player._next is not None:
                raise UsageError("Nothing is playing right now.")
            listeners = skip_listeners(voice)
            if ctx.author.id not in listeners:
                raise UsageError("Undeafen to vote. Only members who can hear the music count.")
            track, voters = skip_votes.get(guild.id, (None, set()))
            # Votes from members who left or deafened no longer count.
            voters = ({*voters} if track is current else set()) & listeners | {ctx.author.id}
            quorum = bot.community.config(guild.id).get("music_vote_quorum", VOTE_QUORUM)
            needed = votes_needed(listeners, quorum)
            title = safe(getattr(current, "title", "this track"), 150)
            queued_it = getattr(current, "requester", None) == ctx.author.id
            if queued_it or len(voters) >= needed:
                await skip_track(player)
                signal_player(player)
                skip_votes.pop(guild.id, None)
                reason = ("You queued it, so your vote is enough." if queued_it
                          else f"{len(voters)} of {len(listeners)} listeners voted.")
                embed = skip_card("Skipped", f"**{title}** was skipped. {reason}")
            else:
                skip_votes[guild.id] = (current, voters)
                embed = skip_card("Vote to skip", f"**{title}**")
                embed.add_field(name="Votes", value=f"{vote_bar(len(voters), needed)} **{len(voters)}/{needed}**")
                embed.add_field(name="Needed", value=f"{quorum}% of {len(listeners)} listeners")
                embed.add_field(
                    name="Add yours",
                    value=f"Others in the channel can use `{ctx.clean_prefix}voteskip`. "
                          "Votes reset when the track changes.",
                    inline=False,
                )
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
