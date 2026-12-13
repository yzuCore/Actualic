"""Indexed case records; legacy import and completion marker commit together."""

import json
from .storage import _connection


def prepare(db, *, writing=False):
    if (
        not writing
        and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='moderation_cases'"
        ).fetchone()
    ):
        return
    db.execute("BEGIN IMMEDIATE")
    db.execute("CREATE TABLE IF NOT EXISTS migrations(name TEXT PRIMARY KEY)")
    if db.execute("SELECT 1 FROM migrations WHERE name='cases-v1'").fetchone():
        return
    db.execute("""CREATE TABLE moderation_cases(
        guild TEXT, member TEXT, number INTEGER, payload TEXT NOT NULL,
        PRIMARY KEY(guild,member,number)) WITHOUT ROWID""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS moderation_history ON moderation_cases(guild,json_extract(payload,'$.timestamp') DESC,number DESC)"
    )
    row = db.execute(
        "SELECT value FROM state WHERE collection='data.json' AND record_key='guild_cases'"
    ).fetchone()
    for guild, members in (json.loads(row[0]) if row else {}).items():
        for member, records in members.items():
            db.executemany(
                "INSERT INTO moderation_cases VALUES(?,?,?,?)",
                [
                    (guild, member, record["case_id"], json.dumps(record))
                    for record in records
                ],
            )
    db.execute("INSERT INTO migrations VALUES('cases-v1')")
    db.execute(
        "DELETE FROM state WHERE collection='data.json' AND record_key='guild_cases'"
    )


def read(root, guild, member=None, *, limit=100):
    with _connection(root) as db:
        prepare(db)
        if member is None:
            rows = db.execute(
                "SELECT member,payload FROM moderation_cases WHERE guild=? ORDER BY json_extract(payload,'$.timestamp') DESC,number DESC,member LIMIT ?",
                (str(guild), limit),
            )
            return [dict(json.loads(payload), member=uid) for uid, payload in rows]
        rows = db.execute(
            "SELECT payload FROM moderation_cases WHERE guild=? AND member=? ORDER BY number",
            (str(guild), str(member)),
        )
        return [json.loads(row[0]) for row in rows]


def history_page(root, guild, member, before=None, action=None):
    """Read at most eight cases using the existing composite primary key."""
    with _connection(root) as db:
        prepare(db)
        query = "SELECT number,payload FROM moderation_cases WHERE guild=? AND member=?"
        args = [str(guild), str(member)]
        if before is not None:
            query += " AND number<?"
            args.append(before)
        if action:
            query += " AND instr(lower(coalesce(json_extract(payload,'$.action'),json_extract(payload,'$.severity'),'')),?)>0"
            args.append(action)
        rows = db.execute(query + " ORDER BY number DESC LIMIT 9", args).fetchall()
        return [json.loads(payload) for _, payload in rows[:8]], (
            rows[7][0] if len(rows) > 8 else None
        )


def find_operation(root, guild, member, operation):
    with _connection(root) as db:
        prepare(db)
        row = db.execute(
            """SELECT payload FROM moderation_cases WHERE guild=? AND member=?
               AND json_extract(payload,'$.operation_id')=? LIMIT 1""",
            (str(guild), str(member), operation),
        ).fetchone()
        return json.loads(row[0]) if row else None


def append(root, guild, member, case):
    with _connection(root) as db:
        prepare(db, writing=True)
        _insert(db, guild, member, case)
    return case


def _insert(db, guild, member, case):
    pair = (str(guild), str(member))
    case["case_id"] = db.execute(
        "SELECT coalesce(max(number),0)+1 FROM moderation_cases WHERE guild=? AND member=?",
        pair,
    ).fetchone()[0]
    db.execute(
        "INSERT INTO moderation_cases VALUES(?,?,?,?)",
        (*pair, case["case_id"], json.dumps(case)),
    )


def append_with_stats(root, record):
    guild, member = str(record["guild_id"]), str(record["member"])
    case = dict(record["case"], operation_id=record["id"])
    with _connection(root) as db:
        prepare(db, writing=True)
        existing = db.execute(
            """SELECT number FROM moderation_cases WHERE guild=? AND member=?
            AND json_extract(payload,'$.operation_id')=?""",
            (guild, member, record["id"]),
        ).fetchone()
        if existing:
            return existing[0]
        _insert(db, guild, member, case)
        row = db.execute(
            "SELECT value FROM state WHERE collection='data.json' AND record_key='moderator_stats'"
        ).fetchone()
        counters = json.loads(row[0]) if row else {}
        stats = counters.setdefault(guild, {}).setdefault(str(case["moderator_id"]), {})
        for counter in record["counters"]:
            stats[counter] = stats.get(counter, 0) + 1
        db.execute(
            "INSERT OR REPLACE INTO state VALUES ('data.json','moderator_stats',?)",
            (json.dumps(counters),),
        )
    return case["case_id"]


def search_reasons(root, guild, query, limit=20):
    """Search only this guild's records and keep the response bounded."""
    with _connection(root) as db:
        prepare(db)
        rows = db.execute(
            """SELECT member,number,payload FROM moderation_cases
               WHERE guild=? AND instr(lower(json_extract(payload,'$.reason')),lower(?))>0
               ORDER BY json_extract(payload,'$.timestamp') DESC,member,number DESC LIMIT ?""",
            (str(guild), query, limit),
        )
        return [
            (member, number, json.loads(payload)) for member, number, payload in rows
        ]


def edit_reason(root, guild, member, number, actor, reason, timestamp):
    with _connection(root) as db:
        prepare(db, writing=True)
        key = (str(guild), str(member), number)
        row = db.execute(
            "SELECT payload FROM moderation_cases WHERE guild=? AND member=? AND number=?",
            key,
        ).fetchone()
        if row is None:
            return False
        payload = json.loads(row[0])
        db.execute("""CREATE TABLE IF NOT EXISTS moderation_case_edits(
            id INTEGER PRIMARY KEY,guild TEXT,member TEXT,number INTEGER,actor TEXT,
            changed TEXT,prior_reason TEXT,new_reason TEXT)""")
        db.execute(
            "INSERT INTO moderation_case_edits(guild,member,number,actor,changed,prior_reason,new_reason) VALUES(?,?,?,?,?,?,?)",
            (*key, str(actor), timestamp, payload.get("reason"), reason),
        )
        payload["reason"] = reason
        db.execute(
            "UPDATE moderation_cases SET payload=? WHERE guild=? AND member=? AND number=?",
            (json.dumps(payload), *key),
        )
        return True


CASE_HISTORY_RETENTION_DAYS = 365


def prune_case_history(root, before):
    with _connection(root) as db:
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='moderation_case_edits'"
        ).fetchone():
            db.execute("DELETE FROM moderation_case_edits WHERE changed<?", (before,))


def read_edit_history(root, guild, member, number, before):
    with _connection(root) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='moderation_case_edits'"
        ).fetchone():
            return []
        return db.execute(
            """SELECT actor,changed,prior_reason,new_reason FROM moderation_case_edits
            WHERE guild=? AND member=? AND number=? AND changed>=? ORDER BY id DESC LIMIT 31""",
            (str(guild), str(member), number, before),
        ).fetchall()
