import asyncio
import re
from difflib import SequenceMatcher
from urllib.parse import urlsplit

import aiohttp
import discord

from community.music_library import playable_track
from community.track_matching import (
    ALTERED, agreed_lengths, altered, artist_uploads, credited, extra_words, name_key, named_in_full, same_recording, split_request, words,
)
from community import youtube_music as youtube
from core.command_input import ServiceError
from core.command_ui import UsageError
from lastfm.lastfm_client import LastFmError


PRESENTATION = re.compile(r"\s*[\[(](?:official (?:music )?(?:video|audio)|lyrics? video)[\])]", re.I)


SEARCH = "scsearch[0,50]:"
KNOWN_LISTENERS = 1000
SOUNDCLOUD_HOSTS = {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com"}


class SearchSuggestions(list):
    def __init__(self, tracks=(), *, heading="Did you mean?",
                 description="These are close matches. Choose a recording to play it."):
        super().__init__(tracks)
        self.heading = heading
        self.description = description


def soundcloud_link(query):
    query = query.strip().strip("<>")
    if not re.match(r"(?:https?://)?(?:[\w-]+\.)*soundcloud\.com(?:[/:?#]|$)", query, re.I):
        return None
    problem = UsageError("Use a link to one SoundCloud song, such as `https://soundcloud.com/artist/song`.")
    if len(query) > 500 or "\\" in query or any(ord(ch) <= 32 for ch in query):
        raise problem
    try:
        link = urlsplit(query if "://" in query else "https://" + query)
        if link.username or link.password or link.port:
            raise problem
    except ValueError:
        raise problem from None
    host, path = (link.hostname or "").casefold(), [part for part in link.path.split("/") if part]
    if host not in SOUNDCLOUD_HOSTS or not all(re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in path):
        raise problem
    if host == "on.soundcloud.com":
        if len(path) != 1:
            raise problem
        return f"https://{host}/{path[0]}"
    secret = len(path) == 3 and path[2].startswith("s-")
    if not (len(path) == 2 or secret) or path[1] in {"sets", "likes", "tracks", "albums", "reposts"}:
        raise problem
    return "https://soundcloud.com/" + "/".join(path)


async def load_link(client, link):
    from lavalink.errors import LavalinkError

    try:
        result = await client.get_tracks(link)
    except (LavalinkError, aiohttp.ClientError, TimeoutError):
        raise ServiceError("Music search is unavailable. Try again shortly.") from None
    if getattr(result, "error", None):
        raise ServiceError(source_problem(result.error))
    tracks = [track for track in result.tracks if playable_track(track)]
    if len(tracks) > 1:
        raise UsageError("That link holds several songs. Use a link to one song.")
    if not tracks and youtube.youtube_link(link):
        raise UsageError("YouTube won't play that one here. It may be private, age-restricted or removed.")
    if not tracks:
        raise UsageError(
            "That link can't be played. SoundCloud may keep the song for its own app, or it was removed."
        )
    return tracks[0]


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
            f"Only {youtube.places().replace(' or ', ' and ')} links work here. For anything else, type the song title and artist."
        )
    return SEARCH + query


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


async def known_song(catalogue, title, artist):
    if catalogue is None:
        return False, None
    try:
        async with asyncio.timeout(3):
            data = await catalogue.request("track.getInfo", artist=artist, track=title, autocorrect=1)
        song = data["track"]
        length, listeners = int(song.get("duration") or 0), int(song.get("listeners") or 0)
    except (LastFmError, TimeoutError, KeyError, TypeError, ValueError, AttributeError):
        return False, None
    return listeners >= KNOWN_LISTENERS, length if length > 0 else None


async def match_song(tracks, title, artist, catalogue):
    if not credited(tracks, title, artist):
        return None
    _, length = await known_song(catalogue, title, artist)
    lengths = [*([length] if length else ()), *agreed_lengths(tracks, title, artist)]
    if own := artist_uploads(tracks, title, artist, lengths):
        return own[0]
    copies = same_recording(tracks, title, artist, lengths)
    if copies:
        return SearchSuggestions(
            unique(copies), heading="Choose an upload",
            description="I couldn't find an upload by the artist that plays here. These look like the full song, "
                        "but other people posted them, so one could be a cover.",
        )
    return None


