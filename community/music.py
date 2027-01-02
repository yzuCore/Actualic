import asyncio
import os
import time
from weakref import WeakValueDictionary

import aiohttp

import discord
from discord.ext import commands, tasks
from core.command_input import is_server_owner, RoleReference, ServiceError, send_command_error
from core.paths import RUNTIME
from core import theme
from database.storage import get_record
from community.music_library import (
    LIBRARY,
    MAX_TRACKS,
    add_favourite,
    install_library,
    packed,
    record_play,
    save_queue,
    playable_track,
)
from core.command_ui import PagesView, UsageError, card, safe
from core.access import require_music
from core.permissions import has_permission
from community.lyrics import LyricsFinder
from community.lyrics_command import install_lyrics
from community.music_status import ChannelStatus
from community.music_ui import cover_colour, music_card, refresh_playback_card
from community.music_voice import Voice, search_player_type
from community.track_search import SearchSuggestions, source_problem, select_track
from community import equalizer, youtube_music as youtube
from community.music_sets import install_sets
from community.radio import install_radio, queue_place
from community.player_controls import (
    change_loop,
    change_shuffle,
    choose_recording,
    move_queued_track,
    PlaybackStartError,
    queue_matches,
    set_audio_filter,
    signal_player,
    skip_track,
)
from community.music_controls import (
    add_dashboard_controls,
    add_intros,
    add_mixtape,
    add_queue_extras,
    add_shortcuts,
    add_vote_skip,
    player_controls,
)


JOIN_TIMEOUT = 10


def connect_audio(bot, library_path, track_changed):
    async def backend():
        if not hasattr(bot, "audio"):
            try:
                import lavalink
            except ImportError:
                raise UsageError(
                    "Music isn't installed on this copy of Actualic. The person who runs it can add it."
                ) from None
            password = os.getenv("LAVALINK_PASSWORD")
            if not password:
                raise UsageError("Music isn't set up on this copy of Actualic. The person who runs it needs to start the music server.")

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
            if any(node.session_id for node in bot.audio.node_manager.available_nodes):
                return bot.audio
            await asyncio.sleep(0.1)
        raise ServiceError("Music isn't working right now. Try again in a minute.")

    @tasks.loop(seconds=30)
    async def sweep():
        for vc in list(bot.voice_clients):
            if not isinstance(vc, Voice):
                continue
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
        bot.radio.prune()

    bot.music_sweep = sweep
    return backend, sweep


