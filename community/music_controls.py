import asyncio
import logging
import re
import time

import aiohttp
import discord
from discord.ext import commands

from core.paths import RUNTIME
from core import theme
from database.storage import get_record, update_record
from community.music_library import MAX_TRACKS, packed, playable_track
from core.command_input import ServiceError, duration_seconds
from core.command_ui import card, safe, UsageError
from core.access import require_music
from core.permissions import has_permission, no_waiting
from community import equalizer
from community.music_ui import REDRAWS, PlaybackControls, clock
from community.music_voice import Voice
from community.radio import take_turns
from community.track_search import SearchSuggestions, select_track
from community.player_controls import (
    AFTER_LOOP,
    LOOPS,
    change_loop,
    change_shuffle,
    choose_recording,
    player_revision,
    set_audio_filter,
    signal_player,
    skip_card,
    skip_listeners,
    skip_track,
    vote_bar,
    votes_needed,
)

log = logging.getLogger(__name__)
VOTE_QUORUM = 50
SLEEP_MOST = 12 * 3600
FADE_STEPS, FADE_PAUSE = 12, 1.5
INTRO_LENGTH = 8000
INTRO_WAIT = 300
INTRO_SETTLE = 1.5


def add_dashboard_controls(bot, locks, validate_voice, require_dj):
    sound = equalizer.Equaliser(bot, locks, validate_voice, require_dj)

    def dashboard_locked(guild, actor):
        try:
            require_dj(guild, actor)
        except UsageError:
            return "You need the DJ role to change this."
        voice = actor.voice.channel if actor.voice else None
        try:
            if voice is not None and validate_voice(guild, actor, voice):
                return None
        except UsageError:
            pass
        return "Join the voice channel to change this."

    async def dashboard_playback(guild, actor, action, expected, index=None, value=None):
        async with locks.setdefault(guild.id, asyncio.Lock()):
            if bot.get_guild(guild.id) is not guild or guild.unavailable:
                raise UsageError("You can't control the music in that server any more.")
            if bot.feature_state.data.get("maintenance"):
                raise UsageError("Actualic is being worked on. Try again soon.")
            if locked := dashboard_locked(guild, actor):
                raise UsageError(locked)
            require_music(bot, guild, actor, None, action)
            if action in {"preset", "eq", "eqsave"}:
                equalizer.require_eq(bot, guild, actor, None)
            audio = vars(bot).get("audio")
            player = audio.player_manager.get(guild.id) if audio else None
            if not player or not player.is_connected:
                raise UsageError("Nothing is playing right now. Start a song with `.play`.")
            tracks = [track for track in player.queue if playable_track(track)]
            if player_revision(player, tracks) != expected:
                raise UsageError("The song or queue changed while you were choosing. Refresh, then try again.")
            if action == "toggle":
                await player.set_pause(not player.paused)
            elif action == "skip":
                await skip_track(player)
            elif action == "seek" and type(value) is int and player._next is None and player.current is not None:
                if not player.current.is_seekable or not 0 <= value < player.current.duration:
                    raise UsageError("Pick a point inside the song. You can't skip around in a live stream.")
                await player.seek(value)
            elif action == "volume" and type(value) is int and 0 <= value <= 100:
                await player.set_volume(value)
            elif action == "loop" and type(value) is int and value in LOOPS:
                change_loop(player, value)
            elif action == "shuffle" and type(value) is bool:
                change_shuffle(player, value)
            elif action == "preset" and isinstance(value, str):
                await set_audio_filter(player, value, equalizer.saved_presets(bot, guild.id))
            elif action == "eq" and equalizer.valid_levels(value):
                await equalizer.set_levels(player, value)
            elif action == "eqsave" and isinstance(value, str):
                await sound.save(guild, player, value)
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
    bot.dashboard_music_locked = dashboard_locked


