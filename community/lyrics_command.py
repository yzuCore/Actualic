import asyncio
from types import SimpleNamespace

import aiohttp
import discord
from discord.ext import commands

from community.lyrics import Lyrics
from community.lyrics_sync import Follower
from community.song_bars import SongBars
from community.song_clock import FAILED, Playing, look, on_profile, place, same_song, song_length
from community.music_ui import covers, website_link
from community.stats_fm import LinkPanel
from community.track_matching import split_request
from core import application_emojis as icons, theme
from core.command_ui import OwnedView, PagesView, UsageError, card, safe
from lastfm.artwork import trusted_artwork

PAGE = 3000
FOLLOWING = 1800
sharing = commands.CooldownMapping.from_cooldown(2, 60, lambda i: (i.channel_id, i.user.id))


async def has_stats_fm(bot, user_id):
    service = getattr(bot, "stats_fm", None)
    return service is not None and await service.linked(user_id) is not None


async def look_now(bot, user_id, title, artist):
    try:
        sight = await look(bot, user_id)
    except FAILED:
        return None
    return sight if sight is not None and same_song(sight.current, title, artist) else None


def note(button):
    button.emoji = icons.icon("music_lyrics")
    return button


def song_pages(song, lyrics, colour):
    pages, lines, size = [], [], 0
    for text in lyrics.lines:
        text = safe(text.strip(), 300) if text.strip() else ""
        if not text and (not lines or not lines[-1]):
            continue
        if size + len(text) > PAGE or (not text and size > PAGE * 0.8):
            pages.append(lines)
            lines, size = [], 0
        lines.append(text)
        size += len(text) + 1
    pages.append(lines)
    title = f"**{safe(song[0], 140)}** · {safe(song[1], 80)}"
    cards = []
    for page in filter(any, pages):
        cards.append(card(None, f"{title}\n\n" + "\n".join(page).strip(), colour=colour))
        cards[-1].set_footer(text="Lyrics from LRCLIB")
    return cards


class WholeSong(PagesView):
    def __init__(self, user, pages, *, private=True):
        super().__init__(SimpleNamespace(author=user), pages)
        self.timeout = 600
        if len(pages) == 1:
            self.remove_item(self.previous)
            self.remove_item(self.next)
        if not private:
            self.remove_item(self.share)

    def embed(self):
        return super().embed() if len(self.pages) > 1 else self.pages[0]

    @discord.ui.button(label="Show everyone", style=discord.ButtonStyle.primary)
    async def share(self, interaction, button):
        allowed = interaction.permissions
        thread = isinstance(interaction.channel, discord.Thread)
        if interaction.guild_id and not (allowed.send_messages_in_threads if thread else allowed.send_messages):
            await interaction.response.send_message("You can't send messages in this channel.", ephemeral=True)
            return
        if retry := sharing.get_bucket(interaction).update_rate_limit():
            await interaction.response.send_message(f"Try again in {max(1, round(retry))} seconds.", ephemeral=True)
            return
        self.remove_item(button)
        await interaction.response.edit_message(embed=self.embed(), view=self)
        public = WholeSong(interaction.user, self.pages, private=False)
        shown = {"view": public} if public.children else {}
        public.message = await interaction.followup.send(
            embed=public.embed(), ephemeral=False, wait=True, allowed_mentions=discord.AllowedMentions.none(), **shown)


async def show_whole_song(interaction, song, lyrics, colour, why=None):
    pages = song_pages(song, lyrics, colour) if lyrics is not None else []
    if not pages:
        reason = "is instrumental" if lyrics is not None and lyrics.instrumental else "has no lyrics I can find"
        await interaction.followup.send(f"**{safe(song[0], 100)}** {reason}.", ephemeral=True)
        return
    view = WholeSong(interaction.user, pages)
    said = {"content": why} if why else {}
    view.message = await interaction.followup.send(embed=view.embed(), view=view, ephemeral=True, wait=True, **said)


