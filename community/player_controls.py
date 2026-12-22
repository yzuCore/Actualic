"""Small steps the music commands share: skipping, voting, audio filters and choosing a recording."""

import discord

from community.track_search import TrackPicker
from core import theme
from core.command_input import ServiceError
from core.command_ui import UsageError, card


def move_queued_track(queue, query):
    parts = query.split()
    if len(parts) != 2 or any(
        not token.isascii() or not token.isdecimal() or len(token) > 3
        for token in parts
    ):
        raise UsageError("Give two numbers: where the track is now, then where you want it.")
    start, end = map(int, parts)
    if not 1 <= start <= len(queue) or not 1 <= end <= len(queue):
        raise UsageError("There's no track at one of those places. `?queue` shows the numbers.")
    track = queue.pop(start - 1)
    queue.insert(end - 1, track)
    return track, end


def skip_listeners(channel):
    """Members whose vote counts: people, not bots, who can hear the music."""
    return {
        member.id for member in channel.members
        if not member.bot and not (member.voice and (member.voice.self_deaf or member.voice.deaf))
    }


def votes_needed(listeners, quorum):
    return max(1, -(-len(listeners) * quorum // 100))


def vote_bar(votes, needed):
    return "▰" * min(votes, needed) + "▱" * max(0, needed - votes)


def queue_matches(queue, search):
    """(position, track) for queued tracks whose title or uploader contains the search."""
    words = search.casefold().split()
    matches = []
    for position, track in enumerate(queue, 1):
        label = f"{track.title} {track.author}".casefold()
        if all(word in label for word in words):
            matches.append((position, track))
    return matches


def player_revision(player, tracks):
    from hashlib import sha256

    identity = [id(player), id(player.current), id(getattr(player, "_next", None)), player.paused]
    identity.extend(id(track) for track in tracks)
    return sha256(repr(identity).encode()).hexdigest()[:24]


def signal_player(player):
    wake = player.fetch("card_wake")
    if wake is not None:
        wake.set()


async def skip_track(player):
    if player._next is not None:
        raise UsageError("The track is starting. Try skipping again in a moment.")
    previous = player.loop
    if previous == 1:
        player.set_loop(0)
    try:
        await player.skip()
    finally:
        player.set_loop(previous)


async def set_audio_filter(player, preset):
    from lavalink import Equalizer

    if preset == "flat":
        await player.remove_filter(Equalizer)
    elif preset == "bass":
        await player.set_filter(Equalizer([0.15, 0.12, 0.08] + [0.0] * 12))
    else:
        raise UsageError("Choose flat or bass.")
    return f"SoundCloud audio preset set to {preset}."


async def choose_recording(
    ctx, tracks, description="Choose an upload within 45 seconds. Check the uploader and version before playing.",
    *, heading="Choose a track",
):
    picker = TrackPicker(ctx.author.id, tracks)
    prompt = await ctx.send(
        embed=card(
            heading,
            description,
            ctx=ctx,
            colour=theme.MUSIC,
        ),
        view=picker,
    )
    try:
        return None if await picker.wait() else picker.track
    finally:
        picker.stop()
        try:
            await prompt.edit(view=None)
        except discord.HTTPException:
            pass


class PlaybackStartError(ServiceError):
    pass


def skip_card(heading, text, colour=theme.MUSIC):
    from core import application_emojis as icons

    return card(icons.prefix("music_skip", heading, limit=256), text, colour=colour)
