import asyncio
import logging
from collections import Counter, deque

import aiohttp
import discord
from discord.ext import commands

from community import youtube_music as youtube
from community.music_library import MAX_TRACKS, packed, playlist_name, private_send, save_queue
from community.lyrics_command import WholeSong, no_words, song_pages
from community.music_ui import PlaybackControls, cover_colour
from community.player_controls import PlaybackStartError, signal_player, skip_track
from community.radio_picks import Finder, Picker, last_played, load_taste
from core import application_emojis as icons, theme
from core.access import require
from core.command_input import ServiceError
from core.command_ui import UsageError, card, field, safe
from database.storage import get_record, update_record
from lastfm.lastfm_client import LastFmError

log = logging.getLogger(__name__)
AHEAD = 2
TRIES = 20
NEVER = 300
MODES = {
    "": "mix", "on": "mix", "mix": "mix", "start": "mix",
    "favourites": "favourites", "favorites": "favourites", "favs": "favourites",
    "new": "new", "discover": "new", "group": "group",
}
ABOUT = {
    "mix": "Mostly songs you already play, with something new now and then.",
    "favourites": "Only songs you've played before.",
    "new": "Only songs you probably haven't heard.",
    "group": "Songs for everyone here. Press **Add my taste** to join in.",
}


def picked(track):
    extra = getattr(track, "extra", None)
    return extra.get("radio") if isinstance(extra, dict) else None


def before_radio(queue):
    return next((index for index, track in enumerate(queue) if picked(track)), None)


def in_turns(queue, playing):
    had = Counter() if playing is None or picked(playing) else Counter([playing.requester])
    turns = []
    for track in queue[:before_radio(queue)]:
        turns.append((track, had[track.requester]))
        had[track.requester] += 1
    return turns, had


def queue_place(player, user, fair):
    if fair is not True:
        return before_radio(player.queue)
    turns, had = in_turns(player.queue, player._next or player.current)
    return next((index for index, (_, turn) in enumerate(turns) if turn > had[user]), len(turns))


def take_turns(player):
    turns, _ = in_turns(player.queue, player._next or player.current)
    player.queue[:len(turns)] = [track for track, _ in sorted(turns, key=lambda row: row[1])]


def never_play(path, user, song):
    def change(current):
        current = current or {}
        rows = [row for row in current.get("radio_never", []) if row[0] != song.key]
        current["radio_never"] = [*rows, [song.key, f"{song.title[:100]} · {song.artist[:80]}"]][-NEVER:]
        return current

    update_record(path, user, change)


class Session:
    def __init__(self, guild, room, starter, picker):
        self.guild, self.room, self.starter, self.picker = guild, room, starter, picker
        self.player = self.task = None
        self.played = deque(maxlen=MAX_TRACKS)


