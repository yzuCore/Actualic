import asyncio
import time

import discord

from community.lyrics import edited
from community.lyrics_sync import lead
from community.music_ui import song_bar
from community.song_clock import FAILED, in_browser, look, moved, on_profile, place, same_song, song_length

EVERY = 10
LOOK = 30
LIMIT = 600
LIVE = 40
ROUGH = 10


class CardBar:
    def __init__(self, bot, ctx, message, view, title, artist):
        self.bot, self.user_id, self.guild = bot, ctx.author.id, ctx.guild
        self.message, self.view, self.song = message, view, (title, artist)
        self.plain = message.embeds[0].copy()
        if view is not None:
            view.plain = self.plain
        self.stop = asyncio.Event()
        self.shown = self.exact = False
        self.began = self.seconds = self.held = None
        self.looked = 0

    async def find(self):
        playing = on_profile(self.bot, self.user_id, self.guild)
        if playing is not None:
            self.began, self.seconds, self.exact, self.held = playing.began, playing.seconds or self.seconds, True, None
            return same_song(playing, *self.song)
        heard = in_browser(self.bot, self.user_id)
        if heard is not None and heard.held is not None and same_song(heard, *self.song):
            self.held, self.seconds = heard.held, heard.seconds or self.seconds
            return True
        if time.monotonic() - self.looked < LOOK and self.looked:
            return True
        self.looked = time.monotonic()
        try:
            sight = await look(self.bot, self.user_id)
        except FAILED:
            return self.began is not None
        if sight is None or not same_song(sight.current, *self.song):
            return False
        reading = sight.reading
        if not self.seconds:
            self.seconds = (reading.seconds if reading else None) or await song_length(self.bot, *self.song)
        self.held = reading.taken - reading.between[1] if reading and not reading.playing and reading.between else None
        began, exact = place(sight, self.seconds)
        if began is not None and (exact or not self.exact):
            self.began, self.exact = began, exact
        elif reading and reading.playing and reading.between:
            earliest, latest = reading.between
            if self.began is None or moved(reading, self.began):
                self.began = (earliest + latest) / 2 if latest - earliest <= ROUGH else None
        return self.held is not None or self.began is not None or reading is not None

    async def draw(self):
        position = self.held if self.held is not None else time.time() - self.began if self.began is not None else None
        if position is None or not self.seconds:
            return True
        if position > self.seconds + EVERY:
            return False
        if getattr(getattr(self.view, "lyrics", None), "words", None) is not None:
            return True
        embed = self.plain.copy()
        embed.description = f"{embed.description or ''}\n\n{song_bar(position * 1000 + (lead() if self.held is None else 0), self.seconds * 1000)}"[:4096]
        self.shown = True
        edited(getattr(getattr(self.message, "channel", None), "id", None) or id(self))
        await self.message.edit(embed=embed)
        return True

    async def run(self):
        until = time.monotonic() + LIMIT
        try:
            while time.monotonic() < until and not self.stop.is_set():
                if not await self.find() or not await self.draw():
                    break
                try:
                    await asyncio.wait_for(self.stop.wait(), EVERY)
                except TimeoutError:
                    pass
            if self.shown and getattr(getattr(self.view, "lyrics", None), "words", None) is None:
                await self.message.edit(embed=self.plain)
        except discord.HTTPException:
            pass


class SongBars:
    def __init__(self, bot):
        self.bot, self.cards = bot, {}

    def follow(self, ctx, message, view, title, artist):
        if (older := self.cards.pop(ctx.author.id, None)) is not None:
            older[0].stop.set()
        if len(self.cards) >= LIVE or not getattr(message, "embeds", None):
            return
        card = CardBar(self.bot, ctx, message, view, title, artist)
        task = asyncio.create_task(card.run())
        self.cards[ctx.author.id] = card, task

        def finished(_):
            if self.cards.get(ctx.author.id, (None,))[0] is card:
                del self.cards[ctx.author.id]

        task.add_done_callback(finished)