class LyricsView(OwnedView):
    def __init__(self, ctx, song, lyrics, *, line=None, colour=theme.MUSIC, cover=None, profile=None,
                 watch=None, seconds=None, linked=False, following=None, finished=None):
        super().__init__(ctx)
        self.timeout = FOLLOWING if profile or watch else 900
        self.song, self.lyrics, self.colour, self.cover = song, lyrics, colour, cover
        self.words = Follower(self, lyrics, profile=profile, watch=watch, song=song, seconds=seconds, line=line,
                              linked=linked)
        self.following, self.finished = following, finished
        note(self.everything)
        self.set_buttons()

    def set_buttons(self):
        self.clear_items()
        for button in (*self.words.buttons(), self.everything):
            self.add_item(button)

    def embed(self, ended=False):
        title, artist = self.song
        link = self.on_website()
        embed = card(None, f"**{safe(title, 140)}** · {safe(artist, 80)}\n\n{self.words.text(ended)}"
                     + (f"\n-# {link}" if link else ""), colour=self.colour)
        if self.cover:
            embed.set_thumbnail(url=self.cover)
        return embed

    def on_website(self):
        guild, audio = getattr(self.ctx, "guild", None), getattr(getattr(self.ctx, "bot", None), "audio", None)
        player = audio.player_manager.get(guild.id) if guild and audio else None
        track = player.current if player and player.is_connected else None
        if track is None or not same_song(Playing(track.title, track.author or "", 0), *self.song):
            return None
        return website_link(guild.id)

    async def draw(self, interaction=None):
        self.set_buttons()
        if interaction is not None:
            await interaction.response.edit_message(embed=self.embed(), view=self)
        elif self.message is not None:
            await self.message.edit(embed=self.embed(), view=self)

    async def changed(self, playing, exact=True):
        self.words.halt()
        watch = self.words.watch
        if watch is not None:
            playing = playing._replace(seconds=playing.seconds or await song_length(self.ctx.bot, playing.title, playing.artist))
        lyrics, colour, cover = await self.following(playing)
        if self.is_finished():
            return
        self.colour = colour
        self.song, self.cover = (playing.title, playing.artist), cover
        self.lyrics = lyrics if lyrics is not None and lyrics.timed else Lyrics()
        self.words = Follower(self, self.lyrics, profile=self.words.profile, watch=watch, song=self.song,
                              seconds=playing.seconds, linked=self.words.linked)
        if watch is None or (self.lyrics.timed and playing.began):
            self.words.begin(playing.began, estimated=not exact)
        self.set_buttons()
        try:
            await self.message.edit(embed=self.embed(), view=self)
        except discord.HTTPException:
            await self.closed()

    async def closed(self):
        self.words.finish()
        self.stop()
        if self.finished:
            self.finished(self)
        try:
            await self.message.edit(embed=self.embed(ended=True), view=None)
        except discord.HTTPException:
            pass

    async def on_timeout(self):
        await self.closed()

    @discord.ui.button(label="All lyrics", style=discord.ButtonStyle.secondary)
    async def everything(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await show_whole_song(interaction, self.song, self.lyrics, self.colour)


class CardLyrics:
    LIMIT = 840

    def __init__(self, view, bot, user_id, artist, title):
        self.view, self.bot, self.user_id, self.song = view, bot, user_id, (title, artist)
        self.words = self.original = self.press = None

    async def toggle(self, interaction):
        if self.words is not None:
            await self.close(interaction)
            return
        await interaction.response.defer()
        title, artist = self.song

        def profile():
            return on_profile(self.bot, self.user_id, interaction.guild)

        playing = profile()
        live = playing is not None and same_song(playing, title, artist)
        sight = None if live else await look_now(self.bot, self.user_id, title, artist)
        reading = sight.reading if sight else None
        known = playing if live else reading
        seconds = (known.seconds if known else None) or await song_length(self.bot, title, artist)
        lyrics = await self.bot.lyrics.find(title, artist, seconds)
        if lyrics is None or lyrics.instrumental:
            why = "is instrumental" if lyrics is not None else "has no lyrics I can find"
            await interaction.followup.send(f"**{safe(title, 100)}** {why}.", ephemeral=True)
            return

        began, exact = (playing.began, True) if live else (None, False)
        linked = not live and await has_stats_fm(self.bot, self.user_id)
        if sight is not None:
            began, exact = place(sight, seconds)
        opened = getattr(self.bot, "lyric_cards", {}).get(self.user_id)
        if not exact and opened is not None and same_song(Playing(*opened.song, 0), title, artist):
            began = opened.words.started or began
        if self.words is not None:
            return
        colour = interaction.message.embeds[0].colour
        if lyrics.timed and began is None and not linked:
            async def everything(press):
                await press.response.defer(ephemeral=True, thinking=True)
                await show_whole_song(press, self.song, lyrics, colour)

            panel = LinkPanel(SimpleNamespace(author=interaction.user), self.bot.stats_fm, False,
                              without=("All lyrics", everything), then="Press **Lyrics** again, and the words will keep time.")
            panel.message = await interaction.followup.send(embed=panel.embed(), view=panel, ephemeral=True, wait=True)
            return
        if not lyrics.timed or (began is None and sight is None):
            why = "You don't seem to be playing this song any more, so here are all the words." if lyrics.timed else None
            await show_whole_song(interaction, self.song, lyrics, colour, why)
            return
        self.original, self.press = getattr(self.view, "plain", None) or interaction.message.embeds[0], interaction
        self.words = Follower(self, lyrics, profile=profile if live else None, watch=lambda: look(self.bot, self.user_id),
                              song=self.song, seconds=seconds, controls=False, linked=linked)
        self.view.timeout = self.LIMIT
        if began is not None:
            self.words.begin(began, estimated=not exact)
        self.words.paused = reading is not None and not reading.playing
        await self.draw()

    def embed(self):
        embed = self.original.copy()
        embed.description = f"{embed.description or ''}\n\n{self.words.text()}"[:4096]
        return embed

    async def draw(self, interaction=None):
        if interaction is not None:
            self.press = interaction
            await interaction.response.edit_message(embed=self.embed(), view=self.view)
        elif self.words is not None:
            await self.press.edit_original_response(embed=self.embed(), view=self.view)

    async def changed(self, playing, exact=True):
        await self.close()

    async def closed(self):
        await self.close()

    async def close(self, interaction=None):
        words, self.words = self.words, None
        if words is None:
            return
        words.finish()
        try:
            if interaction is not None:
                await interaction.response.edit_message(embed=self.original, view=self.view)
            else:
                await self.press.edit_original_response(embed=self.original, view=self.view)
        except discord.HTTPException:
            pass


async def listening_to(bot, ctx):
    record = bot.now_playing.users().get(str(ctx.author.id))
    prefix = ctx.clean_prefix
    if not record or not record.get("verified"):
        if not await has_stats_fm(bot, ctx.author.id):
            return None
        try:
            sight = await look(bot, ctx.author.id)
        except FAILED:
            raise UsageError("stats.fm isn't responding right now. Try again in a minute.") from None
        if sight is None:
            raise UsageError(f"stats.fm doesn't show anything playing. Play a song, or name one: `{prefix}lyrics title by artist`.")
        return {"song": sight.current.title, "artist": sight.current.artist, "cover": sight.current.cover, "now_playing": True}
    try:
        track = await bot.now_playing.current(record["lastfm_username"], include_recent=True)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        raise UsageError("Last.fm isn't responding right now. Try again in a minute.") from None
    if track is None:
        raise UsageError(f"Your Last.fm has no songs yet. Name one instead: `{prefix}lyrics title by artist`.")
    return track


def install_lyrics(bot):
    views = bot.lyric_cards = {}
    bot.song_bars = SongBars(bot)

    def finished(view):
        if views.get(view.ctx.author.id) is view:
            del views[view.ctx.author.id]

    async def look_up(playing):
        async def sharpest():
            return (await covers.best([playing.cover]))[0] if trusted_artwork(playing.cover) else None

        found, colour, cover = await asyncio.gather(
            bot.lyrics.find(playing.title, playing.artist, playing.seconds), covers.get(playing.cover), sharpest())
        return found, theme.MUSIC if colour is None else colour, cover or playing.cover

    @bot.command(help="Follow the words of the song you're listening to.")
    @commands.cooldown(3, 10, commands.BucketType.user)
    async def lyrics(ctx, *, text: str = ""):
        text = text.strip()[:200]

        def profile():
            return on_profile(bot, ctx.author.id, ctx.guild)

        playing = profile()
        title, artist = split_request(text)
        seconds = await song_length(bot, title, artist) if artist else None
        found = await bot.lyrics.find(title, artist, seconds) if artist else None
        cover, colour, line, began, watch, reading, exact, linked = None, theme.MUSIC, None, None, None, None, False, False
        if found is None:
            if playing is not None:
                title, artist, seconds = playing.title, playing.artist, playing.seconds
                found, colour, cover = await look_up(playing)
            else:
                track = await listening_to(bot, ctx)
                if track is None:
                    panel = LinkPanel(ctx, bot.stats_fm, False)
                    panel.message = await ctx.send(embed=panel.embed(), view=panel, as_written=True)
                    return
                title, artist = track["song"], track["artist"]
                sight = await look_now(bot, ctx.author.id, title, artist) if track.get("now_playing") else None
                reading = sight.reading if sight else None
                seconds = (reading.seconds if reading else None) or await song_length(bot, title, artist)
                found = await bot.lyrics.find(title, artist, seconds)
                colour = await bot.now_playing.features.track_colour(ctx.author.id, track) or theme.MUSIC
                cover = track["cover"]
                if track.get("now_playing"):
                    linked = await has_stats_fm(bot, ctx.author.id)
                    watch = lambda: look(bot, ctx.author.id)
                if sight is not None and found is not None and found.timed and not text:
                    began, exact = place(sight, seconds)
            if found is not None and text and (line := found.search(text)) is None:
                raise UsageError(f"**{safe(title, 100)}** doesn't have that line. For another song, "
                                 f"use `{ctx.clean_prefix}lyrics title by artist`.")
        if found is None:
            raise UsageError(f"No lyrics found for **{safe(title, 100)}** by {safe(artist, 80)}.")
        if found.instrumental:
            raise UsageError(f"**{safe(title, 100)}** is instrumental, so there's nothing to sing.")
        live = playing is not None and found.timed and same_song(playing, title, artist)

        async def opened():
            view = LyricsView(ctx, (title, artist), found, line=line, colour=colour, cover=cover,
                              profile=profile if live else None, watch=watch, seconds=seconds, linked=linked,
                              following=look_up, finished=finished)
            if (previous := views.pop(ctx.author.id, None)) is not None:
                await previous.closed()
            views[ctx.author.id] = view
            if live or began is not None:
                view.words.begin(playing.began if live else began, estimated=not (live or exact))
                view.set_buttons()
            view.words.paused = reading is not None and not reading.playing
            return view

        if watch is not None and found.timed and began is None and line is None and not linked:
            async def without(press):
                panel.stop()
                view = await opened()
                view.message = press.message
                await press.response.edit_message(embed=view.embed(), view=view)

            panel = LinkPanel(ctx, bot.stats_fm, False, without=("Continue without it", without))
            panel.message = await ctx.send(embed=panel.embed(), view=panel, as_written=True)
            return
        view = await opened()
        view.message = await ctx.send(embed=view.embed(), view=view, as_written=True)
