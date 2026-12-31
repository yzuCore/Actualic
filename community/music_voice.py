import asyncio
import time
from logging import getLogger

import aiohttp
import discord

from community.music_library import playable_track
from community import youtube_music as youtube
from core.command_input import ServiceError
from core.command_ui import UsageError


class Voice(discord.VoiceProtocol):
    def __init__(self, client, channel):
        super().__init__(client, channel)
        self.connected = asyncio.Event()
        self.server = False
        self.state = False
        self.failed = asyncio.Event()
        self.inactive = None
        self.visiting = False

    async def connect(self, *, timeout, reconnect, self_deaf=False, self_mute=False):
        guild = self.channel.guild
        try:
            if getattr(getattr(guild, "me", None), "voice", None):
                await guild.change_voice_state(channel=None)
            await guild.change_voice_state(
                channel=self.channel, self_deaf=True, self_mute=False
            )
            waits = [asyncio.create_task(event.wait()) for event in (self.connected, self.failed)]
            try:
                await asyncio.wait(waits, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for wait in waits:
                    wait.cancel()
            if self.failed.is_set() or not self.connected.is_set():
                raise TimeoutError("Voice didn't connect")
        except (Exception, asyncio.CancelledError):
            await self.disconnect(force=True)
            raise

    async def on_voice_server_update(self, data):
        if not data.get("endpoint"):
            self.server = False
            self.connected.clear()
        try:
            await self.client.audio.voice_update_handler(
                {"t": "VOICE_SERVER_UPDATE", "d": data}
            )
        except Exception:
            self.failed.set()
            raise
        self.server = bool(data.get("endpoint"))
        if self.server and self.state:
            self.connected.set()

    async def on_voice_state_update(self, data):
        if not data.get("channel_id"):
            if not self.state and not self.connected.is_set():
                return
            from lavalink.errors import ClientError, RequestError

            self.state = self.server = False
            self.connected.clear()
            try:
                await self.client.audio.voice_update_handler({"t": "VOICE_STATE_UPDATE", "d": data})
            except (ClientError, RequestError, aiohttp.ClientError, TimeoutError):
                getLogger("community.music").warning("Lavalink unavailable during a Discord voice leave")
            finally:
                await self.release()
            return

        await self.client.audio.voice_update_handler(
            {"t": "VOICE_STATE_UPDATE", "d": data}
        )
        channel = self.channel.guild.get_channel(int(data["channel_id"]))
        if channel:
            moved = channel.id != self.channel.id
            self.channel = channel
            if moved and (status := getattr(self.client, "music_status", None)):
                status.refresh(channel.guild.id)
        self.state = True
        if self.server:
            self.connected.set()

    async def release(self):
        if self.channel.guild.voice_client is not self:
            return
        from lavalink.errors import ClientError, RequestError

        self.cleanup()
        self.failed.set()
        status = getattr(self.client, "music_status", None)
        if status and self.channel.guild.id in status.shown:
            status.refresh(self.channel.guild.id)
        try:
            await self.client.audio.player_manager.destroy(self.channel.guild.id)
        except (ClientError, RequestError, aiohttp.ClientError, TimeoutError):
            getLogger("community.music").warning("Disconnected from Discord; Lavalink cleanup unavailable")

    async def disconnect(self, *, force=False):
        if self.channel.guild.voice_client is not self:
            return
        try:
            if status := getattr(self.client, "music_status", None):
                await status.leaving(self.channel.guild.id)
            await self.channel.guild.change_voice_state(channel=None)
        finally:
            await self.release()


async def soundcloud_backup(track):
    backup = track.extra.pop("backup", None)
    if backup is None:
        return []
    try:
        async with asyncio.timeout(6):
            return list(await backup())
    except (UsageError, ServiceError, TimeoutError):
        return []


def search_player_type(lavalink):
    from lavalink.errors import ClientError, RequestError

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
                self._voice_state["channelId"] = str(channel)
                await self._dispatch_voice_update()

        async def play(self, track=None, *args, **kwargs):
            if track is not None and not playable_track(track):
                raise UsageError(f"Actualic can only play songs from {youtube.places()}.")
            self.queue[:] = [entry for entry in self.queue if playable_track(entry)]
            if (getattr(self.current, "extra", None) or {}).get("intro"):
                self.current = None
            if self.current is not None and not playable_track(self.current):
                self.current = None
            return await super().play(track, *args, **kwargs)

        async def play_track(self, track, *args, **kwargs):
            if not playable_track(track):
                raise UsageError(f"Actualic can only play songs from {youtube.places()}.")
            return await super().play_track(track, *args, **kwargs)

        async def change_node(self, node):
            if self.client.player_manager.get(self.guild_id) is not self:
                return
            waiting, self._next = self._next, None
            try:
                await super().change_node(node)
                if self.current is None and (waiting or self.queue):
                    await self.play(waiting)
            except (ClientError, RequestError, aiohttp.ClientError, TimeoutError, UsageError):
                self.store("last_problem", "The music server restarted and this track couldn't carry on.")
                getLogger("community.music").warning("A player could not be restored after the music server restarted")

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
                self._last_update = int(time.monotonic() * 1000)
            failed_load = (
                isinstance(event, lavalink.events.TrackEndEvent)
                and (
                    event.reason.value == "loadFailed"
                    or (event.reason.value == "finished" and event.track is not None
                        and event.track.extra.pop("playback_exception", False))
                )
            )
            failed = failed_load or isinstance(event, lavalink.events.TrackStuckEvent)
            if youtube.from_youtube(event.track):
                if failed:
                    youtube.health.failed()
                elif isinstance(event, lavalink.events.TrackEndEvent) and event.reason.value == "finished":
                    youtube.health.worked()
            if failed and event.track:
                self.current = None
                alternatives = [
                    track
                    for track in event.track.extra.pop("alternatives", [])
                    if playable_track(track)
                ]
                if not alternatives and "backup" in event.track.extra:
                    alternatives = await soundcloud_backup(event.track)
                    if self.current or self._next or self.client.player_manager.get(self.guild_id) is not self:
                        return
                if alternatives:
                    next_track = alternatives.pop(0)
                    next_track.requester = event.track.requester
                    next_track.extra["alternatives"] = alternatives
                    if "radio" in event.track.extra:
                        next_track.extra["radio"] = event.track.extra["radio"]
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