def unique(tracks):
    return list({getattr(track, "uri", None) or id(track): track for track in tracks}.values())[:5]


def other_versions(tracks, title, artist):
    versions = [track for track in credited(tracks, title, artist) if playable_track(track)]
    if not versions:
        return None
    versions.sort(key=lambda track: (
        altered(track, f"{title} {artist}"), len(extra_words(track, title, artist)),
    ))
    return SearchSuggestions(
        unique(versions), heading="Couldn't find the original",
        description="Official uploads are often kept for SoundCloud's own app. These name the song but could be "
                    "remixes, covers or edits, so check before you choose.",
    )


async def select_track(client, query, *, catalogue=None):
    if link := soundcloud_link(query) or youtube.youtube_link(query):
        return await load_link(client, link)
    identifier(query)
    tracks, found = await youtube_match(client, query, catalogue)
    if found is None:
        try:
            return await soundcloud_match(client, query, catalogue=catalogue)
        except (UsageError, ServiceError):
            if close := suggest_tracks(*split_request(query), tracks):
                return close
            raise
    if not isinstance(found, list):
        async def backup():
            other = await soundcloud_match(client, query, catalogue=catalogue)
            return [] if isinstance(other, list) else [other]

        found.extra["backup"] = backup
    return found


async def youtube_match(client, query, catalogue):
    title, artist = split_request(query)
    tracks = await youtube.search(client, f"{artist} {title}".strip())
    song = (title, artist) if artist else named_in_full(query, tracks)
    if not tracks:
        return [], None
    if song:
        _, length = await known_song(catalogue, *song)
        if (track := youtube.official(tracks, *song, length)) is not None:
            return tracks, track
    if artist:
        return tracks, await title_with_by(query, title, artist, tracks, catalogue)
    try:
        return tracks, prefer_unaltered(query, rank_tracks(query, tracks))
    except UsageError:
        return tracks, None


async def soundcloud_match(client, query, *, catalogue=None):
    from lavalink.errors import LavalinkError

    search = identifier(query)
    title, artist = split_request(query)
    searches = [search]
    if artist:
        searches.extend((SEARCH + title, SEARCH + artist))
    tracks, problem = [], None
    for index, look_up in enumerate(dict.fromkeys(searches)):
        if index == 2:
            if credited(tracks, title, artist):
                break
            suggestions = suggest_tracks(title, artist, tracks)
            if suggestions:
                return suggestions
        try:
            result = await client.get_tracks(look_up)
        except (LavalinkError, aiohttp.ClientError, TimeoutError):
            problem = "SoundCloud search is unavailable. Try again shortly."
            continue
        if getattr(result, "error", None):
            problem = source_problem(result.error)
        tracks.extend(track for track in result.tracks[:50] if playable_track(track))
        song = (title, artist) if artist else named_in_full(query, tracks)
        if song and (match := await match_song(tracks, *song, catalogue)):
            return match
        if tracks and not artist:
            try:
                return prefer_unaltered(query, rank_tracks(query, tracks))
            except UsageError:
                pass
    if artist and (found := await title_with_by(query, title, artist, tracks, catalogue)):
        return found
    if artist and (versions := other_versions(tracks, title, artist)):
        return versions
    suggestions = suggest_tracks(title, artist, tracks)
    if suggestions:
        return suggestions
    if problem:
        raise ServiceError(problem)
    if catalogue is not None and artist and title:
        correction = await catalogue_match(catalogue, title, artist)
        if correction:
            corrected_title, corrected_artist = correction
            try:
                corrected_search = identifier(f"{corrected_title} by {corrected_artist}")
                result = await client.get_tracks(corrected_search) if (
                    corrected_search.casefold() != search.casefold()
                ) else None
            except (LavalinkError, aiohttp.ClientError, TimeoutError, UsageError):
                result = None
            if result is not None:
                choices = suggest_tracks(
                    corrected_title, corrected_artist, result.tracks[:50],
                )
                if choices:
                    return choices
            raise UsageError(
                f"I found **{discord.utils.escape_markdown(corrected_title[:100])}** by "
                f"**{discord.utils.escape_markdown(corrected_artist[:100])}**, but couldn't find "
                f"a matching recording on {youtube.places()}. Official uploads are often kept for SoundCloud's own app."
            )
    raise UsageError(f"No close match on {youtube.places()}. The recording may be unavailable there.")


