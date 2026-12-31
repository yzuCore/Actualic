import asyncio
import logging

import aiohttp
import discord

from community import youtube_music as youtube
from community.music_library import playable_track
from core import application_emojis as icons

log = logging.getLogger(__name__)
SETTLE = 1.5
LEAVING = 2
SENDING = 15
AGAIN = (5, 30, 120)
REFUSED = "Voice channel status refused: %s %s"
OLD = ""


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
        if task.cancelled():
            return
        if task.exception():
            log.warning(REFUSED, type(task.exception()).__name__, 0)
        if guild_id in self.waiting and guild_id not in self.tasks:
            self.refresh(guild_id)

    async def follow(self, guild_id):
        tries = 0
        while guild_id in self.waiting:
            await asyncio.sleep(SETTLE)
            self.waiting.discard(guild_id)
            if await self.update(guild_id) is not False:
                tries = 0
            elif tries < len(AGAIN):
                await self.pause(guild_id, AGAIN[tries])
                tries += 1
                self.waiting.add(guild_id)

    async def pause(self, guild_id, seconds):
        loop = asyncio.get_running_loop()
        until = loop.time() + seconds
        while guild_id not in self.waiting and loop.time() < until:
            await asyncio.sleep(min(1, seconds))

    def channel(self, guild, player):
        voice = guild.voice_client if guild else None
        if voice:
            return voice.channel
        kept = getattr(player, "channel_id", None)
        return guild.get_channel(int(kept)) if guild and kept else None

    async def update(self, guild_id):
        guild = self.bot.get_guild(guild_id)
        player = self.bot.audio.player_manager.get(guild_id)
        channel = self.channel(guild, player)
        shown = self.shown.get(guild_id)
        if shown and (channel is None or shown[0].id != channel.id):
            await self.clear(guild_id)
            shown = None
        if channel is None:
            return
        track = (player._next or player.current) if player else None
        if not playable_track(track) or (getattr(track, "extra", None) or {}).get("intro"):
            await self.clear(guild_id)
            return
        text = status_text(track)
        if shown and shown[1] == text:
            return
        if channel.type is discord.ChannelType.voice and channel.permissions_for(guild.me).set_voice_channel_status:
            entry = self.shown[guild_id] = (channel, text)
            sent = await self.send(channel, text)
            if sent is not True and self.shown.get(guild_id) is entry:
                if shown or sent is False:
                    self.shown[guild_id] = (channel, OLD)
                else:
                    del self.shown[guild_id]
                if sent is None and shown and shown[1] != OLD:
                    await self.send(channel, None)
            return sent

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
            async with asyncio.timeout(SENDING):
                await channel.edit(status=text, reason="The song playing changed")
            return True
        except (discord.DiscordException, aiohttp.ClientError, OSError) as error:
            code = getattr(error, "status", 0)
            log.warning(REFUSED, type(error).__name__, code if type(code) is int else 0)
            return None if type(code) is int and 400 <= code < 500 and code != 429 else False
