from core import application_emojis as icons

import asyncio
import json
import logging
import os
import time
from functools import cache
from pathlib import Path

import discord
from core import theme
from community.equalizer import PRESETS, QUICK
from community import lyrics as timing
from community.music_library import playable_track
from community.player_controls import LOOPS
from community import youtube_music as youtube
from core.command_ui import OwnedView, card, field, safe
from lastfm.artwork import MusicColours, large_cover

log = logging.getLogger(__name__)
covers = MusicColours()


async def cover_colour(track):
    try:
        async with asyncio.timeout(2.5):
            return await covers.get(getattr(track, "artwork_url", None))
    except Exception as error:
        log.debug("No artwork colour (%s).", type(error).__name__)
        return None


def track_line(track):
    title = safe(getattr(track, "title", None), 140)
    artist = getattr(track, "author", None)
    return f"**{title}** · {safe(artist, 80)}" if artist else f"**{title}**"


@cache
def test_copy():
    notes = Path(__file__).resolve().parents[1] / "config" / "release_notes.json"
    return json.loads(notes.read_text(encoding="utf-8-sig"))["version"].endswith("-dev")


def website_link(guild_id):
    if not os.getenv("ACTUALIC_DASHBOARD_SECRET") or test_copy():
        return None
    for name in ("ACTUALIC_DASHBOARD_CLOUD_ORIGIN", "ACTUALIC_DASHBOARD_ORIGIN"):
        address = os.getenv(name, "").rstrip("/")
        if address.startswith("https://"):
            return f"[View on website]({address}/#song={guild_id})"
    return None


def source_line(track, player=None):
    name, logo = ("YouTube", "app_youtube") if youtube.from_youtube(track) else ("SoundCloud", "app_soundcloud")
    stop = player.fetch("radio_off") if player is not None and player.fetch("radio") is True else None
    link = website_link(player.guild_id) if isinstance(getattr(player, "guild_id", None), int) else None
    return " · ".join(filter(None, (f"-# {icons.prefix(logo, name)}", link,
                                    f"`{stop}` stops the radio" if isinstance(stop, str) else None)))


def radio_note(track):
    extra = getattr(track, "extra", None)
    choice = extra.get("radio") if isinstance(extra, dict) else None
    if choice is None:
        return None
    if choice.new and choice.because:
        return f"New for <@{choice.user}> · because of **{safe(choice.because.title, 80)}** by {safe(choice.because.artist, 60)}"
    if choice.new:
        return f"New for <@{choice.user}>"
    return f"<@{choice.user}> last played this <t:{choice.last}:R>" if choice.last else f"One <@{choice.user}> already plays"


def set_note(track):
    extra = getattr(track, "extra", None)
    found = extra.get("set") if isinstance(extra, dict) else None
    return found[0].note(found[1]) if found else None


