"""Where Studio's live data comes from: its settings, the bot's database, Last.fm, Lavalink and Discord.

Everything here only reads. Nothing writes to the bot's database, a Discord server or the music node.
Keys come from the bot's .env file and are only ever sent to the service they belong to. Studio never
shows them. Studio's own files (settings, the Last.fm cache and Atlas snapshots) live in runtime/studio,
which Git ignores.
"""

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request

from ecosystem.history import EVENT_KINDS, archive_store, listening_rows

AGENT = "ActualicStudio/1.0 (+https://github.com/yzuCore/Actualic-Bot)"
KEYS = ("DISCORD_TOKEN", "LASTFM_API_KEY", "LAVALINK_PASSWORD", "ACTUALIC_LAVALINK_PORT")
SETTINGS = ("lastfm_user", "database", "env_file", "lavalink", "guild")
LASTFM = "https://ws.audioscrobbler.com/2.0/"
DISCORD = "https://discord.com/api/v10"
LASTFM_USER = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,14}")
MAX_PLAYS = 100_000


class RemoteError(Exception):
    """A service answered with an error, or couldn't be reached. The message is safe to show."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def http_json(url, headers=None, timeout=8):
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json",
                                                   **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read(8 * 1024 * 1024))
    except urllib.error.HTTPError as error:
        try:
            body = json.loads(error.read(65_536))
        except ValueError:
            body = {}
        message = body.get("message") if isinstance(body, dict) else None
        raise RemoteError(str(message or f"HTTP {error.code}"), error.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise RemoteError(f"couldn't connect ({reason})") from None
    except ValueError:
        raise RemoteError("the answer wasn't JSON") from None


def read_only(path):
    """Open an SQLite file without any chance of creating or changing it."""
    return closing(sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True, timeout=2))


def day_of(stamp):
    """A YYYY-MM-DD day from a Unix time or an ISO timestamp, or None."""
    if type(stamp) in (int, float) and 0 < stamp < 4_102_444_800:
        return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()
    if isinstance(stamp, str) and len(stamp) >= 10:
        try:
            return datetime.fromisoformat(stamp.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            return None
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
                if group in EVENT_KINDS and day:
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


# Discord permissions, as bits, for the names Atlas understands.
BITS = {"administrator": 1 << 3, "manage_channels": 1 << 4, "view_channel": 1 << 10,
        "send_messages": 1 << 11, "connect": 1 << 20}
FLAGS = ("view_channel", "send_messages", "connect", "manage_channels")
KINDS = {0: "text", 5: "text", 15: "text", 16: "text", 2: "voice", 13: "voice"}


def unique(name, taken, fallback):
    name = (str(name or "").strip() or fallback)[:76]
    label, n = name, 2
    while label in taken:
        label, n = f"{name} ({n})", n + 1
    taken.add(label)
    return label


def discord_plan(guild_name, roles, channels, members, when):
    """Turn Discord's roles, channels and members into one Atlas snapshot.

    Atlas holds up to 50 roles and 200 channels: the @everyone role and roles named in channel
    overwrites come first, then the highest roles. Returns the snapshot and notes on anything left out.
    """
    notes = []
    everyone = next((role for role in roles if role.get("name") == "@everyone"), None)
    named = {str(o["id"]) for ch in channels for o in ch.get("permission_overwrites", []) if o.get("type") == 0}
    ranked = sorted((role for role in roles if role is not everyone),
                    key=lambda role: (str(role["id"]) not in named, -int(role.get("position", 0))))
    kept = ([everyone] if everyone else []) + ranked[: 50 - bool(everyone)]
    if len(kept) < len(roles):
        notes.append(f"{len(roles) - len(kept)} roles left out")
    taken = {"@everyone"}
    role_names = {str(role["id"]): ("@everyone" if role is everyone else unique(role.get("name"), taken, "role"))
                  for role in kept}
    member_names, member_roles = {}, {}
    for member in members[:100]:
        user = member.get("user", {})
        uid = str(user.get("id"))
        member_names[uid] = unique(member.get("nick") or user.get("global_name") or user.get("username"),
                                   taken, "member")
        member_roles[member_names[uid]] = [role_names[str(r)] for r in member.get("roles", []) if str(r) in role_names]
    categories = {str(ch["id"]): ch for ch in channels if ch.get("type") == 4}
    rooms, seen = [], set()

    def order(ch):
        parent = categories.get(str(ch.get("parent_id")))
        return (int(parent.get("position", 0)) if parent else -1, ch.get("type") in (2, 13), int(ch.get("position", 0)))

    usable = sorted((ch for ch in channels if ch.get("type") in KINDS), key=order)
    if len(usable) > 200:
        notes.append(f"{len(usable) - 200} channels left out")
    for ch in usable[:200]:
        parent = categories.get(str(ch.get("parent_id")))
        category = (str(parent.get("name") or "").strip()[:80] or "Category") if parent else "No category"
        kind = KINDS[ch["type"]]
        names = {name for c, name, k in seen if c == category and k == kind}
        name = unique(ch.get("name"), names, "channel")
        seen.add((category, name, kind))
        overwrites = {}
        for o in ch.get("permission_overwrites", []):
            target = (role_names if o.get("type") == 0 else member_names).get(str(o.get("id")))
            if target is None:
                continue
            allow, deny = int(o.get("allow", 0)), int(o.get("deny", 0))
            flags = {flag: True for flag in FLAGS if allow & BITS[flag]}
            flags.update({flag: False for flag in FLAGS if deny & BITS[flag]})
            if flags:
                overwrites[target] = flags
        rooms.append({"name": name, "category": category, "kind": kind, "overwrites": overwrites})
    snapshot = {
        "name": f"{when:%d %b %Y %H:%M}",
        "roles": {role_names[str(role["id"])]: [flag for flag in (*FLAGS, "administrator")
                                                if int(role.get("permissions", 0)) & BITS[flag]]
                  for role in kept},
        "members": member_roles,
        "channels": rooms,
    }
    return snapshot, notes


class Sources:
    """Studio's settings and the live sources they point to."""

    def __init__(self, root, home=None, environ=None, fetch=None):
        environ = os.environ if environ is None else environ
        self.root = Path(root)
        self.home = Path(home or self.root / "runtime" / "studio")
        self.environ = environ
        self.fetch = fetch or http_json
        self.settings = self.read_settings()

    # Settings --------------------------------------------------------------------------------------

    def read_settings(self):
        try:
            data = json.loads((self.home / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {key: value for key, value in data.items() if key in SETTINGS and isinstance(value, str) and value}

    def save(self, **changes):
        for key, value in changes.items():
            if key not in SETTINGS:
                raise KeyError(key)
            value = (value or "").strip()
            if value:
                self.settings[key] = value
            else:
                self.settings.pop(key, None)
        self.home.mkdir(parents=True, exist_ok=True)
        temporary = self.home / "settings.json.tmp"
        temporary.write_text(json.dumps(self.settings, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.home / "settings.json")

    def env_file(self):
        return Path(self.settings.get("env_file") or self.root / "config" / ".env").expanduser()

    def secrets(self):
        """The few keys Studio uses. The process environment wins over the file, as for the bot."""
        values = {}
        path = self.env_file()
        if path.is_file():
            from dotenv import dotenv_values

            values = {key: value for key, value in dotenv_values(path).items() if key in KEYS and value}
        values.update({key: self.environ[key] for key in KEYS if self.environ.get(key)})
        return values

    def database(self):
        """The bot's database, or None when it isn't there."""
        path = self.database_hint()
        return path if path.is_file() else None

    def database_hint(self):
        named = self.settings.get("database")
        return Path(named).expanduser() if named else self.root / "runtime" / "actualic.sqlite3"

    def lavalink_url(self):
        named = self.settings.get("lavalink")
        if named:
            return named.rstrip("/") if "://" in named else f"http://{named.rstrip('/')}"
        port = self.secrets().get("ACTUALIC_LAVALINK_PORT", "2333")
        return f"http://127.0.0.1:{port if port.isdecimal() else '2333'}"

    def connections(self):
        """What each source can reach right now, for the start screen and settings: (name, ok, detail)."""
        keys = self.secrets()
        database = self.database()
        user = self.settings.get("lastfm_user")
        guild = self.settings.get("guild")
        return [
            ("Bot database", database is not None,
             str(database) if database else f"not found at {self.database_hint()}"),
            ("Last.fm", bool(user and keys.get("LASTFM_API_KEY")),
             (f"{user}" if user else "no username yet")
             + ("" if keys.get("LASTFM_API_KEY") else " · no API key in .env")),
            ("Lavalink", bool(keys.get("LAVALINK_PASSWORD")),
             self.lavalink_url() + ("" if keys.get("LAVALINK_PASSWORD") else " · no password in .env")),
            ("Discord", bool(keys.get("DISCORD_TOKEN")),
             (f"server {guild}" if guild else "no server chosen yet")
             + ("" if keys.get("DISCORD_TOKEN") else " · no bot token in .env")),
        ]

    # Last.fm ---------------------------------------------------------------------------------------

    def lastfm_cache(self, user):
        return self.home / f"lastfm-{user.casefold()}.sqlite3"

    def cached_plays(self, user):
        path = self.lastfm_cache(user)
        if not path.is_file():
            return None
        try:
            return archive_store(path)
        except (sqlite3.Error, ValueError):
            return None

    def lastfm_sync(self, user, progress=None, pause=0.2):
        """Fetch new plays since the last sync into the local cache, and return every cached play."""
        if not LASTFM_USER.fullmatch(user or ""):
            raise ValueError("Last.fm usernames are 2–15 letters, digits, - or _.")
        key = self.secrets().get("LASTFM_API_KEY")
        if not key:
            raise LookupError("There's no LASTFM_API_KEY in the bot's .env file.")
        self.home.mkdir(parents=True, exist_ok=True)
        store = self.lastfm_cache(user)
        finished = store.with_suffix(".complete")  # written once the whole history has been fetched
        existing = self.cached_plays(user) or []
        # Until the first full sync finishes, fetch from the start again: plays already kept are skipped,
        # so an interrupted first sync can't leave a gap in the older history.
        since = existing[-1][0] + 1 if existing and finished.exists() else None
        room = MAX_PLAYS - (len(existing) if since else 0)
        page, pages, batch, total = 1, 1, [], len(existing)
        while room > 0:
            query = {"method": "user.getrecenttracks", "user": user, "api_key": key, "format": "json",
                     "limit": 200, "page": page}
            if since:
                query["from"] = since
            data = self.fetch(f"{LASTFM}?{urllib.parse.urlencode(query)}")
            if not isinstance(data, dict) or "recenttracks" not in data:
                raise RemoteError(str(data.get("message") if isinstance(data, dict) else "") or "unexpected answer")
            recent = data["recenttracks"]
            tracks = recent.get("track", [])
            tracks = [tracks] if isinstance(tracks, dict) else tracks
            try:
                pages = max(1, int(recent.get("@attr", {}).get("totalPages", 1)))
            except (TypeError, ValueError):
                pages = 1
            rows = listening_rows({"recenttracks": {"track": tracks}})[:room]
            batch += rows
            room -= len(rows)
            total += len(rows)
            if progress:
                progress(page, pages, total)
            if len(batch) >= 5_000:  # save as we go, so a long first sync isn't lost if it stops
                archive_store(store, batch)
                batch = []
            if page >= pages or not tracks:
                break
            page += 1
            time.sleep(pause)
        rows = archive_store(store, batch)
        finished.touch()
        return rows

    # Lavalink --------------------------------------------------------------------------------------

    def lavalink(self):
        """Info and stats from the node. Returns a Frequencies report and the raw stats for charts."""
        password = self.secrets().get("LAVALINK_PASSWORD")
        if not password:
            raise LookupError("There's no LAVALINK_PASSWORD in the bot's .env file.")
        url, headers = self.lavalink_url(), {"Authorization": password}
        info = self.fetch(f"{url}/v4/info", headers, timeout=3)
        stats = self.fetch(f"{url}/v4/stats", headers, timeout=3)
        if not isinstance(info, dict) or not isinstance(stats, dict):
            raise RemoteError("the node's answer wasn't what Lavalink sends")
        return {"info": info, "stats": stats, "queue": []}, stats

    # Discord ---------------------------------------------------------------------------------------

    def discord(self, path):
        token = self.secrets().get("DISCORD_TOKEN")
        if not token:
            raise LookupError("There's no DISCORD_TOKEN in the bot's .env file.")
        return self.fetch(f"{DISCORD}{path}", {"Authorization": f"Bot {token}"}, timeout=10)

    def discord_guilds(self):
        guilds = self.discord("/users/@me/guilds")
        return [(str(g["id"]), str(g.get("name") or g["id"])) for g in guilds if isinstance(g, dict) and "id" in g]

    def atlas_file(self, guild):
        return self.home / f"atlas-{int(guild)}.json"

    def saved_snapshots(self, guild):
        """The snapshots saved for a server, oldest first, and its name."""
        try:
            data = json.loads(self.atlas_file(guild).read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None, []
        return data.get("name"), data.get("snapshots", [])

    def snapshot_guild(self, guild, now=None):
        """Read one server's roles and channels from Discord and save them as a new snapshot."""
        guild = str(int(guild))
        info = self.discord(f"/guilds/{guild}")
        roles = self.discord(f"/guilds/{guild}/roles")
        channels = self.discord(f"/guilds/{guild}/channels")
        people = sorted({str(o["id"]) for ch in channels for o in ch.get("permission_overwrites", [])
                         if o.get("type") == 1})
        members = []
        for uid in people[:100]:
            try:
                members.append(self.discord(f"/guilds/{guild}/members/{uid}"))
            except RemoteError:
                continue  # someone who has left: their overwrite no longer applies to anyone
        snapshot, notes = discord_plan(info.get("name"), roles, channels, members,
                                       now or datetime.now().astimezone())
        _, kept = self.saved_snapshots(guild)
        kept = [old for old in kept if old.get("name") != snapshot["name"]] + [snapshot]
        self.home.mkdir(parents=True, exist_ok=True)
        temporary = self.atlas_file(guild).with_suffix(".tmp")
        temporary.write_text(json.dumps({"name": info.get("name"), "snapshots": kept[-12:]}, ensure_ascii=False),
                             encoding="utf-8")
        temporary.replace(self.atlas_file(guild))
        return str(info.get("name") or guild), kept[-12:], notes
