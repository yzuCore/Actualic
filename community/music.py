import asyncio
import os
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
from core.permissions import has_permission
from community.music_ui import PlaybackControls, music_card, refresh_playback_card
from community.music_voice import Voice, search_player_type
from community.track_search import source_problem, select_track
from community.player_controls import (
    move_queued_track,
    skip_listeners,
    votes_needed,
    vote_bar,
    queue_matches,
    player_revision,
    signal_player,
    skip_track,
    set_audio_filter,
    choose_recording,
    PlaybackStartError,
    skip_card,
)


VOTE_QUORUM = 50  # percent of listeners a vote skip needs unless the server sets another


def connect_audio(bot, library_path, track_changed):
    """Open the audio connection when it is first needed, and tidy up players nobody is using."""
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
            if bot.audio.node_manager.available_nodes:
                return bot.audio
            await asyncio.sleep(0.1)
        raise ServiceError("Music isn't working right now. Try again in a minute.")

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
    return backend, sweep


def add_dashboard_controls(bot, locks, validate_voice, require_dj):
    """Let the dashboard's playback buttons follow the same rules as the commands."""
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
                raise UsageError("You can't control the music in that server any more.")
            if bot.feature_state.data.get("maintenance") or not dashboard_controls(guild, actor):
                raise UsageError("Join the voice channel Actualic is in, then try again.")
            audio = vars(bot).get("audio")
            player = audio.player_manager.get(guild.id) if audio else None
            if not player or not player.is_connected:
                raise UsageError("Nothing is playing right now. Start a song with `?play`.")
            tracks = [track for track in player.queue if soundcloud_track(track)]
            if player_revision(player, tracks) != expected:
                raise UsageError("The song or queue changed while you were choosing. Refresh, then try again.")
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
                raise UsageError("Choose one of the playback buttons.")
            signal_player(player)

    bot.dashboard_playback = dashboard_playback
    bot.dashboard_music_controls = dashboard_controls


def player_controls(bot, locks, validate_voice, require_dj):
    """The buttons under the player card."""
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
                        raise UsageError("These buttons don't work any more. Run `?nowplaying` for new ones.")
                    member = guild.get_member(interaction.user.id)
                    if member is None or not validate_voice(guild, member, voice):
                        raise UsageError(
                            "Join the voice channel Actualic is in, then try again."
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
    return controls


def add_mixtape(bot, mixtapes, validate_voice, library_voice):
    """The server's shared mixtape."""
    @bot.command(help="View the shared SoundCloud mixtape. Use open, add, play, close, remove or reset.")
    @commands.guild_only()
    @commands.cooldown(3, 10, commands.BucketType.user)
    async def mixtape(ctx, action: str = "show", position: int = 0):
        action = action.casefold()
        guild = ctx.guild
        if not bot.community.enabled(guild.id, "music"):
            raise UsageError("Mixtapes use music, which is turned off in this server. An administrator can turn it on with `?modules music on`.")
        saved = await asyncio.to_thread(get_record, mixtapes, guild.id) or {}
        if action == "suggest":
            voice = ctx.author.voice.channel if ctx.author.voice else None
            if voice is None or not validate_voice(guild, ctx.author, voice):
                raise UsageError("Join the voice channel Actualic is in, then try again.")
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
        if action != "add" and not has_permission(ctx.author, "manage_guild"):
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
                raise UsageError("There's no song playing that can be saved. Play one first.")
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


def add_shortcuts(bot, music):
    """?play, ?skip and the rest: each one runs the matching ?music action."""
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


def add_vote_skip(bot, locks, validate_voice):
    """Vote to skip the current track."""
    skip_votes = {}  # guild id -> (track, voter ids); a different track starts a fresh vote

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
            if not has_permission(ctx.author, "manage_guild"):
                raise commands.MissingPermissions(["manage_guild"])
            if not value.isascii() or not value.isdecimal() or not 25 <= int(value) <= 100:
                raise UsageError("Choose how many listeners have to agree, from 25 to 100 percent.")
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
            raise UsageError("Music is turned off in this server. An administrator can turn it on with `?modules music on`.")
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


def install(bot):
    locks = WeakValueDictionary()
    refreshes = {}
    retry_pickers = {}
    bot.music_card_refreshes = refreshes
    bot.music_retry_pickers = retry_pickers
    library_path = RUNTIME / LIBRARY
    mixtapes = RUNTIME / "guild_mixtape.json"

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
                raise UsageError("That playlist is empty, or it doesn't exist. `?library` lists yours.")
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
                    "None of those tracks can be played from SoundCloud right now. They're still saved in your library."
                )
        async with locks.setdefault(guild.id, asyncio.Lock()):
            member = guild.get_member(user)
            if member is None or not validate_voice(guild, member, voice):
                raise UsageError("Join the voice channel Actualic is in, then try again.")
            player = client.player_manager.get(guild.id)
            if not player:
                raise UsageError("Nothing is playing right now. Start a song with `?play`.")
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
        if ctx.author.id != ctx.guild.owner_id:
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
    controls = player_controls(bot, locks, validate_voice, require_dj)
    add_mixtape(bot, mixtapes, validate_voice, library_voice)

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
            raise UsageError("Music is turned off in this server. An administrator can turn it on with `?modules music on`.")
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
                    raise UsageError("Actualic can't join that voice channel. Ask staff to give it **Connect** and **Speak** there.")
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
                    raise UsageError("Choose a track number from `?queue`.")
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

    add_shortcuts(bot, music)
    add_vote_skip(bot, locks, validate_voice)
