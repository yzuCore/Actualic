"""Telling the real recording apart from covers, edits and re-uploads.

SoundCloud often offers the artist's own upload only in an encrypted form this player can't use, and the
audio plugin leaves those out. What remains in the results can be anything that shares the title, so an
upload has to earn its place: the right artist, nothing extra in the title, and the right length.
"""

import re
import unicodedata

ALTERED = frozenset("""
    8d acapella acoustic amapiano bass bassboosted bootleg boosted chopped cover covered covers daycore demo drill
    edit extended flip guitar hardstyle hardtekk hour inspired instrumental intro jersey karaoke leak live lofi loop
    looped mashup mix nightcore orchestral outro parody performed phonk piano pitched rap reaction refix reflip
    remake remaster remastered remix reverb rework reworked rmx saxophone screwed sing singing sings slowed snippet
    sped spedup speed speedup spinning style techno teaser tribute type unreleased version violin
""".split())
# Words that describe an upload without changing what is heard.
PRESENTATION_WORDS = frozenset("""
    audio by clean dirty explicit feat featuring ft full hd hq lyric lyrics music mv official original prod
    produced song track uncensored video visualizer visualiser with
""".split())
CHANNEL_WORDS = ("official", "vevo", "topic", "music")
CREDIT = re.compile(r"[\[(]?\b(?:feat|ft|featuring|prod|produced)\b\.?[^\])]*[\])]?", re.I)
LENGTH_TOLERANCE = 3_000
AGREEMENT = 2_000
UPLOADERS = 3  # Two covers of the same backing track agree often enough to mislead.
SNIPPET_TOLERANCE = 20_000


def words(text):
    return set(re.findall(r"\w+", str(text or "").casefold()))


def name_key(text):
    return "".join(ch for ch in unicodedata.normalize("NFKD", str(text or "").casefold()) if ch.isalnum())


def split_request(query):
    """Split "title by artist" at the last "by". The artist is empty when none was given."""
    *parts, end = re.split(r"\s+by\s+", query.strip(), flags=re.I)
    return (" by ".join(parts), end) if parts and end else (query.strip(), "")


def altered(track, asked_for=""):
    """Whether the title admits to being a changed version that wasn't asked for."""
    return bool((words(track.title) & ALTERED) - words(asked_for))


def by_artist(track, artist):
    """Whether the uploader is the artist, not a fan page that merely contains the name."""
    wanted, author = name_key(artist), name_key(track.author)
    if not wanted or not author:
        return False
    return author == wanted or any(author == wanted + word for word in CHANNEL_WORDS)


def extra_words(track, title, artist):
    """Title words that are neither the song, the artist, the uploader nor a plain label."""
    remaining = words(CREDIT.sub(" ", track.title)) - words(title) - words(artist)
    return {word for word in remaining - PRESENTATION_WORDS - words(track.author) if not word.isdecimal()}


def has_title(track, title):
    return name_key(title) in name_key(track.title) and words(title) <= words(track.title)


def running_time(track):
    duration = getattr(track, "duration", None)
    return duration if isinstance(duration, (int, float)) and duration > 0 else None


def length_gap(track, lengths):
    duration = running_time(track)
    return min(abs(duration - length) for length in lengths) if duration and lengths else None


def agreed_lengths(tracks, title, artist):
    """Lengths that separate uploaders share. Copies of a recording agree; covers and edits rarely do."""
    plain = [track for track in credited(tracks, title, artist)
             if running_time(track) and not altered(track, f"{title} {artist}") and not extra_words(track, title, artist)]
    return [
        track.duration for track in plain
        if len({name_key(other.author) for other in plain
                if abs(other.duration - track.duration) <= AGREEMENT}) >= UPLOADERS
    ]


def artist_uploads(tracks, title, artist, lengths=()):
    """The artist's own uploads of this song, closest to a known length first."""
    asked_for = f"{title} {artist}"
    found = []
    for track in tracks:
        if not by_artist(track, artist) or not has_title(track, title) or altered(track, asked_for):
            continue
        gap = length_gap(track, lengths)
        if extra_words(track, title, artist) or (gap is not None and gap > SNIPPET_TOLERANCE):
            continue
        found.append((gap or 0, track))
    return [track for _, track in sorted(found, key=lambda row: row[0])]


def same_recording(tracks, title, artist, lengths):
    """Other people's uploads that credit the artist, add nothing and run for the same time."""
    asked_for = f"{title} {artist}"
    found = []
    for track in tracks:
        gap = length_gap(track, lengths)
        if gap is None or gap > LENGTH_TOLERANCE or altered(track, asked_for):
            continue
        if not has_title(track, title) or not words(artist) <= words(track.title) | words(track.author):
            continue
        if not extra_words(track, title, artist):
            found.append((gap, track))
    return [track for _, track in sorted(found, key=lambda row: row[0])]


def credited(tracks, title, artist):
    """Uploads that name both the song and the artist, whatever version they are."""
    return [
        track for track in tracks
        if has_title(track, title) and words(artist) <= words(track.title) | words(track.author)
    ]


def named_in_full(query, tracks):
    """Read "the weeknd blinding lights" as an artist and a title when an uploader's name fits exactly."""
    wanted = name_key(query)
    for track in tracks:
        title = CREDIT.sub(" ", track.title).strip()
        if wanted in (name_key(title) + name_key(track.author), name_key(track.author) + name_key(title)):
            return title, track.author
    return None
