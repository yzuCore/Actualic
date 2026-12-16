from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
from time import perf_counter

from core import metrics

from database.json_files import load_json as read_file, save_json as write_file

DATABASE = "actualic.sqlite3"
# Explicit list: never import secrets, arbitrary JSON files, or release configuration.
STATE_FILES = (
    "community_settings.json",
    "music_library.json",
    "data.json",
    "user_data.json",
    ".lastfm_sessions.json",
    "lastfm_settings.json",
    "anti_nuke_config.json",
    "archive_state.json",
    "exempt_data.json",
    "feature_state.json",
    "active_polls.json",
    "giveaways.json",
    "birthdays.json",
    "confessions.json",
    "social_feeds.json",
    "operator_badges.json",
    "passport.json",
    "guild_mixtape.json",
    "honeypot_settings.json",
    "honeypot_pending.json",
    "protection_settings.json",
    "panic_state.json",
    "quarantine_state.json",
    "recovery_state.json",
    "snipe_settings.json",
    "update_state.json",
    "whitelist_data.json",
)


# WAL lets readers (Who Knows, Wrapped, status) carry on while the listening index
# commits, instead of waiting for each write. Backups use SQLite's backup API, which
# copies a consistent snapshot in WAL mode too. Synchronous stays at SQLite's default
# FULL, so committed data survives power loss. ACTUALIC_SQLITE_JOURNAL=delete switches
# the file back to the original rollback journal, for example before a rollback.
JOURNAL_MODES = {"wal", "delete"}
_journal_ready = set()


def journal_mode():
    mode = os.environ.get("ACTUALIC_SQLITE_JOURNAL", "wal").strip().casefold()
    return mode if mode in JOURNAL_MODES else "wal"


def _set_journal(db, path):
    """Apply the journal mode once per database per process. It persists in the file."""
    mode = journal_mode()
    if (path, mode) in _journal_ready:
        return
    try:
        current = db.execute(f"PRAGMA journal_mode={mode}").fetchone()[0]
    except sqlite3.OperationalError:
        return  # Another connection is busy; the next connection tries again.
    if current == mode:
        _journal_ready.add((path, mode))


def _rows(name, value):
    if not isinstance(value, dict):
        raise ValueError(f"{name} must contain an object")
    for key, item in value.items():
        yield name, str(key), json.dumps(item, ensure_ascii=False, allow_nan=False)


def _initialize(db, root):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 1:
        return
    if version != 0:
        raise RuntimeError(
            "Unsupported Actualic database version. Check the bot version."
        )
    db.execute("BEGIN IMMEDIATE")
    # Another connection may have finished initialisation while this one waited.
    if db.execute("PRAGMA user_version").fetchone()[0] == 1:
        db.commit()
        return
    db.execute("""CREATE TABLE state (
        collection TEXT NOT NULL, record_key TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY (collection, record_key)
    ) WITHOUT ROWID""")
    legacy = root.parent / "legacy" if root.name == "runtime" else root
    for name in STATE_FILES:
        source = legacy / name
        if name == "data.json" and not source.exists():
            source = legacy / "json" / name
        db.executemany(
            "INSERT INTO state VALUES (?, ?, ?)", _rows(name, read_file(source))
        )
    db.execute("PRAGMA user_version = 1")
    db.commit()


@contextmanager
def _connection(root):
    started = perf_counter()
    try:
        with closing(sqlite3.connect(root / DATABASE, timeout=5)) as db, db:
            _initialize(db, root)
            _set_journal(db, root / DATABASE)
            yield db
    except sqlite3.Error as error:
        raise OSError(
            f"Actualic database operation failed ({error.sqlite_errorname})."
        ) from None
    finally:
        metrics.observe("sqlite", perf_counter() - started)


def add_column(db, table, column, declaration):
    """Add a missing column and return whether this call added it.

    Several connections can notice the gap at once, so the check is repeated once the write lock is held.
    """
    def missing():
        return column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}

    if not missing():
        return False
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
        if not missing():
            return False
    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
    return True


def load_json(path):
    path = Path(path)
    if path.name not in STATE_FILES:
        return read_file(path)
    if not path.parent.exists():
        return {}
    with _connection(path.parent) as db:
        records = db.execute(
            "SELECT record_key, value FROM state WHERE collection = ?", (path.name,)
        )
        return {key: json.loads(value) for key, value in records}


def get_record(path, key):
    path = Path(path)
    if path.name not in STATE_FILES:
        raise ValueError("Unknown SQLite collection")
    with _connection(path.parent) as db:
        row = db.execute(
            "SELECT value FROM state WHERE collection=? AND record_key=?",
            (path.name, str(key)),
        ).fetchone()
        return json.loads(row[0]) if row else None


def save_json(path, value):
    path = Path(path)
    if path.name not in STATE_FILES:
        return write_file(path, value)
    with _connection(path.parent) as db:
        db.execute("BEGIN IMMEDIATE")
        existing = dict(
            db.execute(
                "SELECT record_key, value FROM state WHERE collection = ?", (path.name,)
            )
        )
        changed = []
        for name, key, serialized in _rows(path.name, value):
            if existing.pop(key, None) != serialized:
                changed.append((name, key, serialized))
        db.executemany("INSERT OR REPLACE INTO state VALUES (?, ?, ?)", changed)
        db.executemany(
            "DELETE FROM state WHERE collection = ? AND record_key = ?",
            ((path.name, key) for key in existing),
        )


def update_record(path, key, transform):
    """Apply one record mutation to the committed value inside a SQLite transaction."""
    path = Path(path)
    if path.name not in STATE_FILES:
        raise ValueError("Unknown SQLite collection")
    identity = (path.name, str(key))
    with _connection(path.parent) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT value FROM state WHERE collection=? AND record_key=?", identity
        ).fetchone()
        value = transform(json.loads(row[0]) if row else None)
        if value is None:
            db.execute(
                "DELETE FROM state WHERE collection=? AND record_key=?", identity
            )
        else:
            db.execute(
                "INSERT INTO state VALUES(?,?,?) ON CONFLICT(collection,record_key) DO UPDATE SET value=excluded.value",
                (*identity, json.dumps(value, ensure_ascii=False, allow_nan=False)),
            )
    return value
