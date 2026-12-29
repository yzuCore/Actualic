import asyncio

import aiohttp
import discord
from discord.ext import commands

from community.lyrics import LEAD
from community.track_matching import split_request
from core import theme
from core.command_ui import OwnedView, UsageError, card, safe

STEP = 3
AFTER = 8


class LyricsView(OwnedView):
    def __init__(self, ctx, song, lyrics, *, line=None, colour=theme.MUSIC, cover=None, finished=None):
        super().__init__(ctx)
        self.timeout = 900
        self.song, self.lyrics, self.colour, self.cover = song, lyrics, colour, cover
        self.line = line if line is not None else next((n for n, text in enumerate(lyrics.lines) if text), 0)
        self.started = None
        self.task = None
        self.finished = finished
        if not lyrics.timed:
            self.remove_item(self.now)

    def position(self):
        return (asyncio.get_running_loop().time() - self.started) * 1000

    def embed(self, ended=False):
        title, artist = self.song
        text = f"**{safe(title, 140)}** · {safe(artist, 80)}\n\n{self.lyrics.excerpt(self.line)}"
        if not self.lyrics.timed:
            text += "\n\n-# Nobody has timed this song yet, so it can't follow along."
        elif self.started is None and not ended:
            text += "\n\n-# Press **Now** when you hear the big line."
        embed = card(None, text, colour=self.colour)
        if self.cover:
            embed.set_thumbnail(url=self.cover)
        return embed

    def follow_from(self, line):
        self.line = max(0, min(line, len(self.lyrics.lines) - 1))
        self.started = asyncio.get_running_loop().time() - self.lyrics.times[self.line] / 1000
        self.halt()
        self.task = asyncio.create_task(self.follow())
        self.now.label, self.now.style = "Pause", discord.ButtonStyle.secondary

    def halt(self):
        if self.task is not None:
            self.task.cancel()
            self.task = None

    async def follow(self):
        try:
            while True:
                position = self.position()
                if self.line >= len(self.lyrics.lines) - 1:
                    await asyncio.sleep(AFTER)
                    await self.end()
                    return
                await asyncio.sleep(self.lyrics.wait(position + LEAD))
                line = self.lyrics.at(self.position() + LEAD)
                if line != self.line:
                    self.line = line
                    await self.message.edit(embed=self.embed())
        except discord.HTTPException:
            self.stop()

    async def end(self):
        self.started = None
        self.stop()
        if self.finished:
            self.finished(self)
        try:
            await self.message.edit(embed=self.embed(ended=True), view=None)
        except discord.HTTPException:
            pass

    async def on_timeout(self):
        self.halt()
        await self.end()

    async def move(self, interaction, direction):
        if self.started is None:
            self.line = max(0, min(self.line + direction * STEP, len(self.lyrics.lines) - 1))
        else:
            self.follow_from(self.line + direction)
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back(self, interaction, button):
        await self.move(interaction, -1)

    @discord.ui.button(label="Now", style=discord.ButtonStyle.primary)
    async def now(self, interaction, button):
        if self.started is None:
            self.follow_from(self.line)
        else:
            self.halt()
            self.started = None
            button.label, button.style = "Now", discord.ButtonStyle.primary
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Forward", style=discord.ButtonStyle.secondary)
    async def forward(self, interaction, button):
        await self.move(interaction, 1)


async def listening_to(bot, ctx):
    record = bot.now_playing.users().get(str(ctx.author.id))
    prefix = ctx.clean_prefix
    if not record or not record.get("verified"):
        raise UsageError(f"Link your Last.fm with `{prefix}fmlogin` first, or name a song: `{prefix}lyrics title by artist`.")
    try:
        track = await bot.now_playing.current(record["lastfm_username"], include_recent=True)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        raise UsageError("Last.fm isn't responding right now. Try again in a minute.") from None
    if track is None:
        raise UsageError(f"Your Last.fm has no songs yet. Name one instead: `{prefix}lyrics title by artist`.")
    return track


async def song_length(bot, title, artist):
    try:
        body = await bot.lastfm_service.request("track.getInfo", artist=artist, track=title, autocorrect=1)
        return int(body["track"]["duration"]) / 1000 or None
    except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
        return None


def install_lyrics(bot):
    views = {}

    def finished(view):
        if views.get(view.ctx.author.id) is view:
            del views[view.ctx.author.id]

    async def search(title, artist):
        return await bot.lyrics.find(title, artist, await song_length(bot, title, artist))

    @bot.command(help="Follow the words of the song on your Last.fm, a few lines at a time.")
    @commands.cooldown(3, 10, commands.BucketType.user)
    async def lyrics(ctx, *, text: str = ""):
        text = text.strip()[:200]
        title, artist = split_request(text)
        found = await search(title, artist) if artist else None
        cover, colour, line = None, theme.MUSIC, None
        if found is None:
            track = await listening_to(bot, ctx)
            title, artist, cover = track["song"], track["artist"], track["cover"]
            found = await search(title, artist)
            if found is not None and text:
                line = found.search(text)
                if line is None:
                    raise UsageError(f"**{safe(title, 100)}** doesn't have that line. For another song, "
                                     f"use `{ctx.clean_prefix}lyrics title by artist`.")
            colour = await bot.now_playing.features.track_colour(ctx.author.id, track) or theme.MUSIC
        if found is None:
            raise UsageError(f"No lyrics found for **{safe(title, 100)}** by {safe(artist, 80)}.")
        if found.instrumental:
            raise UsageError(f"**{safe(title, 100)}** is instrumental, so there's nothing to sing.")
        view = LyricsView(ctx, (title, artist), found, line=line, colour=colour, cover=cover, finished=finished)
        if (previous := views.pop(ctx.author.id, None)) is not None:
            previous.halt()
            await previous.end()
        views[ctx.author.id] = view
        view.message = await ctx.send(embed=view.embed(), view=view)