async def title_with_by(query, title, artist, tracks, catalogue):
    whole = [track for track in tracks if words(track.title) == words(query)]
    if not whole or (await known_song(catalogue, title, artist))[0]:
        return None
    found = rank_tracks(query, whole)
    return found if isinstance(found, list) else SearchSuggestions([found])


def prefer_unaltered(query, found):
    if not isinstance(found, list):
        return found
    plain = [track for track in found if not altered(track, query)]
    return plain or found


def name_similarity(wanted, candidate):
    if not wanted or not candidate:
        return 0.0
    if wanted == candidate:
        return 1.0
    if min(len(wanted), len(candidate)) < 4:
        return 0.0
    score = SequenceMatcher(None, wanted, candidate, autojunk=False).ratio()
    return score if score >= (0.75 if len(wanted) <= 5 else 0.84) else 0.0


async def catalogue_match(catalogue, title, artist):
    try:
        async with asyncio.timeout(3):
            data = await catalogue.request("artist.getTopTracks", artist=artist, limit=30, autocorrect=1)
    except (LastFmError, TimeoutError):
        return None
    top_tracks = data.get("toptracks")
    if not isinstance(top_tracks, dict) or not isinstance(entries := top_tracks.get("track"), list):
        return None
    wanted_title, wanted_artist = name_key(title), name_key(artist)
    candidates = {}
    for track in entries[:30]:
        if not isinstance(track, dict) or not isinstance(credited := track.get("artist"), dict):
            continue
        candidate_title, candidate_artist = track.get("name"), credited.get("name")
        if not isinstance(candidate_title, str) or not isinstance(candidate_artist, str):
            continue
        if (words(candidate_title) & ALTERED) - words(title):
            continue
        title_score = name_similarity(wanted_title, name_key(candidate_title))
        artist_score = name_similarity(wanted_artist, name_key(candidate_artist))
        if title_score and artist_score and max(title_score, artist_score) == 1.0:
            candidates[(candidate_title, candidate_artist)] = title_score + artist_score
    ranked = sorted(candidates, key=candidates.get, reverse=True)
    if ranked and (len(ranked) == 1 or candidates[ranked[0]] > candidates[ranked[1]]):
        return ranked[0]
    return None


def suggest_tracks(title, artist, tracks):
    wanted_title, wanted_artist = name_key(title), name_key(artist)
    requested_versions = words(title) & ALTERED
    ranked = {}
    for track in tracks:
        if not playable_track(track) or (words(track.title) & ALTERED) - requested_versions:
            continue
        candidate_title = name_key(PRESENTATION.sub("", track.title))
        candidate_artist = name_key(track.author or "")
        if artist:
            title_score = name_similarity(wanted_title, candidate_title)
            artist_score = name_similarity(wanted_artist, candidate_artist)
            if not (title_score and artist_score):
                continue
            if max(title_score, artist_score) < 1.0 and min(title_score, artist_score) < 0.88:
                continue
        else:
            title_score = max(
                name_similarity(wanted_title, candidate_title),
                name_similarity(wanted_title, candidate_title + candidate_artist),
                name_similarity(wanted_title, candidate_artist + candidate_title),
            )
            if not title_score:
                continue
            artist_score = 1.0
        identity = getattr(track, "uri", None) or (candidate_title, candidate_artist)
        ranked.setdefault(identity, (title_score + artist_score, track))
    return SearchSuggestions(track for _, track in sorted(ranked.values(), key=lambda row: row[0], reverse=True)[:5])


def rank_tracks(query, tracks):
    tracks = [track for track in tracks if playable_track(track)]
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
        artist_words = author - {"vevo", "topic"}
        artist_words = {word.removesuffix("vevo") for word in artist_words}
        recording = PRESENTATION.sub("", track.title)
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
            not bool((title - wanted) & ALTERED),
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
