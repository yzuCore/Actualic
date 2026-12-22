"""Read the bot's database and music node on whichever computer they run on.

Studio imports this for a bot on this PC. For a bot on the server it sends this file over SSH, where it runs
once as the bot's own user and prints JSON. So it needs nothing from the rest of Studio, only ever reads, and
returns counts, automation rules and node readings: no messages, names or keys.
"""

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import urllib.request


def read_only(path):
    """Open an SQLite file without any chance of creating or changing it."""
    return closing(sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True, timeout=2))


def day_of(stamp):
    """A YYYY-MM-DD day from a Unix time or an ISO timestamp, or None."""
    if type(stamp) in (int, float) and 0 < stamp < 4_102_444_800:
        return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()
    if isinstance(stamp, str) and len(stamp) >= 10:
        # Moderation cases are stamped "2026-12-19 10:00:00 UTC"; others use ISO with Z or an offset.
        text = stamp.strip().removesuffix(" UTC").replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return None
        # Group every kind of time by its UTC day, the same as Unix times; a time without a zone is UTC.
        if moment.tzinfo is not None:
            moment = moment.astimezone(timezone.utc)
        return moment.date().isoformat()
    return None


INCIDENT_KINDS = (("recover", "recovery"), ("restor", "recovery"), ("backup", "recovery"),
                  ("quarantine", "moderation"), ("raid", "moderation"), ("nuke", "moderation"),
                  ("lockdown", "moderation"), ("panic", "moderation"), ("scam", "moderation"))
RECORD_KINDS = {"audit": "configuration", "infraction": "moderation", "note": "moderation",
                "appeal_open": "moderation", "appeal_review": "moderation", "verification": "moderation"}


def incident_kind(event):
    text = str(event or "").casefold()
    return next((kind for word, kind in INCIDENT_KINDS if word in text), "availability")


def bot_events(path):
    """Daily totals by category from the bot's database. Only counts leave this function."""
    totals, guilds = Counter(), set()
    with read_only(path) as db:
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "moderation_cases" in tables:
            for guild, payload in db.execute("SELECT guild, payload FROM moderation_cases"):
                try:
                    day = day_of(json.loads(payload).get("timestamp"))
                except (ValueError, AttributeError):
                    day = None
                if day:
                    totals[day, "moderation"] += 1
                    guilds.add(guild)
        if "ops_records" in tables:
            for guild, kind, created, value in db.execute("SELECT guild, kind, created, value FROM ops_records"):
                if kind == "incident":
                    try:
                        group = incident_kind(json.loads(value).get("event"))
                    except (ValueError, AttributeError, TypeError):
                        group = "availability"
                else:
                    group = RECORD_KINDS.get(kind)
                day = day_of(created)
                if group and day:
                    totals[day, group] += 1
                    guilds.add(guild)
    rows = [{"date": day, "kind": kind, "count": count} for (day, kind), count in sorted(totals.items())]
    return rows, len(guilds)


def bot_rules(path):
    """Automation rules saved for each server, as (server id, rules) pairs, busiest server first."""
    found = []
    with read_only(path) as db:
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "ops_settings" not in tables:
            return []
        for guild, value in db.execute("SELECT guild, value FROM ops_settings"):
            try:
                rules = json.loads(value).get("automation", {}).get("rules")
            except (ValueError, AttributeError):
                continue
            if isinstance(rules, list) and rules:
                found.append((str(guild), rules))
    return sorted(found, key=lambda item: -len(item[1]))


def node(root):
    """The music node's info and stats. Its password is used here and never returned."""
    from dotenv import dotenv_values

    keys = dotenv_values(Path(root) / "config" / ".env")
    if not keys.get("LAVALINK_PASSWORD"):
        raise LookupError("this bot has no music node set up")
    port = keys.get("ACTUALIC_LAVALINK_PORT") or ""
    if not port.isdecimal():
        # As in community/music.py: the bot's own node when it has one, otherwise Lavalink's usual port.
        port = "2334" if (Path(root) / "audio" / "Lavalink.jar").is_file() else "2333"
    found = {}
    for part in ("info", "stats"):
        request = urllib.request.Request(f"http://127.0.0.1:{port}/v4/{part}",
                                         headers={"Authorization": keys["LAVALINK_PASSWORD"]})
        with urllib.request.urlopen(request, timeout=4) as response:
            found[part] = json.loads(response.read(1024 * 1024))
    return found


def main(what, root):
    database = Path(root) / "runtime" / "actualic.sqlite3"
    read = {"events": lambda: bot_events(database), "rules": lambda: bot_rules(database), "node": lambda: node(root)}
    try:
        answer = {"data": read[what]()}
    except LookupError as error:
        answer = {"error": str(error)}
    except sqlite3.Error:
        answer = {"error": "the bot's database couldn't be read"}
    except OSError:
        answer = {"error": "the music node isn't answering" if what == "node" else "the bot's files couldn't be read"}
    print(json.dumps(answer))


if __name__ == "__main__":
    main(*sys.argv[1:3])
