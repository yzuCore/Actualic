"""Validate offline listening and event imports without retaining supplied payloads."""

from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
import sqlite3
from contextlib import closing

from ecosystem.workflows import short

ARCHIVE_ID = 0x41434C46
EVENT_KINDS = ("configuration", "recovery", "moderation", "availability")


def listening_rows(payload=None):
    if payload is None:
        return [(1764583200, "Arc Station", "Northbound", "Night Signal"),
                (1764673200, "Arc Station", "Northbound", "Night Signal"),
                (1764759600, "Glass Harbour", "Breakwater", "Cold Tide")]
    recent = payload.get("recenttracks") if isinstance(payload, dict) else None
    tracks = recent.get("track") if isinstance(recent, dict) else None
    if not isinstance(tracks, list) or len(tracks) > 20_000:
        raise ValueError("Choose a Last.fm recent tracks export of up to 20,000 entries.")
    rows = []
    for track in tracks:
        if not isinstance(track, dict):
            continue
        fields = [track.get(key) for key in ("artist", "album", "date")]
        artist, album, stamp = (item.get(key) if isinstance(item, dict) else None
                                for item, key in zip(fields, ("#text", "#text", "uts")))
        if (not isinstance(stamp, (str, int)) or type(stamp) is bool or not str(stamp).isascii()
                or not str(stamp).isdecimal() or len(str(stamp)) > 10 or not 0 < int(stamp) < 4_102_444_800):
            continue
        track_name = short(track.get("name")).strip()
        if short(artist).strip() and track_name:
            rows.append((int(stamp), short(artist).strip(), short(album).strip(), track_name))
    return rows


def archive_store(path, rows=None):
    path = Path(path).absolute()
    mode = "ro" if rows is None else "rwc"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=2)) as db, db:
        if rows is not None:
            db.execute("BEGIN IMMEDIATE")
        identity = db.execute("PRAGMA application_id").fetchone()[0]
        if identity != ARCHIVE_ID:
            schema = db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
            if identity or schema or rows is None:
                raise ValueError("Choose a new file or an existing Actualic Archive database.")
            db.execute("CREATE TABLE plays (stamp INTEGER, artist TEXT, album TEXT, track TEXT, copy INTEGER, "
                       "PRIMARY KEY (stamp, artist, album, track, copy)) WITHOUT ROWID")
            db.execute(f"PRAGMA application_id = {ARCHIVE_ID}")
        if rows:
            # Overlapping pages are safe to reimport. Repeated identical rows in one page retain multiplicity.
            db.executemany("INSERT OR IGNORE INTO plays VALUES (?, ?, ?, ?, ?)",
                           ((*row, ordinal) for row, n in Counter(rows).items() for ordinal in range(n)))
        result = db.execute("SELECT stamp, artist, album, track FROM plays ORDER BY stamp, artist, track LIMIT 100001").fetchall()
        if len(result) > 100_000:
            raise ValueError("This Archive view supports up to 100,000 plays per file.")
        return result


def listening_summary(rows):
    if len(rows) > 100_000:
        raise ValueError("This Archive view supports up to 100,000 plays per file.")
    artists, albums, tracks, days, discovery = Counter(), Counter(), Counter(), Counter(), {}
    hours = defaultdict(Counter)
    for stamp, artist, album, track in rows:
        played = datetime.fromtimestamp(stamp, timezone.utc)
        artists[artist] += 1
        if album:
            albums[artist, album] += 1
        tracks[artist, track] += 1
        days[played.date()] += 1
        hours[played.weekday()][played.hour] += 1
        discovery[artist] = min(discovery.get(artist, played.date()), played.date())
    return artists, albums, tracks, days, hours, discovery


def event_rows(payload=None):
    if payload is None:
        payload = [{"date": "2026-12-12", "kind": "configuration", "count": 4},
                   {"date": "2026-12-13", "kind": "moderation", "count": 7},
                   {"date": "2026-12-13", "kind": "recovery", "count": 2}]
    if not isinstance(payload, list) or len(payload) > 20_000:
        raise ValueError("Choose an event file with up to 20,000 entries.")
    totals = Counter()
    for event in payload:
        if not isinstance(event, dict):
            raise ValueError("Each event needs a date, category and count.")
        day, kind, count = event.get("date"), event.get("kind"), event.get("count")
        if (kind not in EVENT_KINDS or type(count) is not int or not 1 <= count <= 1_000_000
                or not isinstance(day, str) or len(day) != 10):
            raise ValueError("Choose a valid date, category and count.")
        parsed = date.fromisoformat(day)
        if day != parsed.isoformat():
            raise ValueError("Use dates in YYYY-MM-DD format.")
        totals[day, kind] += count
    return [(day, kind, count) for (day, kind), count in sorted(totals.items())]