class RadioControls(PlaybackControls):
    def __init__(self, ctx, apply, radio, group):
        self.radio, self.group = radio, group
        super().__init__(ctx, apply)
        self.love.emoji = icons.icon("lastfm_loved")
        self.never.emoji = icons.icon("voice_block")
        self.join.emoji = icons.icon("lastfm_brand")

    def buttons(self, loop, shuffle, several, lyrics):
        return [self.filter, self.pause, self.skip, self.words, self.love, self.never] + ([self.join] if self.group else [])

    async def answer(self, interaction, action):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            retry = self.radio.presses.get_bucket(interaction).update_rate_limit()
            if retry:
                raise UsageError(f"Try again in {max(1, round(retry))} seconds.")
            reply = await action(interaction.guild, interaction.user, self.displayed_track)
        except (UsageError, ServiceError, LastFmError) as error:
            reply = str(error)
        await interaction.followup.send(reply, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Love", style=discord.ButtonStyle.secondary)
    async def love(self, interaction, button):
        await self.answer(interaction, self.radio.love)

    @discord.ui.button(label="Never play this", style=discord.ButtonStyle.secondary)
    async def never(self, interaction, button):
        await self.answer(interaction, self.radio.never)

    @discord.ui.button(label="Add my taste", style=discord.ButtonStyle.success, row=2)
    async def join(self, interaction, button):
        await self.answer(interaction, self.radio.join)


class Radio:
    def __init__(self, bot, *, locks, backend, run_music, validate_voice, require_dj, library):
        self.bot, self.locks, self.backend, self.run_music = bot, locks, backend, run_music
        self.validate_voice, self.require_dj, self.library = validate_voice, require_dj, library
        self.sessions = {}
        self.finder = Finder()
        self.presses = commands.CooldownMapping.from_cooldown(4, 10, lambda i: (i.guild_id, i.user.id))

    def player(self, guild_id):
        audio = vars(self.bot).get("audio")
        return audio.player_manager.get(guild_id) if audio else None

    def live(self, session):
        guard = getattr(self.bot, "feature_state", None)
        return (self.sessions.get(session.guild.id) is session
                and session.player is not None and self.player(session.guild.id) is session.player
                and self.bot.community.enabled(session.guild.id, "music")
                and not (guard and guard.data.get("maintenance")))

    def prune(self):
        for guild_id, session in list(self.sessions.items()):
            if session.player is not None and self.player(guild_id) is not session.player:
                self.close(session)

    def session(self, guild):
        self.prune()
        return self.sessions.get(guild.id)

    def close(self, session):
        if self.sessions.get(session.guild.id) is session:
            self.sessions.pop(session.guild.id)
        if session.task and session.task is not asyncio.current_task():
            session.task.cancel()
        if session.player is not None:
            self.clear_upcoming(session)
            session.player.store("radio", None)

    @staticmethod
    def clear_upcoming(session):
        session.player.queue[:] = [track for track in session.player.queue if not picked(track)]

    def view(self, ctx, apply, track):
        session = self.session(ctx.guild)
        if session is None or not (picked(track) or session.player):
            return PlaybackControls(ctx, apply)
        return RadioControls(ctx, apply, self, session.picker.mode == "group")

    def listeners(self, session):
        here = {member.id for member in getattr(getattr(session.guild.voice_client, "channel", None), "members", ())}
        users = list(session.picker.tastes)
        return [user for user in users if user in here] or users

    async def find_next(self, session):
        choice = await session.picker.next(self.listeners(session))
        if choice is None:
            raise UsageError("Last.fm hasn't got any more songs to suggest. Try `.radio` again later, or another choice.")
        uploads = await self.finder.find(await self.backend(), choice.song, self.bot.lastfm_service)
        if not uploads:
            session.picker.missing.add(choice.song.key)
            return None
        if not choice.new:
            choice = choice._replace(last=await last_played(self.bot.lastfm_service, choice.user, choice.song))
        for track in uploads:
            track.extra["radio"] = choice
        uploads[0].extra["alternatives"] = uploads[1:]
        return uploads[0]

    def refill(self, session):
        if self.live(session) and (session.task is None or session.task.done()):
            session.task = asyncio.create_task(self.fill(session))

    async def fill(self, session):
        try:
            await self.top_up(session)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("The radio couldn't line up a song (%s).", type(error).__name__)
        player = session.player
        if self.live(session) and not (player.current or player._next or player.queue):
            self.close(session)
            signal_player(player)
            try:
                await session.room.send(embed=card(
                    "Radio stopped", f"I couldn't find any more of these songs on {youtube.places()}. Start it again with "
                    "`.radio`, or try `.radio new`.", colour=theme.MUSIC))
            except discord.HTTPException:
                pass

    async def top_up(self, session):
        from lavalink.errors import LavalinkError

        for _ in range(TRIES):
            if not self.live(session) or sum(bool(picked(track)) for track in session.player.queue) >= AHEAD:
                return
            track = await self.find_next(session)
            if track is None:
                continue
            async with self.locks.setdefault(session.guild.id, asyncio.Lock()):
                player = session.player
                if not self.live(session) or len(player.queue) >= 100:
                    return
                player.add(track, requester=picked(track).user)
                if not player.is_playing and player._next is None:
                    try:
                        await player.play()
                    except (LavalinkError, aiohttp.ClientError, TimeoutError):
                        self.finder.forget(picked(track).song)
                        session.picker.missing.add(picked(track).song.key)
                signal_player(player)

    def track_changed(self, event):
        session = self.sessions.get(event.player.guild_id)
        if session is None:
            return
        if session.player is None:
            session.player = event.player
        elif session.player is not event.player:
            self.close(session)
            return
        choice, reason = picked(event.track), getattr(getattr(event, "reason", None), "value", None)
        if choice and reason is None and (item := packed(event.track)):
            session.played.append(item)
        elif choice and reason in {"finished", "replaced", "stopped"}:
            session.picker.heard(choice.song, reason == "finished")
        elif choice and reason == "loadFailed":
            self.finder.forget(choice.song)
            session.picker.missing.add(choice.song.key)
        self.refill(session)

    async def taste(self, user):
        try:
            taste = await load_taste(self.bot.lastfm_service, user)
        except (LastFmError, aiohttp.ClientError, TimeoutError) as error:
            raise UsageError(str(error) or "Last.fm isn't answering. Try again in a minute.") from None
        if not taste.songs:
            raise UsageError("Last.fm has no songs for you yet. Play some music with scrobbling on, then try again.")
        saved = await asyncio.to_thread(get_record, self.library, user) or {}
        return taste, [row[0] for row in saved.get("radio_never", [])]

    def check(self, guild, member):
        if not self.bot.community.enabled(guild.id, "music"):
            raise UsageError("Music is turned off in this server. An administrator can turn it on with `.modules music on`.")
        voice = member.voice.channel if member.voice else None
        if not isinstance(voice, discord.VoiceChannel):
            raise UsageError("Join a voice channel first.")
        self.validate_voice(guild, member, voice)
        self.require_dj(guild, member)
        return voice

    async def start(self, ctx, mode):
        guild, user = ctx.guild, ctx.author.id
        voice = self.check(guild, ctx.author)
        session = self.session(guild)
        if session is not None:
            if session.starter != user:
                raise UsageError(f"The radio is already on. Stop it with `{ctx.clean_prefix}radio off` to start your own.")
            return await self.switch(ctx, session, mode)
        picker = Picker(self.bot.lastfm_service, mode)
        session = Session(guild, ctx.channel, user, picker)
        self.sessions[guild.id] = session
        try:
            async with ctx.typing():
                picker.add(user, *await self.taste(user))
                await self.first_song(ctx, session, voice)
        except BaseException:
            self.close(session)
            raise
        session.player = self.player(guild.id)
        if session.player is None:
            return self.close(session)
        session.player.store("radio", True)
        session.player.store("radio_off", f"{ctx.clean_prefix}radio off")
        signal_player(session.player)
        if session.player.loop:
            session.player.set_loop(0)
        self.refill(session)

    async def first_song(self, ctx, session, voice):
        for _ in range(TRIES):
            track = await self.find_next(session)
            if track is None:
                continue
            try:
                return await self.run_music(ctx, "play", "", ctx.guild, voice, track)
            except PlaybackStartError:
                session.picker.missing.add(picked(track).song.key)
        raise UsageError(f"I couldn't find those songs on {youtube.places()}. Try again, or try `.radio new`.")

    async def switch(self, ctx, session, mode):
        if session.player is None:
            raise UsageError("The radio is still starting. Give it a few seconds.")
        if session.picker.mode != mode:
            session.picker.mode = mode
            self.clear_upcoming(session)
            self.refill(session)
        embed = card(icons.prefix("music_play", "Radio"), ABOUT[mode], colour=theme.MUSIC)
        field(embed, "Buttons", f"`{ctx.clean_prefix}nowplaying` brings them back.", inline=False)
        await ctx.send(embed=embed)

    async def stop(self, guild, member):
        self.check(guild, member)
        session = self.session(guild)
        if session is None:
            raise UsageError("The radio isn't on. Start it with `.radio`.")
        self.close(session)
        return "Radio off. This song and anything you queued will still play."

    def current(self, guild, member, track):
        session, choice = self.session(guild), picked(track)
        if session is None:
            raise UsageError("The radio isn't on any more.")
        here = getattr(guild.voice_client, "channel", None)
        if here is None or not member.voice or member.voice.channel != here:
            raise UsageError("Join the voice channel Actualic is in, then try again.")
        return session, choice

    async def love(self, guild, member, track):
        session, choice = self.current(guild, member, track)
        if choice is None:
            raise UsageError("Someone queued this one. Use `.love artist | track` for it.")
        await self.bot.lastfm_service.love(member.id, choice.song.artist, choice.song.title, True)
        session.picker.heard(choice.song, True)
        return f"Loved **{safe(choice.song.title, 100)}** on your Last.fm."

    async def never(self, guild, member, track):
        session, choice = self.current(guild, member, track)
        if choice is None:
            raise UsageError("Someone queued this one, so there's nothing for the radio to learn.")
        if member.id not in session.picker.tastes:
            raise UsageError("Only people whose taste is in this radio can do that.")
        await asyncio.to_thread(never_play, self.library, member.id, choice.song)
        session.picker.never[member.id].add(choice.song.key)
        reply = f"**{safe(choice.song.title, 100)}** won't come up on your radio again."
        async with self.locks.setdefault(guild.id, asyncio.Lock()):
            if self.live(session) and session.player.current is track:
                try:
                    self.require_dj(guild, member)
                    require(self.bot, guild, member, None, "skip")
                    await skip_track(session.player)
                    signal_player(session.player)
                except UsageError as error:
                    reply += f" {error}"
        return reply

    async def join(self, guild, member, track):
        session, _ = self.current(guild, member, track)
        if session.picker.mode != "group":
            raise UsageError("This radio is for one person. `.radio group` mixes everyone's.")
        if member.id in session.picker.tastes:
            if member.id == session.starter:
                raise UsageError("You started it, so your taste is already in.")
            session.picker.drop(member.id)
            return "Your taste is out of the mix."
        taste, never = await self.taste(member.id)
        if self.sessions.get(guild.id) is not session:
            raise UsageError("The radio isn't on any more.")
        session.picker.add(member.id, taste, never)
        return "Your taste is in the mix for this radio. Press it again to leave."

    async def lyrics(self, ctx):
        if self.session(ctx.guild) is None:
            raise UsageError(f"The radio isn't on. Start it with `{ctx.clean_prefix}radio`.")
        player = self.player(ctx.guild.id)
        track = player.current if player else None
        if track is None:
            raise UsageError("The next song is still loading. Try again in a few seconds.")
        async with ctx.typing():
            found, colour = await asyncio.gather(self.bot.lyrics.for_track(track), cover_colour(track))
        song = track.title, track.author
        pages = song_pages(song, found, colour) if found is not None else []
        if not pages:
            raise UsageError(no_words(song, found))
        view = WholeSong(ctx.author, pages, private=False)
        shown = {"view": view} if view.children else {}
        view.message = await ctx.send(embed=view.embed(), as_written=True, **shown)

    async def save(self, ctx, name):
        session = self.session(ctx.guild)
        if session is None or not session.played:
            raise UsageError("The radio hasn't played anything to save yet.")
        items = list(dict((item[0], item) for item in session.played).values())
        await asyncio.to_thread(save_queue, self.library, ctx.author.id, playlist_name(name), items)
        songs = f"{len(items)} song{'s' * (len(items) != 1)}"
        await ctx.send(f"✅ Saved the last {songs} as a playlist. Play it with `{ctx.clean_prefix}library play {name}`.")

    async def list_never(self, ctx, choice):
        if choice.casefold() == "clear":
            def change(current):
                (current or {}).pop("radio_never", None)
                return current

            await asyncio.to_thread(update_record, self.library, ctx.author.id, change)
            session = self.session(ctx.guild)
            if session and ctx.author.id in session.picker.never:
                session.picker.never[ctx.author.id] = set()
            return await ctx.send("✅ Any song can come up on your radio again.")
        saved = await asyncio.to_thread(get_record, self.library, ctx.author.id) or {}
        rows = [safe(title, 90) for _, title in saved.get("radio_never", [])][::-1]
        more = f"\n-# And {len(rows) - 30} more" if len(rows) > 30 else ""
        await private_send(ctx, card(
            "Songs your radio skips", ("\n".join(rows[:30]) + more) if rows else "None yet.", colour=theme.MUSIC))


def install_radio(bot, **parts):
    radio = bot.radio = Radio(bot, **parts)

    @bot.command(name="radio", help="Music picked from your Last.fm that never runs out: .radio [favourites|new|group|lyrics|off].")
    @commands.guild_only()
    @commands.cooldown(3, 15, commands.BucketType.member)
    async def radio_command(ctx, choice: str = "", *, name: str = ""):
        choice = choice.casefold()
        if choice in {"off", "stop"}:
            await ctx.send(await radio.stop(ctx.guild, ctx.author))
        elif choice == "save":
            if not name:
                raise UsageError(f"Name the playlist, such as `{ctx.clean_prefix}radio save Friday`.")
            await radio.save(ctx, name)
        elif choice == "never":
            await radio.list_never(ctx, name)
        elif choice == "lyrics":
            await radio.lyrics(ctx)
        elif choice in MODES:
            await radio.start(ctx, MODES[choice])
        else:
            raise UsageError("Use `favourites`, `new`, `group`, `lyrics`, `save`, `never` or `off`, or leave it blank for a mix.")

    return radio