def player_controls(bot, locks, validate_voice, require_dj, view_for=None):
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
            retry = bucket.update_rate_limit() if bucket and not await no_waiting(bot, interaction.user) else None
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
                        raise UsageError("These buttons don't work any more. Run `.nowplaying` for new ones.")
                    member = guild.get_member(interaction.user.id)
                    if member is None or not validate_voice(guild, member, voice):
                        raise UsageError(
                            "Join the voice channel Actualic is in, then try again."
                        )
                    if action != "lyrics":
                        require_dj(guild, member)
                    require_music(bot, guild, member, interaction.channel, action)
                    if action.startswith("filter:"):
                        equalizer.require_eq(bot, guild, member, interaction.channel)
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
                    elif action == "loop":
                        reply = change_loop(player, AFTER_LOOP[player.loop])
                    elif action == "shuffle":
                        reply = change_shuffle(player, not player.shuffle)
                    elif action == "lyrics":
                        player.store("lyrics", player.fetch("lyrics") is not True)
                        reply = "Lyrics hidden."
                    elif action.startswith("filter:"):
                        reply = await set_audio_filter(player, action.removeprefix("filter:"))
                    else:
                        raise UsageError("Choose a playback control.")
                    redraw = action in REDRAWS and view.follow(player)
                    signal_player(player)
                if redraw:
                    try:
                        await interaction.edit_original_response(view=view)
                    except discord.HTTPException:
                        view.shown = None
                        signal_player(player)
                if action == "lyrics" and player.fetch("lyrics") is True:
                    found = await bot.lyrics.for_track(view.displayed_track)
                    reply = ("Lyrics are on the card now." if found is not None and found.timed else
                             "This song has no timed lyrics. They'll show when a song has some.")
            except UsageError as error:
                reply = str(error)
            finally:
                busy = False
            await interaction.followup.send(reply, ephemeral=True)

        if shown is None:
            return None
        view = view_for(ctx, apply, shown) if view_for else PlaybackControls(ctx, apply)
        view.displayed_track = shown
        view.follow(player)
        return view
    return controls


def add_mixtape(bot, mixtapes, validate_voice, library_voice):
    @bot.command(help="View the shared SoundCloud mixtape. Use open, add, play, close, remove or reset.")
    @commands.guild_only()
    @commands.cooldown(3, 10, commands.BucketType.user)
    async def mixtape(ctx, action: str = "show", position: int = 0):
        action = action.casefold()
        guild = ctx.guild
        if not bot.community.enabled(guild.id, "music"):
            raise UsageError("Mixtapes use music, which is turned off in this server. An administrator can turn it on with `.modules music on`.")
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
            text = "\n".join(f"{i}. {safe(title, 65)}" for i, (_, title) in enumerate(tracks, 1))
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
        await ctx.send("✅ Server mixtape cleared.")


def add_shortcuts(bot, music):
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
        ("p",),
        takes_query=True,
    )
    add_shortcut(
        "queue", "See the queue, or search it: queue <title or uploader>.", ("qmusic",),
        takes_query=True,
    )
    add_shortcut(
        "nowplaying", "Show the current track and its controls. Add lyrics to follow the words.", ("np",),
        takes_query=True,
    )
    add_shortcut(
        "seek",
        "Jump to a point in the current track, for example 1:30.",
        takes_query=True,
    )
    add_shortcut("volume", "Set playback volume from 0 to 100.", ("vol",), takes_query=True)
    add_shortcut(
        "musicfilter", "Use a sound preset, such as bass or rock. eq has more.", takes_query=True
    )
    add_shortcut("shuffle", "Play the queue in a random order. Run it again to go back to normal.")
    add_shortcut(
        "remove", "Remove a queued track by its queue position.", takes_query=True
    )
    add_shortcut(
        "movequeue", "Move a queued track, for example movequeue 3 1.", takes_query=True
    )
    add_shortcut("clearqueue", "Remove queued tracks while keeping the current track.", ("cq",))
    add_shortcut("skip", "Skip the current track.", ("next",))
    add_shortcut("pause", "Pause playback.")
    add_shortcut("resume", "Resume playback.")
    add_shortcut("loop", "Loop the current song, or the whole queue: loop track, queue or off.", takes_query=True)
    add_shortcut(
        "disconnect", "Disconnect Actualic from your voice channel.", ("leavevoice", "leave", "dc")
    )
    add_shortcut("join", "Connect Actualic to your voice channel.", ("joinvoice", "connect"))


