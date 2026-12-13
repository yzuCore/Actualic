from core import application_emojis as icons

import asyncio
import logging
import time

import discord
from core import theme
from community.music_library import soundcloud_track
from core.command_ui import OwnedView, card, field, safe

log = logging.getLogger(__name__)


def track_line(track):
    title = safe(getattr(track, "title", None), 140)
    artist = getattr(track, "author", None)
    return f"**{title}** · {safe(artist, 80)}" if artist else f"**{title}**"


def clock(milliseconds):
    minutes, seconds = divmod(max(0, int(milliseconds or 0)) // 1000, 60)
    return f"{minutes}:{seconds:02}"


def music_card(player, action, *, track=None, status=None):
    current = player._next or player.current
    if not soundcloud_track(current):
        current = None
    queued_tracks = [entry for entry in player.queue if soundcloud_track(entry)]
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
        embed.set_footer(text=f"{queued} queued · Experimental")
    else:
        track = track if soundcloud_track(track) else current
        description = track_line(track) if track else "Nothing is playing."
        title = status or (
            "Starting track"
            if player._next
            else "Paused" if player.paused else "Now playing"
        )
        embed = card(title, description, colour=theme.MUSIC)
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
                filled = position * 8 // length
                bar = "▰" * filled + "▱" * (8 - filled)
                field(
                    embed,
                    "Progress",
                    f"{bar}\n{clock(position)} / {clock(length)}",
                )
                if not player.paused and position < length:
                    field(embed, "Ends", f"<t:{int(time.time() + (length - position) / 1000)}:R>")
            else:
                field(embed, "Duration", clock(length))
        field(embed, "Queue", str(queued))
        artwork = getattr(track, "artwork_url", None)
        if isinstance(artwork, str) and artwork.startswith("https://"):
            embed.set_thumbnail(url=artwork)
        embed.set_footer(text="Experimental playback")
    problem = player.fetch("last_problem")
    if isinstance(problem, str):
        field(embed, "Last playback issue", safe(problem, 250), inline=False)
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
):
    """Refresh one message for a bounded period, without re-sending its controls."""
    if not message.embeds:
        return
    original = message.embeds[0]
    previous = original.to_dict()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + refresh_for
    starting_until = loop.time() + 15
    try:
        while loop.time() < deadline:
            waiting = player._next is shown and loop.time() < starting_until
            if wake is None:
                await asyncio.sleep(1 if waiting else 30)
            else:
                try:
                    await asyncio.wait_for(wake.wait(), timeout=1 if waiting else 30)
                except TimeoutError:
                    pass
                wake.clear()
            if loop.time() >= deadline:
                return
            current_track = player._next or player.current
            ended = not active() or (
                not current_track if follow_queue else current_track is not shown
            )
            embed = music_card(
                player,
                "nowplaying",
                track=current_track if follow_queue else shown,
                status="Playback ended" if ended else None,
            )
            embed.timestamp = original.timestamp
            embed.colour = original.colour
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
            if current != previous:
                embed = discord.Embed.from_dict(current)
                try:
                    await message.edit(embed=embed)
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

    async def interaction_check(self, interaction):
        # The shared callback rechecks guild, voice channel, DJ rights and current track.
        return interaction.guild_id == self.ctx.guild.id

    @discord.ui.select(
        placeholder="Audio preset",
        options=[
            discord.SelectOption(label="Flat", value="flat"),
            discord.SelectOption(label="Bass boost", value="bass"),
        ],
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
