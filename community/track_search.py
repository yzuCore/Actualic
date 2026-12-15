"""Finding the right track for a search, and the picker shown when several fit."""

import re

import aiohttp
import discord

from community.music_library import soundcloud_track
from core.command_input import ServiceError
from core.command_ui import UsageError


def identifier(query):
    query = query.strip()
    if not query or len(query) > 500:
        raise UsageError(
            "Type a song title, and the artist if you know it (up to 500 characters)."
        )
    if any(ord(ch) < 32 for ch in query) or "\\" in query:
        raise UsageError("That search has symbols Actualic can't look up. Type the song title and artist in plain text.")
    if re.search(
        r"(?:[a-z][a-z0-9+.-]*://|www\.|(?:youtu\.be|youtube\.com|soundcloud\.com)/)",
        query,
        re.I,
    ) or query.startswith("//"):
        raise UsageError(
            "Links don't work here. Type the song title and artist instead."
        )
    return "scsearch:" + query


def source_problem(error):
    detail = " ".join(
        str(getattr(error, k, "") or "")
        for k in ("message", "cause", "cause_stacktrace")
    ).lower()
    if any(
        x in detail
        for x in ("supported formats", "unsupported format", "unsupported codec")
    ):
        return "The source offered no audio format this player supports."
    if any(
        x in detail
        for x in (
            "private track",
            "geo-block",
            "country",
            "age-restricted",
            "login required",
            "not available in your region",
        )
    ):
        return "The source restricts access to this track."
    if "429" in detail or "too many requests" in detail:
        return "The audio provider is temporarily rate-limiting playback."
    if "403" in detail:
        return "The source denied the audio server access to this track."
    if "404" in detail or "track not found" in detail:
        return "The source could not find that track."
    return "The audio backend reported an error while loading this track."


async def select_track(client, query):
    from lavalink.errors import LavalinkError

    search = identifier(query)
    tracks = []
    problem = None
    try:
        result = await client.get_tracks(search)
    except (LavalinkError, aiohttp.ClientError, TimeoutError):
        problem = "SoundCloud search is unavailable. Try again shortly."
    else:
        if getattr(result, "error", None):
            problem = source_problem(result.error)
        tracks = result.tracks[:25]
    try:
        if tracks:
            return rank_tracks(query, tracks)
    except UsageError:
        pass
    segments = re.split(r"\s+by\s+", query.strip(), flags=re.I)
    title, artist = (
        (" by ".join(segments[:-1]), segments[-1:])
        if len(segments) > 1
        else (query, [])
    )
    if artist and title and artist[0]:
        try:
            result = await client.get_tracks("scsearch:" + title)
            if result.tracks:
                # Keep the original artist constraint when ranking the broader search.
                return rank_tracks(query, [*tracks, *result.tracks[:25]])
            if result.error:
                problem = source_problem(result.error)
        except (LavalinkError, aiohttp.ClientError, TimeoutError):
            pass
    if problem:
        raise ServiceError(problem)
    raise UsageError("No close match. Check the title and artist or try the exact upload name.")


def words(text):
    return set(re.findall(r"\w+", text.casefold()))


def rank_tracks(query, tracks):
    tracks = [track for track in tracks if soundcloud_track(track)]
    query = query.strip()
    literal = [track for track in tracks if words(track.title) == words(query)]
    parts = re.split(r"\s+by\s+", query, flags=re.I)
    if len(parts) > 2:
        parts = [" by ".join(parts[:-1]), parts[-1]]
    if literal and len(parts) == 2 and not any(
        words(parts[1]) <= words(track.author) and words(parts[0]) <= words(track.title)
        for track in tracks if track not in literal
    ):
        parts = [query]
    if len(parts) == 1 and not re.search(r"\s+by\s+", query, flags=re.I):
        tokens = query.split()
        for index in range(len(tokens) - 1, max(0, len(tokens) - 5), -1):
            title, uploader = " ".join(tokens[:index]), " ".join(tokens[index:])
            if words(uploader) and any(
                words(track.title) == words(title) and words(uploader) <= words(track.author)
                for track in tracks
            ):
                parts = [title, uploader]
                break
    wanted = words(parts[0])
    artist = words(parts[1]) if len(parts) == 2 else set()
    ranked = []
    seen = set()
    for track in tracks:
        title = words(track.title)
        author = words(getattr(track, "author", ""))
        overlap = wanted & title
        covered = wanted & (title | author)
        if not overlap or len(covered) < 0.75 * len(wanted):
            continue
        credited_match = bool(artist and artist <= (author | title) and wanted <= title)
        if not credited_match and len(overlap) < 0.5 * len(title) and title - wanted - {
            "official",
            "audio",
            "video",
            "lyrics",
        }:
            continue
        if artist and not artist <= (author | title):
            continue
        # Ignore presentation labels when grouping alternate uploads of a recording.
        artist_words = author - {"vevo", "topic"}
        artist_words = {word.removesuffix("vevo") for word in artist_words}
        recording = re.sub(
            r"\s*[\[(](?:official (?:music )?(?:video|audio)|lyrics? video)[\])]",
            "",
            track.title,
            flags=re.I,
        )
        key = (
            frozenset(words(recording) - artist_words) or frozenset(title),
            frozenset(artist_words),
        )
        identity = getattr(track, "uri", None) or key
        if identity in seen:
            continue
        seen.add(identity)
        score = (
            artist <= author,
            covered == wanted,
            len(covered),
            not bool((title - wanted) & {"cover", "remix", "flip", "slowed", "sped", "nightcore", "karaoke"}),
            -len(title - wanted),
        )
        ranked.append((score, key, track))
    if not ranked:
        raise UsageError(
            "No close match. Try the song title followed by ‘by’ and the artist."
        )
    ranked.sort(key=lambda row: row[0], reverse=True)
    choices = {}
    for _, key, track in ranked:
        if key in choices:
            first = choices[key]
            if hasattr(first, "extra"):
                alternatives = first.extra.setdefault("alternatives", [])
                if len(alternatives) < 3:
                    alternatives.append(track)
        else:
            choices[key] = track
    best_score, best_key, best = ranked[0]
    tied = any(score == best_score and key != best_key for score, key, _ in ranked)
    extra_title = (
        words(best.title) - wanted - artist - {"official", "audio", "video", "lyrics"}
    )
    if len(choices) == 1 and best_score[0] and best_score[1] and not extra_title and not tied:
        return choices[best_key]
    return list(choices.values())[:5]


class TrackPicker(discord.ui.View):
    def __init__(self, requester, tracks):
        super().__init__(timeout=45)
        self.requester = requester
        self.track = None
        menu = discord.ui.Select(
            placeholder="Choose a recording",
            options=[
                discord.SelectOption(
                    label=t.title[:100],
                    description=(t.author or "Unknown artist")[:100],
                    value=str(i),
                )
                for i, t in enumerate(tracks)
            ],
        )

        async def choose(interaction):
            if interaction.user.id != requester:
                await interaction.response.send_message(
                    "Only the requester can choose.", ephemeral=True
                )
                return
            choice = tracks[int(interaction.data["values"][0])]
            await interaction.response.defer()
            if self.track is None and not self.is_finished():
                self.track = choice
                self.stop()

        menu.callback = choose
        self.add_item(menu)
