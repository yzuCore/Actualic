"""Transactional, guild-scoped storage for staff operations."""

import asyncio
import json
import logging
import time

from database.storage import _connection

LOG = logging.getLogger(__name__)

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS ops_settings(
        guild INTEGER PRIMARY KEY, value TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS ops_records(
        id INTEGER PRIMARY KEY, guild INTEGER NOT NULL, kind TEXT NOT NULL,
        actor INTEGER, subject INTEGER, created INTEGER NOT NULL,
        expires INTEGER, value TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ops_scope ON ops_records(guild,kind,id DESC)",
    "CREATE INDEX IF NOT EXISTS ops_subject ON ops_records(guild,kind,subject)",
    "CREATE INDEX IF NOT EXISTS ops_expiry ON ops_records(expires) WHERE expires IS NOT NULL",
    """CREATE UNIQUE INDEX IF NOT EXISTS ops_one_open ON ops_records(guild,kind,subject)
       WHERE kind IN ('shift_open','appeal_open')""",
)


# Keep text, destinations, identities, role grants and automation rules out of snapshots.
HISTORY_FIELDS = {
    "scam": {"enabled", "mode", "punish", "punish_seconds"},
    "staff": {"enabled", "infraction_days"},
    "incidents": {"enabled"},
    "appeals": {"enabled"},
    "verification": {"enabled", "min_days", "method", "review"},  # Role, extra and lobby are IDs, kept out of history.
}


def safe_history(section, before, after):
    if not isinstance(before, dict) or not isinstance(after, dict):
        return {}, {}
    keys = HISTORY_FIELDS.get(section, set())
    keys = {key for key in keys if before.get(key) != after.get(key)}
    return (
        {key: before[key] for key in keys if key in before},
        {key: after[key] for key in keys if key in after},
    )


def event(db, guild, kind, actor, subject, value, days=None):
    now = int(time.time())
    return db.execute(
        "INSERT INTO ops_records(guild,kind,actor,subject,created,expires,value) VALUES(?,?,?,?,?,?,?)",
        (
            guild,
            kind,
            actor,
            subject,
            now,
            now + days * 86400 if days else None,
            json.dumps(value),
        ),
    ).lastrowid


def decode(row):
    return dict(
        id=row[0],
        kind=row[1],
        actor=str(row[2]) if row[2] else None,
        subject=str(row[3]) if row[3] else None,
        created=row[4],
        details=json.loads(row[5]),
    )


class OpsStore:
    def __init__(self, root):
        self.root = root
        self.settings = {}
        self.writer = asyncio.Lock()

    def initialize(self):
        with _connection(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            for statement in SCHEMA:
                db.execute(statement)
            return {
                gid: json.loads(value)
                for gid, value in db.execute("SELECT guild,value FROM ops_settings")
            }

    async def start(self):
        self.settings = await asyncio.to_thread(self.initialize)

    def _run(self, fn, write):
        with _connection(self.root) as db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            return fn(db)

    async def read(self, fn):
        return await asyncio.to_thread(self._run, fn, False)

    async def write(self, fn, *, publish=None):
        async def commit():
            result = await asyncio.to_thread(self._run, fn, True)
            if publish is not None:
                publish(result)
            return result

        async with self.writer:
            work = asyncio.create_task(commit())
            try:
                return await asyncio.shield(work)
            except asyncio.CancelledError:
                # Keep the lock until the thread commits and the cache catches up,
                # even if the caller is cancelled again during shutdown.
                while not work.done():
                    try:
                        await asyncio.shield(work)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                if not work.cancelled() and work.exception() is not None:
                    LOG.warning("Staff operations write failed after cancellation.")
                raise

    async def configure(self, guild, actor, key, value, guard):
        def commit(db):
            row = db.execute(
                "SELECT value FROM ops_settings WHERE guild=?", (guild,)
            ).fetchone()
            current = json.loads(row[0]) if row else {}
            guard(current)
            prior = current.get(key)
            current[key] = (
                dict(current.get(key, {}), **value)
                if isinstance(value, dict)
                else value
            )
            db.execute(
                "INSERT INTO ops_settings VALUES (?,?) ON CONFLICT(guild) DO UPDATE SET value=excluded.value",
                (guild, json.dumps(current)),
            )
            before, after = safe_history(key, prior, current[key])
            event(
                db,
                guild,
                "audit",
                actor,
                None,
                {
                    "setting": key,
                    "fields": sorted(value) if isinstance(value, dict) else [],
                    **({"before": before, "after": after} if after else {}),
                },
                current.get("retention", 90),
            )
            return current

        def publish(current):
            self.settings[guild] = current

        await self.write(commit, publish=publish)

    async def records(self, guild, kinds, *, limit=50, record_id=None):
        if not kinds:
            return []
        placeholders = ",".join("?" for _ in kinds)
        match_id = "AND id=?" if record_id is not None else ""
        parameters = (record_id,) if record_id is not None else ()
        return await self.read(
            lambda db: [
                decode(row)
                for row in db.execute(
                    f"""SELECT id,kind,actor,subject,created,value FROM ops_records
                WHERE guild=? AND kind IN ({placeholders}) {match_id}
                AND (expires IS NULL OR expires>?) ORDER BY created DESC,id DESC LIMIT ?""",
                    (guild, *kinds, *parameters, int(time.time()), limit),
                )
            ]
        )

    async def sweep(self):
        await self.write(
            lambda db: db.execute(
                "DELETE FROM ops_records WHERE expires<=?", (int(time.time()),)
            )
        )
