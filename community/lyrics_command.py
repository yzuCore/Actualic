import asyncio
import time
from types import SimpleNamespace

import aiohttp
import discord
from discord.ext import commands

from community.lyrics import Lyrics
from community.lyrics_sync import Follower, SyncButton, sync_again
from community.song_bars import SongBars
from community.song_clock import FAILED, Playing, look, on_profile, place, same_song, song_length
from community.music_ui import covers, website_link
from community.stats_fm import LinkPanel
from community.track_matching import split_request
from core import application_emojis as icons
from core.command_ui import OwnedView, PagesView, UsageError, artwork_card, safe
from lastfm.artwork import trusted_artwork

LINES = 12
FOLLOWING = 1800
SONGS = 5
HEARD = 30
RECOLOUR = 65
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
    pages, lines = [], []
    for text in lyrics.lines:
        text = safe(text.strip(), 250) if text.strip() else ""
        if not text and (not lines or not lines[-1]):
            continue
        if len(lines) >= LINES or (not text and len(lines) >= LINES * 0.6):
            pages.append(lines)
            lines = []
        if text or lines:
            lines.append(text)
    if pages and sum(map(bool, lines)) <= 2:
        pages[-1] += lines
    else:
        pages.append(lines)
    title = f"**{safe(song[0], 140)}** · {safe(song[1], 80)}"
    cards = []
    for page in filter(any, pages):
        while not page[-1]:
            page.pop()
        cards.append(artwork_card(None, f"{title}\n" + "\n".join(f"> {line or '\u200b'}" for line in page), colour))
        cards[-1].set_footer(text=f"Lyrics from {lyrics.source}")
    return cards


class WholeSong(PagesView):
    def __init__(self, user, pages, *, private=True, source=None):
        super().__init__(SimpleNamespace(author=user), pages)
        self.timeout, self.source = 600, source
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
        shown.update(embed=public.embed(), allowed_mentions=discord.AllowedMentions.none())
        if self.source is not None:
            try:
                public.message = await interaction.channel.send(
                    reference=self.source.to_reference(fail_if_not_exists=False), mention_author=False, **shown)
                return
            except (discord.HTTPException, AttributeError):
                pass
        public.message = await interaction.followup.send(ephemeral=False, wait=True, **shown)


def no_words(song, lyrics):
    reason = "is instrumental" if lyrics is not None and lyrics.instrumental else "has no lyrics I can find"
    return f"**{safe(song[0], 100)}** {reason}."


async def answer(interaction, **said):
    if not interaction.response.is_done():
        await interaction.response.send_message(ephemeral=True, **said)
        return await interaction.original_response()
    if interaction.response.type is discord.InteractionResponseType.deferred_channel_message:
        return await interaction.edit_original_response(**said)
    return await interaction.followup.send(ephemeral=True, wait=True, **said)


async def show_whole_song(interaction, song, lyrics, colour, why=None):
    pages = song_pages(song, lyrics, colour) if lyrics is not None else []
    if not pages:
        await answer(interaction, content=no_words(song, lyrics))
        return
    card_message = getattr(interaction, "message", None)
    private = card_message is None or card_message.flags.ephemeral
    view = WholeSong(interaction.user, pages, source=None if private else card_message)
    said = {"content": why} if why else {}
    view.message = await answer(interaction, embed=view.embed(), view=view, **said)


