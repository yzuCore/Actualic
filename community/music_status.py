import asyncio
import logging

import discord

from community import youtube_music as youtube
from community.music_library import playable_track
from core import application_emojis as icons

log = logging.getLogger(__name__)
SETTLE = 1.5
LEAVING = 2


def status_text(track):
    title = " ".join(str(getattr(track, "title", None) or "Unknown song").split())[:200]
    artist = " ".join(str(getattr(track, "author", None) or "").split())[:100]
    named = not artist or title.casefold().startswith((f"{artist} - ".casefold(), f"{artist} – ".casefold()))
    logo = "app_youtube" if youtube.from_youtube(track) else "app_soundcloud"
    return icons.prefix(logo, title if named else f"{title} · {artist}", limit=500)


class ChannelStatus:
    def __init__(self, bot):
        self.bot = bot
        self.shown = {}
        self.waiting = set()
        self.tasks = {}

    def refresh(self, guild_id):
        self.waiting.add(guild_id)
        if guild_id not in self.tasks:
            task = self.tasks[guild_id] = asyncio.create_task(self.follow(guild_id))
            task.add_done_callback(lambda done: self.finished(guild_id, done))

    def finished(self, guild_id, task):
        if self.tasks.get(guild_id) is task:
            del self.tasks[guild_id]
        if not task.cancelled() and task.exception():
            log.warning("A voice channel status could not be updated (%s).", type(task.exception()).__name__)

    async def follow(self, guild_id):
        while guild_id in self.waiting:
            await asyncio.sleep(SETTLE)
            self.waiting.discard(guild_id)
            await self.update(guild_id)

    async def update(self, guild_id):
        guild = self.bot.get_guild(guild_id)
        voice = guild.voice_client if guild else None
        channel = voice.channel if voice else None
        shown = self.shown.get(guild_id)
        if shown and (channel is None or shown[0].id != channel.id):
            await self.clear(guild_id)
            shown = None
        if channel is None:
            return
        player = self.bot.audio.player_manager.get(guild_id)
        track = (player._next or player.current) if player else None
        if not playable_track(track) or (getattr(track, "extra", None) or {}).get("intro"):
            await self.clear(guild_id)
            return
        text = status_text(track)
        if shown and shown[1] == text:
            return
        if channel.type is discord.ChannelType.voice and channel.permissions_for(guild.me).set_voice_channel_status:
            self.shown[guild_id] = (channel, text)
            await self.send(channel, text)

    async def clear(self, guild_id):
        shown = self.shown.pop(guild_id, None)
        if shown is None:
            return
        channel, guild = shown[0], shown[0].guild
        allowed = channel.permissions_for(guild.me)
        voice = guild.voice_client
        inside = voice is not None and voice.channel.id == channel.id
        if allowed.set_voice_channel_status and (inside or allowed.manage_channels):
            await self.send(channel, None)

    async def leaving(self, guild_id):
        self.waiting.discard(guild_id)
        if task := self.tasks.pop(guild_id, None):
            task.cancel()
        try:
            async with asyncio.timeout(LEAVING):
                await self.clear(guild_id)
        except TimeoutError:
            log.info("Discord was too slow to clear a voice channel status.")

    async def send(self, channel, text):
        try:
            await channel.edit(status=text, reason="The song playing changed")
        except (discord.HTTPException, OSError) as error:
            log.info("A voice channel status was not accepted (%s).", type(error).__name__)
