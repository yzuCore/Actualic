import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from .pictures import PRINT, alike

KEEP_DAYS = 90
MOST_PER_SCOPE = 1_000
DAY = 86_400

TABLES = """
CREATE TABLE IF NOT EXISTS {pictures} (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, sha BLOB NOT NULL, prints BLOB NOT NULL, hit BLOB NOT NULL,
    category TEXT NOT NULL, correct INTEGER, created INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS {pictures}_scope ON {pictures} (scope, created);
CREATE TABLE IF NOT EXISTS {counts} (
    scope TEXT NOT NULL, day INTEGER NOT NULL, name TEXT NOT NULL, amount REAL NOT NULL,
    PRIMARY KEY (scope, day, name)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS {details} (
    id TEXT PRIMARY KEY, reviewed INTEGER, frames INTEGER, complete INTEGER, frame INTEGER) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS {models} (id TEXT PRIMARY KEY, models TEXT NOT NULL) WITHOUT ROWID;
"""
ALL_TIME = 0


class Store:
    def __init__(self, path, *, prefix="", journal="wal", clock=time.time):
        if not re.fullmatch(r"[a-z_]*", prefix) or journal not in ("wal", "delete"):
            raise ValueError("A prefix is lower-case letters and underscores. The journal is wal or delete.")
        self.clock, self.lock, self.tidied = clock, threading.Lock(), 0
        self.tables = {name: prefix + name for name in ("pictures", "counts", "details", "models")}
        new = str(path) != ":memory:" and not Path(path).exists()
        if new:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
        self.db.execute(f"PRAGMA journal_mode={journal}")
        self.db.executescript(TABLES.format(**self.tables))
        if new and os.name == "posix":
            os.chmod(path, 0o600)
        self.tidy()

    def run(self, statement, values=()):
        return self.db.execute(statement.format(**self.tables), values)

    def close(self):
        with self.lock:
            self.db.close()

    def tidy(self):
        now = int(self.clock())
        self.tidied = now
        with self.lock, self.db:
            self.run("DELETE FROM {pictures} WHERE created < ?", (now - KEEP_DAYS * DAY,))
            self.run("DELETE FROM {counts} WHERE day != ? AND day < ?", (ALL_TIME, now // DAY - KEEP_DAYS))
            self.drop_details()

    def drop_details(self):
        self.run("DELETE FROM {details} WHERE id NOT IN (SELECT id FROM {pictures})")
        self.run("DELETE FROM {models} WHERE id NOT IN (SELECT id FROM {pictures})")

    def match(self, scope, sha, prints=b""):
        with self.lock:
            rows = self.run("SELECT correct, category, id, sha, prints, hit FROM {pictures} WHERE scope = ? "
                            "AND correct IS NOT NULL ORDER BY created DESC, rowid DESC", (scope,)).fetchall()
        for correct, category, name, known, _, _ in rows:
            if known == sha:
                return bool(correct), category, name
        if not prints:
            return None
        bad = [row for row in rows if row[0]]
        if bad:
            seen = alike(prints, b"".join(row[5] for row in bad)).any(axis=0)
            if seen.any():
                _, category, name, *_ = bad[int(seen.argmax())]
                return True, category, name
        for correct, category, name, _, whole, _ in rows:
            if not correct and alike(prints, whole).any(axis=1).all():
                return False, category, name
        return None

    def about(self, name):
        with self.lock:
            row = self.run("SELECT frames, complete, frame FROM {details} WHERE id = ? AND frames IS NOT NULL",
                           (name,)).fetchone()
        return row and (row[0], bool(row[1]), row[2])

    def describe(self, name, frames, complete, frame=None):
        with self.lock, self.db:
            self.run("INSERT INTO {details} VALUES (?, NULL, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                     "frames = excluded.frames, complete = excluded.complete, frame = excluded.frame",
                     (name, frames, int(complete), frame))

    def remember(self, scope, sha, prints, hit, category, *, frames=1, complete=True, frame=0, models=None):
        name, now = secrets.token_hex(8), int(self.clock())
        with self.lock, self.db:
            self.run("INSERT INTO {pictures} VALUES (?, ?, ?, ?, ?, ?, NULL, ?)",
                     (name, scope, sha, prints, prints[hit * PRINT:(hit + 1) * PRINT], category, now))
            self.run("DELETE FROM {pictures} WHERE scope = ? AND id NOT IN (SELECT id FROM {pictures} WHERE scope = ? "
                     "ORDER BY created DESC, rowid DESC LIMIT ?)", (scope, scope, MOST_PER_SCOPE))
            if models:
                self.run("INSERT INTO {models} VALUES (?, ?)", (name, " ".join(f"{one}:{models[one]}" for one in sorted(models))))
            self.drop_details()
        self.describe(name, frames, complete, frame)
        return name

    def review(self, scope, name, correct):
        with self.lock, self.db:
            row = self.run("SELECT correct, category, reviewed FROM {pictures} LEFT JOIN {details} USING (id) "
                           "WHERE id = ? AND scope = ?", (name, scope)).fetchone()
            if row is None:
                return False
            before, category, day = row
            if before is not None and bool(before) == bool(correct):
                return True
            self.run("UPDATE {pictures} SET correct = ? WHERE id = ?", (int(bool(correct)), name))
            changes = {self.outcome(correct): 1, f"{self.outcome(correct)}_{category}": 1}
            if before is None:
                day = self.today()
                self.run("INSERT INTO {details} (id, reviewed) VALUES (?, ?) ON CONFLICT (id) DO UPDATE SET "
                         "reviewed = excluded.reviewed", (name, day))
            else:
                changes |= {self.outcome(before): -1, f"{self.outcome(before)}_{category}": -1}
            self.add(scope, changes, day)
        return True

    @staticmethod
    def outcome(correct):
        return "confirmed" if correct else "dismissed"

    def today(self):
        return int(self.clock()) // DAY

    def add(self, scope, changes, day):
        for name, amount in changes.items():
            for when in (ALL_TIME, day) if day is not None else (ALL_TIME,):
                self.run("INSERT INTO {counts} VALUES (?, ?, ?, ?) ON CONFLICT (scope, day, name) "
                         "DO UPDATE SET amount = amount + excluded.amount", (scope, when, name, amount))

    def count(self, scope, **changes):
        if int(self.clock()) - self.tidied > DAY:
            self.tidy()
        with self.lock, self.db:
            self.add(scope, changes, self.today())

    def stats(self, scope=None, days=None):
        where, values = ["day = ?"], [ALL_TIME]
        if days is not None:
            where, values = ["day > ?", "day != ?"], [self.today() - days, ALL_TIME]
        if scope is not None:
            where.append("scope = ?")
            values.append(scope)
        statement = "SELECT name, SUM(amount) FROM {counts} WHERE " + " AND ".join(where) + " GROUP BY name"  # noqa: S608
        with self.lock:
            found = dict(self.run(statement, values))
        total = {name: found.pop(name, 0) for name in ("scanned", "flagged", "review", "confirmed", "dismissed")}
        total = {name: round(amount) for name, amount in (total | found).items() if name != "ms"}
        reviewed = total["confirmed"] + total["dismissed"]
        total["average_ms"] = round(found.get("ms", 0) / total["scanned"], 1) if total["scanned"] else None
        total["correct_flags"] = round(total["confirmed"] / reviewed, 3) if reviewed else None
        return total

    def accuracy(self, scope=None):
        where, values = ("", ()) if scope is None else (" AND scope = ?", (scope,))
        with self.lock:
            rows = self.run("SELECT category, COALESCE(models, ''), SUM(correct), COUNT(*) FROM {pictures} LEFT JOIN {models} "  # noqa: S608
                            "USING (id) WHERE correct IS NOT NULL" + where + " GROUP BY 1, 2 ORDER BY 1, 2", values).fetchall()
        return [{"category": category, "models": dict(one.split(":") for one in models.split()), "confirmed": right,
                 "dismissed": total - right} for category, models, right, total in rows]

    def forget(self, scope, name=None):
        with self.lock, self.db:
            where, values = ("scope = ?", (scope,)) if name is None else ("scope = ? AND id = ?", (scope, name))
            gone = self.run("DELETE FROM {pictures} WHERE " + where, values).rowcount  # noqa: S608
            self.drop_details()
            if name is None:
                self.run("DELETE FROM {counts} WHERE scope = ?", (scope,))
            return gone

    def backup(self, path):
        with self.lock, closing(sqlite3.connect(str(path))) as copy:
            self.db.backup(copy)