class LyricsView(OwnedView):
    def __init__(self, ctx, song, lyrics, *, line=None, colour=None, cover=None, profile=None,
                 watch=None, spotted=None, seconds=None, linked=False, following=None, finished=None, artwork=None):
        super().__init__(ctx)
        self.timeout = FOLLOWING if profile or watch else 900
        self.song, self.lyrics, self.colour, self.cover = song, lyrics, colour, cover
        self.words = Follower(self, lyrics, profile=profile, watch=watch, spotted=spotted, song=song, seconds=seconds,
                              line=line, linked=linked)
        self.following, self.finished, self.artwork = following, finished, artwork
        self.songs, self.since, self.recolouring = 1, time.monotonic(), None
        note(self.everything)
        self.again = SyncButton(lambda press: sync_again(self, ctx.bot, ctx.author.id, press))
        self.set_buttons()

    def set_buttons(self):
        self.clear_items()
        follows = self.lyrics.timed and (self.words.profile or self.words.watch)
        for button in (*self.words.buttons(), self.everything, *([self.again] if follows else [])):
            self.add_item(button)

    def embed(self, ended=False):
        title, artist = self.song
        link = self.on_website()
        embed = artwork_card(None, f"**{safe(title, 140)}** · {safe(artist, 80)}\n\n{self.words.text(ended)}"
                             + (f"\n-# {link}" if link else ""), self.colour)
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
        if time.monotonic() - self.since >= HEARD:
            self.songs += 1
        self.since = time.monotonic()
        if self.songs > SONGS:
            await self.rest(f"{SONGS} songs")
            return
        watch = self.words.watch
        if watch is not None:
            playing = playing._replace(seconds=playing.seconds or await song_length(self.ctx.bot, playing.title, playing.artist))
        lyrics, colour, cover = await self.following(playing)
        if self.is_finished():
            return
        self.song, self.cover = (playing.title, playing.artist), cover
        self.paint(colour, playing)
        self.lyrics = lyrics if lyrics is not None and lyrics.timed else Lyrics()
        self.words = Follower(self, self.lyrics, profile=self.words.profile, watch=watch, spotted=self.words.spotted,
                              song=self.song, seconds=playing.seconds, linked=self.words.linked)
        if watch is None or (self.lyrics.timed and playing.began):
            self.words.begin(playing.began, estimated=not exact)
        self.set_buttons()
        try:
            await self.message.edit(embed=self.embed(), view=self)
        except discord.HTTPException:
            await self.closed()

    def paint(self, colour, playing):
        self.colour = colour
        if self.recolouring is not None:
            self.recolouring.cancel()
        self.recolouring = asyncio.create_task(self.recolour(playing)) if colour is None and self.artwork else None

    async def recolour(self, playing):
        await asyncio.sleep(RECOLOUR)
        colour, cover = await self.artwork(playing)
        if colour is not None:
            self.colour, self.cover = colour, cover or self.cover
            await self.words.redraw()

    def end(self):
        self.words.finish()
        if self.recolouring is not None:
            self.recolouring.cancel()
        self.stop()
        if self.finished:
            self.finished(self)

    async def closed(self, why=None):
        self.end()
        embed = self.embed(ended=True)
        if why:
            embed.description += f"\n\n{why}"
        try:
            await self.message.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass

    async def rest(self, limit):
        self.end()
        why = f"-# That's {limit}, so the lyrics stopped to stay within Last.fm's limits. Use `{self.ctx.clean_prefix}lyrics` to carry on."
        service, member = self.ctx.bot.now_playing, self.ctx.author
        record = service.users().get(str(member.id)) or {}
        try:
            track = await service.current(record["lastfm_username"], include_recent=True) if record.get("verified") else None
            shown = await service.card(member, record["lastfm_username"], track) if track else None
        except (*FAILED, UsageError):
            shown = None
        if shown is None:
            await self.closed(why)
            return
        embed, view = shown
        try:
            await self.message.edit(content=why, embed=embed, view=view)
        except discord.HTTPException:
            pass

    async def on_timeout(self):
        if self.words.profile or self.words.watch:
            await self.rest(f"{FOLLOWING // 60} minutes")
        else:
            await self.closed()

    @discord.ui.button(label="All lyrics", style=discord.ButtonStyle.secondary)
    async def everything(self, interaction, button):
        await show_whole_song(interaction, self.song, self.lyrics, self.colour)


class CardLyrics:
    LIMIT = 840

    def __init__(self, view, bot, user_id, artist, title):
        self.view, self.bot, self.user_id, self.song = view, bot, user_id, (title, artist)
        self.words = self.original = self.press = None
        self.again = SyncButton(lambda press: sync_again(self, bot, user_id, press))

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
                              spotted=profile, song=self.song, seconds=seconds, controls=False, linked=linked)
        self.view.timeout = self.LIMIT
        self.view.add_item(self.again)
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
        self.view.remove_item(self.again)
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

    async def full_search(user_id, track):
        colour = await bot.now_playing.features.track_colour(user_id, track)
        return (await covers.get(track["cover"]) if colour is None else colour), track["cover"]

    async def artwork(user_id, playing):
        record = bot.now_playing.users().get(str(user_id)) or {}
        if record.get("verified"):
            try:
                track = await bot.now_playing.current(record["lastfm_username"], include_recent=True)
                if track and same_song(Playing(track["song"], track["artist"], None), playing.title, playing.artist):
                    colour, cover = await full_search(user_id, track)
                    if cover and colour is not None:
                        return colour, cover
            except FAILED:
                pass
        sharp = (await covers.best([playing.cover]))[0] if trusted_artwork(playing.cover) else None
        return await covers.get(playing.cover), sharp or playing.cover

    async def look_up(playing, user_id):
        found, (colour, cover) = await asyncio.gather(
            bot.lyrics.find(playing.title, playing.artist, playing.seconds), artwork(user_id, playing))
        return found, colour, cover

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
        cover, colour, line, began, watch, reading, exact, linked = None, None, None, None, None, None, False, False
        if found is None:
            if playing is not None:
                title, artist, seconds = playing.title, playing.artist, playing.seconds
                found, colour, cover = await look_up(playing, ctx.author.id)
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
                colour, cover = await full_search(ctx.author.id, track)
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
            view = LyricsView(ctx, (title, artist), found, line=line, cover=cover,
                              profile=profile if live else None, watch=watch, spotted=profile, seconds=seconds, linked=linked,
                              following=lambda song: look_up(song, ctx.author.id), finished=finished,
                              artwork=lambda song: artwork(ctx.author.id, song))
            if cover or live or watch:
                view.paint(colour, Playing(title, artist, None, seconds, cover))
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