def add_vote_skip(bot, locks, validate_voice):
    skip_votes = {}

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
            raise UsageError("Music is turned off in this server. An administrator can turn it on with `.modules music on`.")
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
                embed = skip_card("Vote to skip", f"**{title}**\n{vote_bar(len(voters), needed)} "
                                  f"**{len(voters)}/{needed}** · `{ctx.clean_prefix}voteskip`")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


def add_queue_extras(bot, locks, validate_voice, require_dj, *, stop_adding):
    timers = bot.music_sleep_timers = {}

    def music_on(guild):
        if not bot.community.enabled(guild.id, "music"):
            raise UsageError("Music is turned off in this server. An administrator can turn it on with `.modules music on`.")

    @bot.command(help="Take turns in the queue, so one person can't fill it. Needs Manage Server to change.")
    @commands.guild_only()
    async def fairqueue(ctx, mode: str = ""):
        music_on(ctx.guild)
        mode = mode.casefold()
        now = bot.community.config(ctx.guild.id).get("music_fair_queue") is True
        if not mode:
            await ctx.send(f"The fair queue is **{'on' if now else 'off'}**. "
                           + ("Everyone's songs take turns." if now else "Songs play in the order they were added.")
                           + f"\n-# Staff can change it with `{ctx.clean_prefix}fairqueue {'off' if now else 'on'}`.")
            return
        if mode not in {"on", "off"}:
            raise UsageError(f"Use `{ctx.clean_prefix}fairqueue on` or `{ctx.clean_prefix}fairqueue off`.")
        if not has_permission(ctx.author, "manage_guild"):
            raise commands.MissingPermissions(["manage_guild"])
        async with locks.setdefault(ctx.guild.id, asyncio.Lock()):
            await asyncio.to_thread(bot.community.change, ctx.guild.id, music_fair_queue=mode == "on" or None)
            audio = vars(bot).get("audio")
            player = audio.player_manager.get(ctx.guild.id) if audio else None
            if mode == "on" and player:
                take_turns(player)
                signal_player(player)
        await ctx.send("✅ The fair queue is on. Everyone's songs take turns now." if mode == "on"
                       else "✅ The fair queue is off. New songs go to the end.")

    def running_in(guild):
        timer = timers.get(guild.id)
        return timer if timer and timer[2] is guild.voice_client else None

    async def wind_down(guild, voice, seconds):
        from lavalink.errors import LavalinkError

        await asyncio.sleep(seconds)
        player = bot.audio.player_manager.get(guild.id)
        volume = player.volume if player else 0
        try:
            if player and player.current and not player.paused:
                for step in range(1, FADE_STEPS + 1):
                    if guild.voice_client is not voice:
                        return
                    await player.set_volume(round(volume * (1 - step / FADE_STEPS)))
                    await asyncio.sleep(FADE_PAUSE)
        except asyncio.CancelledError:
            if guild.voice_client is voice:
                await player.set_volume(volume)
            raise
        except (LavalinkError, aiohttp.ClientError, TimeoutError):
            pass
        async with locks.setdefault(guild.id, asyncio.Lock()):
            if guild.voice_client is voice:
                stop_adding(guild.id)
                await voice.disconnect(force=True)

    def finished(guild_id, task):
        if timers.get(guild_id, (None,))[0] is task:
            del timers[guild_id]
        if not task.cancelled() and task.exception():
            log.warning("A sleep timer couldn't finish (%s).", type(task.exception()).__name__)

    @bot.command(help="Fade the music out and leave after a while: sleeptimer 30m. Use off to stop it.")
    @commands.guild_only()
    @commands.cooldown(3, 10, commands.BucketType.member)
    async def sleeptimer(ctx, *, length: str = ""):
        guild, length = ctx.guild, length.strip().casefold()
        music_on(guild)
        running = running_in(guild)
        if not length:
            await ctx.send(f"The music fades out <t:{int(running[1])}:R>.\n-# `{ctx.clean_prefix}sleeptimer off` stops that."
                           if running else f"No sleep timer is set. Try `{ctx.clean_prefix}sleeptimer 30m`.")
            return
        channel = ctx.author.voice.channel if ctx.author.voice else None
        voice = validate_voice(guild, ctx.author, channel) if isinstance(channel, discord.VoiceChannel) else None
        if voice is None:
            raise UsageError("Join the voice channel Actualic is in, then try again.")
        require_dj(guild, ctx.author)
        if length in {"off", "stop", "cancel"}:
            if running is None:
                raise UsageError("No sleep timer is set.")
            running[0].cancel()
            await ctx.send("✅ Sleep timer off. The music carries on.")
            return
        seconds = duration_seconds(length + "m" if length.isdecimal() else length, maximum=SLEEP_MOST)
        if not seconds or seconds < 60:
            raise UsageError("Choose a time from 1 minute to 12 hours, such as `30m` or `1h`.")
        if guild.id in timers:
            timers[guild.id][0].cancel()
        voice.visiting = False
        ends = time.time() + seconds
        task = asyncio.create_task(wind_down(guild, voice, seconds))
        timers[guild.id] = (task, ends, voice)
        task.add_done_callback(lambda done: finished(guild.id, done))
        await ctx.send(f"😴 The music fades out <t:{int(ends)}:R>, then Actualic leaves."
                       f"\n-# `{ctx.clean_prefix}sleeptimer off` stops that.")