def clock(milliseconds):
    minutes, seconds = divmod(max(0, int(milliseconds or 0)) // 1000, 60)
    return f"{minutes}:{seconds:02}"


BAR = 8


def song_bar(position, length):
    position = max(0, min(position, length))
    at, place = divmod(min(BAR * 3 - 1, int(position * BAR * 3 / length)), 3)
    ends = {0: "left", BAR - 1: "right"}
    pieces = [icons.icon(f"bar_{ends.get(n, 'mid')}_" + (f"at{place + 1}" if n == at else "full" if n < at else "empty"))
              for n in range(BAR)]
    bar = "".join(map(str, pieces)) if all(pieces) else "▰" * at + "●" + "▱" * (BAR - 1 - at)
    return f"{bar}\n-# {clock(position)} / {clock(length)}"


def music_card(player, action, *, track=None, status=None, lyrics=None):
    current = player._next or player.current
    if not playable_track(current):
        current = None
    queued_tracks = [entry for entry in player.queue if playable_track(entry)]
    queued = len(queued_tracks)
    if action == "queue":
        embed = card(
            icons.prefix("music_queue", "Music queue", limit=256),
            colour=icons.ACCENTS["music_queue"],
            description=f"**Now playing** · {track_line(current)}" if current else "Nothing is playing.",
        )
        tracks = queued_tracks[:8]
        if tracks:
            field(
                embed,
                f"Up next · Showing {len(tracks)} of {queued}" if queued > len(tracks) else "Up next",
                "\n".join(
                    f"`{n:02}` {safe(t.title, 70)} · {safe(t.author, 38)}"
                    if getattr(t, "author", None) else f"`{n:02}` {safe(t.title, 70)}"
                    for n, t in enumerate(tracks, 1)
                ),
                inline=False,
            )
        else:
            field(embed, "Up next", "No tracks queued.", inline=False)

    else:
        track = track if playable_track(track) else current
        description = track_line(track) if track else "Nothing is playing."
        finding = track is None and player.fetch("radio") is True
        title = status or (
            "Finding the next song"
            if finding
            else "Starting track"
            if player._next
            else "Paused" if player.paused else "Now playing"
        )
        live = track is not None and track is player.current and player._next is None and status != "Playback ended"
        singing = live and lyrics is not None and lyrics.timed
        if singing:
            from community.lyrics_sync import lead

            description += "\n\n" + lyrics.excerpt(lyrics.at(player.position + lead()))
        elif live and player.fetch("lyrics") is True:
            description += "\n-# This song has no timed lyrics."
        embed = card(title, f"Looking on {youtube.places()}…" if finding else description, colour=theme.MUSIC)
        if track is not None:
            length = getattr(track, "duration", None)
            if getattr(track, "is_stream", False):
                field(embed, "Duration", "Live stream")
            elif not isinstance(length, int) or length <= 0:
                field(embed, "Duration", "Unavailable")
            elif (
                track is player.current
                and player._next is None
                and status not in {"Playback ended", "Added to queue"}
            ):
                position = max(0, min(player.position, length))
                field(embed, "Progress", song_bar(position, length), inline=False)
                if not player.paused and position < length and not singing:
                    field(embed, "Ends", f"<t:{int(time.time() + (length - position) / 1000)}:R>")
            else:
                field(embed, "Duration", clock(length))
        if queued:
            field(embed, "Queue", str(queued))
        if note := radio_note(track):
            field(embed, "Radio", note, inline=False)
        if note := set_note(track):
            field(embed, "Playing from", note, inline=False)
        artwork = getattr(track, "artwork_url", None)
        if isinstance(artwork, str) and artwork.startswith("https://"):
            embed.set_thumbnail(url=large_cover(artwork, 1200))
    problem = player.fetch("last_problem")
    if isinstance(problem, str):
        field(embed, "Last playback issue", safe(problem, 250), inline=False)
    if action != "queue" and track is not None:
        field(embed, "\u200b", source_line(track, player), inline=False)
    embed.timestamp = None
    return embed


async def refresh_playback_card(
    message,
    player,
    shown,
    active,
    *,
    refresh_for=21600,
    follow_queue=False,
    displayed=None,
    wake=None,
    lyrics=None,
):
    if not message.embeds:
        return
    original = message.embeds[0]
    previous = original.to_dict()
    colour, coloured = original.colour, shown
    loop = asyncio.get_running_loop()
    deadline = loop.time() + refresh_for
    starting_until = loop.time() + 15
    words = None
    channel = getattr(getattr(message, "channel", None), "id", None) or id(message)
    from community.lyrics_sync import lead

    try:
        while loop.time() < deadline:
            waiting = player._next is shown and loop.time() < starting_until
            pause = 1 if waiting else 30 if player.paused else 10
            if words is not None and words.timed and not waiting and not player.paused:
                pause = words.wait(player.position + lead(), max(timing.PACE, timing.room(channel)))
            if wake is None:
                await asyncio.sleep(pause)
            else:
                try:
                    await asyncio.wait_for(wake.wait(), timeout=pause)
                except TimeoutError:
                    pass
                wake.clear()
            if loop.time() >= deadline:
                return
            current_track = player._next or player.current
            ended = not active() or (
                not current_track and player.fetch("radio") is not True
                if follow_queue else current_track is not shown
            )
            words = None
            if lyrics is not None and player.fetch("lyrics") is True and current_track is not None and not ended:
                words = await lyrics(current_track)
                if (player._next or player.current) is not current_track:
                    wake.set()
                    continue
            latest = current_track or (coloured if ended else None)
            embed = music_card(
                player,
                "nowplaying",
                track=latest if follow_queue else shown,
                status="Playback ended" if ended else None,
                lyrics=words,
            )
            embed.timestamp = original.timestamp
            if follow_queue and current_track is not None and current_track is not coloured:
                colour, coloured = await cover_colour(current_track), current_track
            embed.colour = theme.MUSIC if coloured is None else colour
            current = embed.to_dict()
            previous_fields = {f["name"]: f["value"] for f in previous.get("fields", ())}
            for item in current.get("fields", ()):
                if item["name"] == "Ends" and previous_fields.get("Ends"):
                    try:
                        prior = int(previous_fields["Ends"].split(":")[1])
                        following = int(item["value"].split(":")[1])
                    except (IndexError, ValueError):
                        continue
                    if abs(prior - following) <= 2:
                        item["value"] = previous_fields["Ends"]
            follow = getattr(displayed, "follow", None)
            changed = {"view": displayed} if follow is not None and not ended and follow(player) else {}
            if current != previous or changed:
                embed = discord.Embed.from_dict(current)
                try:
                    timing.edited(channel)
                    await message.edit(embed=embed, **changed)
                except discord.HTTPException as error:
                    if error.status not in {408, 429} and error.status < 500:
                        raise
                    continue
                previous = current
            if displayed is not None:
                displayed.displayed_track = current_track if not ended else None
            if ended:
                return
    except discord.HTTPException:
        return
    except Exception:
        log.exception("Music card refresh stopped")


class PlaybackControls(OwnedView):
    def __init__(self, ctx, apply):
        super().__init__(ctx)
        self.timeout = 21600
        self.apply = apply
        self.pause.emoji = icons.icon("music_pause")
        self.skip.emoji = icons.icon("music_skip")
        self.words.emoji = icons.icon("music_lyrics")
        self.shuffle.emoji = icons.icon("music_shuffle")
        self.shown = None
        self.arrange()

    def buttons(self, loop, shuffle, several, lyrics):
        found = [self.filter, self.pause, self.skip, self.loop]
        found += [self.shuffle] if several or shuffle else []
        return found + [self.words] + ([self.everything] if lyrics else [])

    def arrange(self, *state):
        loop, shuffle, several, lyrics = state or (0, False, False, False)
        self.loop.emoji = icons.icon(LOOPS[loop][0])
        self.loop.style = discord.ButtonStyle.success if loop else discord.ButtonStyle.secondary
        self.loop.label = "Loop song" if loop == 1 else "Loop"
        self.shuffle.style = discord.ButtonStyle.success if shuffle else discord.ButtonStyle.secondary
        self.clear_items()
        for item in self.buttons(loop, shuffle, several, lyrics):
            self.add_item(item)

    def follow(self, player):
        loop = player.loop if player.loop in LOOPS else 0
        shown = (loop, player.shuffle is True, len(player.queue) > 1, player.fetch("lyrics") is True)
        if shown == self.shown:
            return False
        self.shown = shown
        self.arrange(*shown)
        return True

    async def interaction_check(self, interaction):
        return interaction.guild_id == self.ctx.guild.id

    @discord.ui.select(
        placeholder="Audio preset",
        options=[discord.SelectOption(label=PRESETS[key][0], value=key) for key in QUICK],
    )
    async def filter(self, interaction, select):
        await self.handle(interaction, f"filter:{select.values[0]}")

    async def handle(self, interaction, action):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.apply(interaction, action)

    @discord.ui.button(label="Pause / resume", style=discord.ButtonStyle.secondary)
    async def pause(self, interaction, button):
        await self.handle(interaction, "toggle")

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.primary)
    async def skip(self, interaction, button):
        await self.handle(interaction, "skip")

    @discord.ui.button(label="Loop", style=discord.ButtonStyle.secondary)
    async def loop(self, interaction, button):
        await self.handle(interaction, "loop")

    @discord.ui.button(label="Shuffle", style=discord.ButtonStyle.secondary)
    async def shuffle(self, interaction, button):
        await self.handle(interaction, "shuffle")

    @discord.ui.button(label="Lyrics", style=discord.ButtonStyle.secondary)
    async def words(self, interaction, button):
        await self.handle(interaction, "lyrics")

    @discord.ui.button(label="All lyrics", style=discord.ButtonStyle.secondary, row=2)
    async def everything(self, interaction, button):
        from community.lyrics_command import show_whole_song

        await interaction.response.defer(ephemeral=True, thinking=True)
        track = self.displayed_track
        if track is None:
            await interaction.followup.send("Nothing is playing right now.", ephemeral=True)
            return
        found = await interaction.client.lyrics.for_track(track)
        await show_whole_song(interaction, (track.title, track.author), found, await cover_colour(track))
