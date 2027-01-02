import hashlib
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

FRESH = 7 * 86_400
MAX_REVIEWS = 5_000
MAX_HISTORY = 10_000
MAX_WORDS = 200
DAY = 86_400
FEED = ("etag", "fetched", "tried", "problem", "entries")
FACTS = ("newest", "unreadable")
LINKED = ("{p}reviews r LEFT JOIN {p}history h ON h.id = (SELECT MAX(id) FROM {p}history WHERE scope=r.scope AND "
          "kind=r.kind AND value=r.value AND made=r.made)")


def mark(text):
    return hashlib.sha256(text.encode()).digest()[:16]


def tidy(words):
    if words is not None and not isinstance(words, str):
        raise ValueError("Who decided and why are words.")
    return " ".join((words or "").split())[:MAX_WORDS] or None


class Store:
    def __init__(self, path, *, prefix="", clock=time.time):
        if prefix and not prefix.isidentifier():
            raise ValueError("A prefix is letters, numbers and underscores.")
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.p, self.clock, self.lock = prefix, clock, threading.RLock()
        self.db = sqlite3.connect(path, timeout=10, check_same_thread=False, isolation_level=None)
        for statement in (
            "CREATE TABLE IF NOT EXISTS {p}phish(mark BLOB PRIMARY KEY, id INTEGER NOT NULL, target TEXT) WITHOUT ROWID",
            "CREATE TABLE IF NOT EXISTS {p}feed(name TEXT PRIMARY KEY, etag TEXT, fetched REAL, tried REAL, problem TEXT, "
            "entries INTEGER)",
            "CREATE TABLE IF NOT EXISTS {p}reviews(scope TEXT, kind TEXT, value TEXT, scam INTEGER, made REAL, "
            "PRIMARY KEY(scope, kind, value)) WITHOUT ROWID",
            "CREATE TABLE IF NOT EXISTS {p}facts(name TEXT PRIMARY KEY, fetched REAL, newest REAL, unreadable INTEGER)",
            "CREATE TABLE IF NOT EXISTS {p}history(id INTEGER PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL, "
            "value TEXT NOT NULL, decision TEXT NOT NULL, made REAL NOT NULL, until REAL, by TEXT, why TEXT)",
            "CREATE INDEX IF NOT EXISTS {p}history_subject ON {p}history(scope, kind, value, made)",
        ):
            self.db.execute(statement.format(p=self.p))

    def close(self):
        with self.lock:
            self.db.close()

    @contextmanager
    def changing(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")

    def run(self, sql, *values, many=None):
        sql = sql.format(p=self.p, linked=LINKED.format(p=self.p))
        return self.db.execute(sql, values) if many is None else self.db.executemany(sql, many)

    def one(self, sql, *values):
        with self.lock:
            return self.run(sql, *values).fetchone()

    def feed(self):
        with self.lock:
            row = self.one("SELECT etag, fetched, tried, problem, entries FROM {p}feed WHERE name='phishtank'")
            state = dict(zip(FEED, row or (None, None, None, None, 0), strict=True))
            facts = self.one("SELECT newest, unreadable FROM {p}facts WHERE name='phishtank' AND fetched IS ?", state["fetched"])
            return state | dict(zip(FACTS, facts or (None, 0), strict=True))

    def note(self, **changes):
        with self.changing():
            state = self.feed() | changes
            self.run("INSERT OR REPLACE INTO {p}feed VALUES ('phishtank', ?, ?, ?, ?, ?)", *(state[name] for name in FEED))
            self.run("INSERT OR REPLACE INTO {p}facts VALUES ('phishtank', ?, ?, ?)", state["fetched"],
                     *(state[name] for name in FACTS))

    def replace_phish(self, pages):
        with self.changing():
            self.run("DELETE FROM {p}phish")
            self.run("INSERT OR IGNORE INTO {p}phish VALUES (?,?,?)", many=((mark(key), *rest) for key, *rest in pages))

    def fresh(self):
        state, now = self.feed(), self.clock()
        if state["fetched"] is None or now - state["fetched"] >= FRESH:
            return False
        return state["newest"] is None or now - state["newest"] < FRESH

    def phish(self, key):
        return self.one("SELECT id, target FROM {p}phish WHERE mark=?", mark(key))

    def review(self, scope, kind, value, scam, *, by=None, why=None, days=None):
        if days is not None and (isinstance(days, bool) or not isinstance(days, (int, float)) or not 0 < days <= 3_650):
            raise ValueError("A decision can last from a moment up to 3,650 days.")
        by, why = tidy(by), tidy(why)
        with self.changing():
            now = self.clock()
            self.expire(scope, now)
            known = self.one("SELECT 1 FROM {p}reviews WHERE scope=? AND kind=? AND value=?", scope, kind, value)
            if not known and self.one("SELECT COUNT(*) FROM {p}reviews WHERE scope=?", scope)[0] >= MAX_REVIEWS:
                raise ValueError(f"A scope can keep {MAX_REVIEWS:,} decisions.")
            self.run("INSERT OR REPLACE INTO {p}reviews VALUES (?,?,?,?,?)", scope, kind, value, bool(scam), now)
            until = None if days is None else now + days * DAY
            self.remember(scope, kind, value, "scam" if scam else "fine", now, until, by, why)

    def remember(self, scope, kind, value, decision, now, until=None, by=None, why=None):
        self.run("INSERT INTO {p}history(scope, kind, value, decision, made, until, by, why) VALUES (?,?,?,?,?,?,?,?)",
                 scope, kind, value, decision, now, until, by, why)
        self.run("DELETE FROM {p}history WHERE scope=? AND id <= (SELECT id FROM {p}history WHERE scope=? ORDER BY id DESC "
                 "LIMIT 1 OFFSET ?) AND NOT EXISTS (SELECT 1 FROM {p}reviews r WHERE r.scope={p}history.scope AND "
                 "r.kind={p}history.kind AND r.value={p}history.value AND r.made={p}history.made)", scope, scope, MAX_HISTORY)

    def expire(self, scope, now):
        for kind, value in self.run("SELECT r.kind, r.value FROM {linked} WHERE r.scope=? AND h.until <= ?",
                                    scope, now).fetchall():
            self.run("DELETE FROM {p}reviews WHERE scope=? AND kind=? AND value=?", scope, kind, value)
            self.remember(scope, kind, value, "expired", now)

    def decision(self, scope, keys, sites):
        with self.lock:
            for kind, value in (*(("page", key) for key in keys), *(("site", name) for name in sites)):
                row = self.one("SELECT r.scam FROM {linked} WHERE r.scope=? AND r.kind=? AND r.value=? AND "
                               "(h.until IS NULL OR h.until > ?)", scope, kind, value, self.clock())
                if row:
                    return bool(row[0]), kind
        return None, None

    def decided(self, scope, key, sites):
        return self.decision(scope, (key,), sites)[0]

    def reviews(self, scope):
        with self.lock:
            rows = self.run("SELECT r.kind, r.value, r.scam, r.made, h.until, h.by, h.why FROM {linked} "
                            "WHERE r.scope=? AND (h.until IS NULL OR h.until > ?) ORDER BY r.made DESC, r.value",
                            scope, self.clock()).fetchall()
        return [dict(zip(("kind", "value", "scam", "made", "until", "by", "why"), row, strict=True)) | {"scam": bool(row[2])}
                for row in rows]

    def history(self, scope, most=100):
        with self.changing():
            self.expire(scope, self.clock())
            rows = self.run("SELECT kind, value, decision, made, until, by, why FROM {p}history WHERE scope=? "
                            "ORDER BY id DESC LIMIT ?", scope, most).fetchall()
        return [dict(zip(("kind", "value", "decision", "made", "until", "by", "why"), row, strict=True)) for row in rows]

    def undo(self, scope, kind, value, *, by=None, why=None):
        by, why = tidy(by), tidy(why)
        with self.changing():
            self.expire(scope, self.clock())
            gone = self.run("DELETE FROM {p}reviews WHERE scope=? AND kind=? AND value=?", scope, kind, value).rowcount > 0
            if gone:
                self.remember(scope, kind, value, "undone", self.clock(), None, by, why)
            return gone

    def forget(self, scope):
        with self.changing():
            self.run("DELETE FROM {p}history WHERE scope=?", scope)
            return self.run("DELETE FROM {p}reviews WHERE scope=?", scope).rowcount