def intro_request(text):
    found = re.fullmatch(r"(.+?)\s+at\s+([0-9]{1,2}):([0-5][0-9])", text.strip(), re.IGNORECASE | re.DOTALL)
    return (found[1], (int(found[2]) * 60 + int(found[3])) * 1000) if found else (text.strip(), 0)


class Intros:
    def __init__(self, bot, locks, backend, sweep, path):
        self.bot, self.locks, self.backend, self.sweep, self.path = bot, locks, backend, sweep, path
        self.lately = {}

    def allowed(self, guild):
        return (self.bot.community.config(guild.id).get("music_intros") is True and self.bot.community.enabled(guild.id, "music")
                and not self.bot.feature_state.data.get("maintenance"))

    async def saved(self, user):
        return (await asyncio.to_thread(get_record, self.path, user) or {}).get("intro")

    async def save(self, user, intro):
        def change(current):
            current = current or {}
            current.pop("intro", None)
            return {**current, "intro": intro} if intro else current or None

        await asyncio.to_thread(update_record, self.path, user, change)

    async def joined(self, member, before, after):
        guild = member.guild
        if member.bot or before.channel is not None or after.channel is None or not self.allowed(guild):
            return
        now = time.monotonic()
        self.lately = {key: when for key, when in self.lately.items() if now - when < INTRO_WAIT}
        if (guild.id, member.id) in self.lately or not (intro := await self.saved(member.id)):
            return
        from lavalink.errors import LavalinkError

        await asyncio.sleep(INTRO_SETTLE)
        try:
            await self.play(guild, member, intro)
        except (LavalinkError, aiohttp.ClientError, discord.HTTPException, TimeoutError,
                ServiceError, UsageError, ValueError) as error:
            log.info("An intro couldn't be played (%s).", type(error).__name__)

    def room(self, guild, member):
        channel, voice = member.voice.channel if member.voice else None, guild.voice_client
        if not isinstance(channel, discord.VoiceChannel) or channel == guild.afk_channel or not self.allowed(guild):
            return None
        if voice is not None:
            audio = vars(self.bot).get("audio")
            player = audio.player_manager.get(guild.id) if audio else None
            busy = player and (player.current or player._next or player.queue)
            return channel if isinstance(voice, Voice) and voice.channel == channel and not busy else None
        rights = channel.permissions_for(guild.me)
        full = channel.user_limit and len(channel.members) >= channel.user_limit and not rights.move_members
        return channel if rights.connect and rights.speak and not full and guild.me.voice is None else None

    async def play(self, guild, member, intro):
        lock = self.locks.setdefault(guild.id, asyncio.Lock())
        if lock.locked() or self.room(guild, member) is None:
            return
        voice = track = None
        try:
            async with lock:
                client = await self.backend()
                track, = await client.decode_tracks([intro[0]])
                channel = self.room(guild, member)
                if channel is None or not playable_track(track):
                    return
                player = client.player_manager.create(guild.id)
                voice = guild.voice_client
                if voice is None:
                    voice = await channel.connect(cls=Voice, timeout=10, self_deaf=True, self_mute=False)
                    voice.visiting = True
                    if not self.sweep.is_running():
                        self.sweep.start()
                track.extra["intro"] = True
                self.lately[guild.id, member.id] = time.monotonic()
                await player.play(track, start_time=intro[2], end_time=min(intro[2] + INTRO_LENGTH, track.duration))
            for _ in range(INTRO_LENGTH // 1000 + 8):
                await asyncio.sleep(1)
                if track not in (player.current, player._next):
                    break
        finally:
            if voice is not None and voice.visiting:
                await self.leave(guild, voice, track, lock)

    async def leave(self, guild, voice, track, lock):
        async with lock:
            player = self.bot.audio.player_manager.get(guild.id)
            using = player and (player.queue or any(song not in (None, track) for song in (player.current, player._next)))
            if voice.visiting and guild.voice_client is voice and not using:
                await voice.disconnect(force=True)


def add_intros(bot, locks, backend, sweep, path):
    intros = bot.music_intros = Intros(bot, locks, backend, sweep, path)
    bot.add_listener(intros.joined, "on_voice_state_update")

    async def switch(ctx, mode):
        if mode not in {"on", "off"}:
            raise UsageError(f"Use `{ctx.clean_prefix}intro server on` or `{ctx.clean_prefix}intro server off`.")
        if not has_permission(ctx.author, "manage_guild"):
            raise commands.MissingPermissions(["manage_guild"])
        await asyncio.to_thread(bot.community.change, ctx.guild.id, music_intros=mode == "on" or None)
        await ctx.send(f"✅ Intros are on. Members choose theirs with `{ctx.clean_prefix}intro <song>`."
                       if mode == "on" else "✅ Intros are off in this server.")

    @bot.command(help="Choose a song to play briefly when you join voice: intro <song> at 1:05. Use off to remove it.")
    @commands.guild_only()
    @commands.cooldown(3, 10, commands.BucketType.member)
    async def intro(ctx, *, song: str = ""):
        words, prefix = song.casefold().split(), ctx.clean_prefix
        if len(words) == 2 and words[0] == "server":
            return await switch(ctx, words[1])
        if not bot.community.enabled(ctx.guild.id, "music"):
            raise UsageError("Music is turned off in this server. An administrator can turn it on with `.modules music on`.")
        note = "" if intros.allowed(ctx.guild) else f"\n-# Intros are off here. Staff can use `{prefix}intro server on`."
        if not words:
            mine = await intros.saved(ctx.author.id)
            await ctx.send((f"Your intro is **{safe(mine[1], 100)}** from {clock(mine[2])}.\n-# `{prefix}intro off` removes it."
                            if mine else f"You haven't chosen an intro. Try `{prefix}intro Song by Artist at 1:05`.") + note)
            return
        if words in (["off"], ["remove"]):
            await intros.save(ctx.author.id, None)
            await ctx.send("✅ Your intro is gone.")
            return
        query, start = intro_request(song)
        found = await select_track(await backend(), query, catalogue=getattr(bot, "lastfm_service", None))
        if isinstance(found, list):
            extra = {"heading": found.heading} if isinstance(found, SearchSuggestions) else {}
            found = await choose_recording(ctx, list(found), getattr(found, "description", None), **extra)
            if found is None:
                return
        item = packed(found)
        if item is None or getattr(found, "is_stream", False):
            raise UsageError("That can't be an intro. Choose an ordinary song.")
        if start and start + INTRO_LENGTH > found.duration:
            raise UsageError(f"That song is only {clock(found.duration)} long. Start a bit earlier.")
        await intros.save(ctx.author.id, [*item, start])
        await ctx.send(f"✅ **{safe(item[1], 100)}** plays from {clock(start)} for {INTRO_LENGTH // 1000} seconds "
                       f"when you join voice.{note}")
