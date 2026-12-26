from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import urllib.request


def read_only(path):
    return closing(sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True, timeout=2))


def day_of(stamp):
    if type(stamp) in (int, float) and 0 < stamp < 4_102_444_800:
        return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()
    if isinstance(stamp, str) and len(stamp) >= 10:
        text = stamp.strip().removesuffix(" UTC").replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return None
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
    from dotenv import dotenv_values

    keys = dotenv_values(Path(root) / "config" / ".env")
    if not keys.get("LAVALINK_PASSWORD"):
        raise LookupError("this bot has no music node set up")
    port = keys.get("ACTUALIC_LAVALINK_PORT") or ""
    if not port.isdecimal():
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