def install(bot):
    locks = WeakValueDictionary()
    refreshes = {}
    retry_pickers = {}
    bot.music_card_refreshes = refreshes
    bot.music_retry_pickers = retry_pickers
    bot.music_status = ChannelStatus(bot)
    bot.lyrics = LyricsFinder()
    library_path = RUNTIME / LIBRARY
    mixtapes = RUNTIME / "guild_mixtape.json"

    async def track_changed(event):
        radio.track_changed(event)
        signal_player(event.player)
        bot.music_status.refresh(event.player.guild_id)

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

                getLogger(__name__).warning("Could not show the retry picker.")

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
        if player.fetch("lyrics") is True:
            wake.set()

        async def run():
            try:
                await refresh_playback_card(
                    message, player, shown, active, follow_queue=True, displayed=view,
                    wake=wake, lyrics=bot.lyrics.for_track,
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

    async def on_guild_channel_delete(channel):
        vc = channel.guild.voice_client
        if isinstance(vc, Voice) and vc.channel.id == channel.id:
            await vc.disconnect(force=True)

    bot.add_listener(on_guild_channel_delete)

    backend, sweep = connect_audio(bot, library_path, track_changed)

    def validate_voice(guild, member, voice):
        if (
            not bot.community.enabled(guild.id, "music")
            or not member.voice
            or member.voice.channel != voice
        ):
            raise UsageError(
                "That didn't play, because music was turned off or you left the voice channel. Join it and try again."
            )
        vc = guild.voice_client
        if vc and (not isinstance(vc, Voice) or vc.channel != voice):
            raise UsageError("Join the voice channel Actualic is in, then try again.")
        return vc

    def require_dj(guild, member):
        roles = bot.community.config(guild.id).get("music_dj_roles", [])
        if (
            roles
            and member.id != guild.owner_id
            and not (
                has_permission(member, "manage_guild")
                or any(role.id in roles for role in member.roles)
            )
        ):
            raise UsageError(
                "Only members with this server's DJ role, or with Manage Server, can change the music."
            )

    async def library_voice(ctx, action, name, *, shared=None):
        guild = ctx.guild
        voice = ctx.author.voice.channel if ctx.author.voice else None
        if not isinstance(voice, discord.VoiceChannel):
            raise UsageError("Join the voice channel Actualic is in, then try again.")
        if not validate_voice(guild, ctx.author, voice):
            raise UsageError("Join the voice channel Actualic is in, then try again.")
        client = await backend()
        user = ctx.author.id
        tracks = None
        skipped = 0
        if action == "play":
            saved = await asyncio.to_thread(get_record, library_path, user) or {} if shared is None else {}
            rows = shared if shared is not None else (
                saved.get("favourites", []) if name == "favourites"
                else saved.get("queues", {}).get(name, [])
            )
            if not rows:
                raise UsageError("That playlist is empty, or it doesn't exist. `.library` lists yours.")
            from lavalink.errors import LavalinkError

            try:
                tracks = await asyncio.wait_for(
                    client.decode_tracks([row[0] for row in rows[:MAX_TRACKS]]), 10
                )
            except (LavalinkError, aiohttp.ClientError, TimeoutError):
                raise UsageError(
                    "These recordings could not be loaded. Search for the songs again to update the playlist."
                ) from None
            tracks = [track for track in tracks if playable_track(track)]
            skipped = len(rows) - len(tracks)
            if not tracks:
                raise UsageError(
                    f"None of those tracks can be played from {youtube.places()} right now. They're still saved in your library."
                )
        async with locks.setdefault(guild.id, asyncio.Lock()):
            member = guild.get_member(user)
            if member is None or not validate_voice(guild, member, voice):
                raise UsageError("Join the voice channel Actualic is in, then try again.")
            player = client.player_manager.get(guild.id)
            if not player:
                raise UsageError("Nothing is playing right now. Start a song with `.play`.")
            if action == "play":
                require_dj(guild, member)
                if len(player.queue) + len(tracks) > 100:
                    raise UsageError(
                        "There’s not enough room in the queue for that playlist."
                    )
                fair = bot.community.config(guild.id).get("music_fair_queue") is True
                place = queue_place(player, user, False)
                for offset, track in enumerate(tracks):
                    index = queue_place(player, user, True) if fair else None if place is None else place + offset
                    player.add(track, requester=user, **({} if index is None else {"index": index}))
                if not player.is_playing and player._next is None:
                    await player.play()
                reply = f"Added {len(tracks)} saved tracks to the queue."
                if skipped:
                    reply += f" Skipped {skipped} unsupported or unavailable tracks. Your library was kept."
            elif action == "favourite":
                item = packed(player.current)
                if not item:
                    raise UsageError("There's no song playing that can be saved. Play one first.")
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
                        "Some songs in the queue can't be saved. Remove them, then try again."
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
        if not is_server_owner(ctx.guild, ctx.author):
            raise commands.CheckFailure()
        if role is not None:
            config = bot.community.config(ctx.guild.id)
            offered = set(config.get("rewards", {}).values())
            for panel in config.get("panels", {}).values():
                offered.update(panel.get("roles", []))
            if role.is_default() or role.id in offered:
                raise UsageError(
                    "Choose a different role for DJs. Members can get that one from a role panel or by levelling up."
                )
        await asyncio.to_thread(
            bot.community.change, ctx.guild.id, music_dj_roles=[role.id] if role else []
        )
        await ctx.send(
            "DJ role saved."
            if role
            else "Playback is available to members in the same voice channel."
        )

    add_dashboard_controls(bot, locks, validate_voice, require_dj)
    eq = equalizer.install(bot, locks, validate_voice, require_dj)
    controls = player_controls(bot, locks, validate_voice, require_dj,
                               view_for=lambda ctx, apply, track: radio.view(ctx, apply, track))
    add_mixtape(bot, mixtapes, validate_voice, library_voice)

    @bot.command(
        help="Music: .music join, play SONG TITLE by ARTIST (or a link to the song), queue, pause, resume, skip, loop off|track|queue, disconnect."
    )
    @commands.guild_only()
    @commands.cooldown(12, 10, commands.BucketType.member)
    async def music(ctx, action: str = "queue", *, query: str = ""):
        action = action.casefold()
        if action == "musicfilter":
            action = "filter"
        if action == "play" and not query.strip():
            raise UsageError("Enter a song title, and the artist if you know it, or a link to it.")
        guild = ctx.guild
        if not bot.community.enabled(guild.id, "music"):
            raise UsageError("Music is turned off in this server. An administrator can turn it on with `.modules music on`.")
        require_music(bot, guild, ctx.author, ctx.channel, action)
        voice = ctx.author.voice.channel if ctx.author.voice else None
        if not isinstance(voice, discord.VoiceChannel):
            raise UsageError("Join a voice channel first.")
        if action == "play":
            matches = await select_track(
                await backend(), query, catalogue=getattr(bot, "lastfm_service", None),
            )
            choices = list(matches) if isinstance(matches, list) else [matches]
            track = None if isinstance(matches, list) else matches
            while choices:
                if track is None:
                    if isinstance(matches, SearchSuggestions):
                        track = await choose_recording(
                            ctx, choices, matches.description, heading=matches.heading,
                        )
                    else:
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

    async def run_music(ctx, action, query, guild, voice, track=None):
        live_track = None
        async with locks.setdefault(guild.id, asyncio.Lock()):
            if action == "play":
                member = guild.get_member(ctx.author.id)
                guard = getattr(bot, "feature_state", None)
                if member is None or (guard and guard.data.get("maintenance")):
                    raise UsageError("Music isn't working right now. Search again in a minute.")
            else:
                member = ctx.author
            vc = validate_voice(guild, member, voice)
            if action == "disconnect" and not vc and guild.me.voice:
                if guild.me.voice.channel != voice:
                    raise UsageError("Join the voice channel Actualic is in, then try again.")
                require_dj(guild, ctx.author)
                await guild.change_voice_state(channel=None)
                await ctx.send("👋 Disconnected.")
                return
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
                sets.stop(guild.id)
                await vc.disconnect(force=True)
                await ctx.send("👋 Disconnected.")
                return
            client = await backend()
            if not vc:
                perms = voice.permissions_for(guild.me)
                if not perms.connect or not perms.speak:
                    raise UsageError("Actualic can't join that voice channel. Ask staff to give it **Connect** and **Speak** there.")
            player = client.player_manager.create(guild.id)
            if not vc:
                try:
                    vc = await voice.connect(cls=Voice, timeout=JOIN_TIMEOUT, self_deaf=True, self_mute=False)
                except TimeoutError:
                    raise ServiceError("Discord didn't let Actualic into that voice channel in time. Try again.") from None
                if not sweep.is_running():
                    sweep.start()
            vc.visiting = False
            if action == "play":
                validate_voice(guild, member, voice)
                if not playable_track(track):
                    raise UsageError(f"Choose a recording from {youtube.places()}.")
                player.store("offer_recording_retry", offer_recording_retry)
                if len(player.queue) >= 100:
                    raise UsageError("The queue is full.")
                place = queue_place(player, ctx.author.id, bot.community.config(guild.id).get("music_fair_queue"))
                player.add(track, requester=ctx.author.id, **({} if place is None else {"index": place}))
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
                                raise ServiceError("The next song in the queue wouldn't play.") from None
                            raise PlaybackStartError(
                                "This recording could not be started. Try another upload."
                            ) from None
                        raise ServiceError(
                            "That song wouldn't play. Try again, or choose another version."
                        ) from None
                    except (LavalinkError, aiohttp.ClientError, TimeoutError):
                        raise ServiceError(
                            "Actualic can't tell whether that song started. Check the queue, then try another version."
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
                if action == "nowplaying" and query.strip():
                    if query.strip().casefold() != "lyrics":
                        raise UsageError(f"Use `{ctx.clean_prefix}nowplaying`, or `{ctx.clean_prefix}nowplaying lyrics` for the words too.")
                    player.store("lyrics", True)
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
                    raise UsageError("Choose a track number from `.queue`.")
                removed = player.queue.pop(int(query) - 1)
                message = f"Removed {removed.title[:130]} from the queue."
            elif action == "movequeue":
                moved, position = move_queued_track(player.queue, query)
                message = f"Moved {moved.title[:130]} to queue position {position}."
            elif action == "clearqueue":
                sets.stop(guild.id)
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
                    raise UsageError("Type a time such as `1:30`, or a number of seconds.")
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
                        "Pick a time before the end of the song. You can't skip around in a live stream."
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
                message = await set_audio_filter(player, query, equalizer.saved_presets(bot, guild.id))
            elif action == "shuffle":
                message = change_shuffle(player, not player.shuffle)
            elif action == "loop":
                modes = {"off": 0, "track": 1, "song": 1, "queue": 2, "album": 2}
                query = query.strip().casefold()
                if query not in modes:
                    raise UsageError("Choose off, track or queue.")
                message = change_loop(player, modes[query])
            else:
                message = f"Connected to {voice.mention}."
            if action in {"play", "pause", "resume", "seek", "skip", "remove", "movequeue", "clearqueue", "loop", "shuffle"}:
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
                page.set_footer(text=f"{len(player.queue)} queued{more}")
                await ctx.send(embed=page)
                return
            if action == "queue" and sum(playable_track(t) for t in player.queue) > 8:
                snapshot = [track for track in player.queue if playable_track(track)]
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
                    page.set_footer(text=f"{len(snapshot)} queued")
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
                embed = card(None, message, colour=theme.MUSIC)
                view = None
        if action in ("play", "nowplaying", "pause", "resume", "skip"):
            if (shown := track or player._next or player.current) is not None:
                embed.colour = await cover_colour(shown)
        plain = {"as_written": True} if embed.colour is None else {}
        if view is None:
            await ctx.send(embed=embed, **plain)
        else:
            view.message = await ctx.send(embed=embed, view=view, **plain)
            if live_track is not None:
                start_card_refresh(view.message, player, live_track, guild, voice, view)

    radio = install_radio(bot, locks=locks, backend=backend, run_music=run_music, validate_voice=validate_voice,
                          require_dj=require_dj, library=library_path)
    sets = install_sets(bot, locks=locks, backend=backend, run_music=run_music, finder=radio.finder, check=radio.check)
    add_shortcuts(bot, music)
    install_lyrics(bot)
    add_vote_skip(bot, locks, validate_voice)
    add_queue_extras(bot, locks, validate_voice, require_dj, stop_adding=sets.stop)
    add_intros(bot, locks, backend, sweep, library_path)
