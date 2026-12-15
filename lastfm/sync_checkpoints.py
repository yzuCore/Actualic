"""Persistent checkpoints for bounded Last.fm history imports."""

import hashlib
import json
import time

from database.storage import _connection
from lastfm.lastfm_client import LastFmError

REVIEW_INTERVAL = 7 * 86400
REVIEW_WINDOW = 30 * 86400
# Cursor pages are always counted in 100-scrobble units, the original page size, so
# older builds resume at the right offset after a rollback. A lane fetches larger
# pages (Last.fm honours up to 1000, tested live) and advances several units at once.
UNIT = 100
PAGE_SIZES = (1000, 200, 100)  # Tried in order after 0, 1-2 and 3+ consecutive failures.
DOWNGRADE_AFTER = 3  # Failures before an unfinished large-page lane restarts smaller.
LANE_COLUMNS = {"history": "history", "recent": "recent"}


def add_column(db, table, column, declaration):
    known = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    if column not in known:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def preferred_size(failures):
    return PAGE_SIZES[0] if not failures else PAGE_SIZES[1] if failures < DOWNGRADE_AFTER else UNIT


def lane_position(checkpoint, lane):
    """Return (unit page, page size) for a lane."""
    if lane == "review":
        return checkpoint["review"][2], checkpoint.get("review_size", UNIT)
    return checkpoint[f"{lane}_page"], checkpoint.get(f"{lane}_size", UNIT)


def request_page(unit_page, size):
    step = size // UNIT
    if size % UNIT or step < 1 or (unit_page - 1) % step:
        raise LastFmError("The saved import position does not match its page size.")
    return (unit_page - 1) // step + 1


def prepare_cursors(db):
    db.execute("""CREATE TABLE IF NOT EXISTS fm_sync(
        member TEXT PRIMARY KEY, generation TEXT NOT NULL,
        history_end INTEGER NOT NULL, history_page INTEGER NOT NULL,
        recent_through INTEGER NOT NULL, recent_end INTEGER NOT NULL DEFAULT 0,
        recent_page INTEGER NOT NULL DEFAULT 1,
        retry_at INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0,
        next_run INTEGER NOT NULL DEFAULT 0)""")

    db.execute("""CREATE TABLE IF NOT EXISTS fm_reconciled(
        member TEXT PRIMARY KEY, generation TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS fm_scan_pages(
        member TEXT, lane TEXT, page INTEGER, fingerprint TEXT NOT NULL, more INTEGER NOT NULL,
        PRIMARY KEY(member,lane,page)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS fm_scan_rows(
        member TEXT, lane TEXT, stamp INTEGER, artist TEXT, track TEXT, album TEXT, copies INTEGER NOT NULL,
        PRIMARY KEY(member,lane,stamp,artist,track,album)) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS fm_sync_due ON fm_sync(next_run,member)")
    db.execute("""CREATE TABLE IF NOT EXISTS fm_review(
        member TEXT PRIMARY KEY, due INTEGER NOT NULL,
        first_stamp INTEGER NOT NULL DEFAULT 0, last_stamp INTEGER NOT NULL DEFAULT 0,
        page INTEGER NOT NULL DEFAULT 1)""")
    # Added columns default to the original behaviour, so older builds can still read rows.
    for lane in ("history", "recent"):
        add_column(db, "fm_sync", f"{lane}_size", f"INTEGER NOT NULL DEFAULT {UNIT}")
        add_column(db, "fm_sync", f"{lane}_total", "INTEGER NOT NULL DEFAULT 0")
        add_column(db, "fm_sync", f"{lane}_started", "INTEGER NOT NULL DEFAULT 0")
    add_column(db, "fm_review", "size", f"INTEGER NOT NULL DEFAULT {UNIT}")
    add_column(db, "fm_review", "total", "INTEGER NOT NULL DEFAULT 0")
    add_column(db, "fm_review", "started", "INTEGER NOT NULL DEFAULT 0")
    # Original capitalisation for this member's indexed names, removed with the index.
    db.execute("""CREATE TABLE IF NOT EXISTS fm_names(
        member TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, display TEXT NOT NULL,
        PRIMARY KEY(member,kind,key)) WITHOUT ROWID""")


def clear_scan(db, user, lane):
    db.execute("DELETE FROM fm_scan_pages WHERE member=? AND lane=?", (user, lane))
    db.execute("DELETE FROM fm_scan_rows WHERE member=? AND lane=?", (user, lane))


def digest(counts):
    return hashlib.sha256(
        json.dumps(sorted(counts.items()), ensure_ascii=False).encode()
    ).hexdigest()


class SyncCheckpoints:
    def __init__(self, root):
        self.root = root

    def begin(self, user, generation, now):
        from lastfm.listening import prepare

        with _connection(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            prepare(db)
            participant = db.execute(
                "SELECT through,partial FROM fm_participants WHERE member=? AND generation=?",
                (user, generation),
            ).fetchone()
            if not participant:
                raise LastFmError("Listening participation changed during sync.")
            if not db.execute(
                "SELECT 1 FROM fm_reconciled WHERE member=? AND generation=?",
                (user, generation),
            ).fetchone():
                # Previous page-offset imports were not reconciled. Rebuild derived counts once.
                db.execute("DELETE FROM fm_listens WHERE member=?", (user,))
                db.execute("DELETE FROM fm_sync WHERE member=?", (user,))
                db.execute(
                    "UPDATE fm_participants SET refreshed=0,partial=1 WHERE member=?",
                    (user,),
                )
                db.execute(
                    "INSERT OR REPLACE INTO fm_reconciled VALUES(?,?)",
                    (user, generation),
                )
                db.execute(
                    """INSERT INTO fm_sync(member,generation,history_end,history_page,recent_through)
                              VALUES(?,?,?,1,?)""",
                    (user, generation, now, now),
                )
            row = self.read(db, user, generation)
            self.plan_lanes(db, user, row, now)
            row = self.read(db, user, generation)
            if row["retry_at"] > now:
                raise LastFmError(
                    "Last.fm asked Actualic to slow down. `?fmindex status` shows when it will try again."
                )
            if not row["recent_end"] and row["recent_through"] < now:
                db.execute(
                    "UPDATE fm_sync SET recent_end=? WHERE member=?", (now, user)
                )
            if not row["history_page"]:
                db.execute(
                    "INSERT OR IGNORE INTO fm_review(member,due) VALUES(?,?)",
                    (user, now + REVIEW_INTERVAL),
                )
                db.execute(
                    """UPDATE fm_review SET first_stamp=?,last_stamp=?
                       WHERE member=? AND due<=? AND last_stamp=0""",
                    (
                        max(1, row["recent_through"] - REVIEW_WINDOW + 1),
                        row["recent_through"],
                        user,
                        now,
                    ),
                )
            return self.read(db, user, generation)

    @staticmethod
    def lane_fresh(db, user, lane, page):
        return page == 1 and not db.execute(
            "SELECT 1 FROM fm_scan_pages WHERE member=? AND lane=? LIMIT 1", (user, lane)
        ).fetchone()

    def plan_lanes(self, db, user, row, now):
        """Pick each lane's page size before it starts, and fall back after repeated failures."""
        wanted = preferred_size(row["failures"])
        review = db.execute("SELECT page,size FROM fm_review WHERE member=?", (user,)).fetchone()
        lanes = [(lane, row[f"{lane}_page"], row[f"{lane}_size"]) for lane in ("history", "recent")]
        if review:
            lanes.append(("review", review[0], review[1]))
        for lane, page, size in lanes:
            if not page:
                continue
            fresh = self.lane_fresh(db, user, lane, page)
            if not fresh and size > UNIT and row["failures"] >= DOWNGRADE_AFTER:
                # Restart rather than mix page sizes inside one verified pass.
                clear_scan(db, user, lane)
                fresh = True
            if fresh:
                if lane == "review":
                    db.execute(
                        "UPDATE fm_review SET page=1,size=?,started=? WHERE member=?",
                        (wanted, now, user),
                    )
                else:
                    db.execute(
                        f"UPDATE fm_sync SET {lane}_page=1,{lane}_size=?,{lane}_started=? WHERE member=?",
                        (wanted, now, user),
                    )

    def resize_lane(self, checkpoint, lane, size, now):
        """Adopt the page size Last.fm reported for a lane's first page.

        Returns the new checkpoint, or None when the lane has already started."""
        user, generation = checkpoint["member"], checkpoint["generation"]
        with _connection(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.read(db, user, generation)
            page, _ = lane_position(current, lane)
            if current != checkpoint:
                raise LastFmError("Listening participation changed during sync.")
            if not self.lane_fresh(db, user, lane, page):
                return None
            if lane == "review":
                db.execute("UPDATE fm_review SET size=?,started=? WHERE member=?", (size, now, user))
            else:
                db.execute(
                    f"UPDATE fm_sync SET {lane}_size=?,{lane}_started=? WHERE member=?",
                    (size, now, user),
                )
            return self.read(db, user, generation)

    @staticmethod
    def read(db, user, generation):
        cursor = db.execute(
            "SELECT * FROM fm_sync WHERE member=? AND generation=?", (user, generation)
        )
        row = cursor.fetchone()
        if not row:
            raise LastFmError("Listening participation changed during sync.")
        state = dict(zip((column[0] for column in cursor.description), row))
        review = db.execute(
            "SELECT first_stamp,last_stamp,page,size,total,started FROM fm_review WHERE member=?",
            (user,),
        ).fetchone()
        state["review"] = review[:3] if review and review[1] else None
        if state["review"]:
            state["review_size"], state["review_total"], state["review_started"] = review[3:]
        return state

    def commit_page(
        self, checkpoint, lane, counts, has_more, now, expected=None, *, total=None, names=None
    ):
        user, generation = checkpoint["member"], checkpoint["generation"]
        column = {"history": "history_page", "recent": "recent_page"}.get(lane)
        page, size = lane_position(checkpoint, lane)
        step = size // UNIT
        fingerprint = digest(counts)
        if lane == "review":
            fingerprint = f"{expected}:{fingerprint}"
        with _connection(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            if self.read(db, user, generation) != checkpoint:
                raise LastFmError("Listening participation changed during sync.")
            prior = db.execute(
                "SELECT fingerprint,more FROM fm_scan_pages WHERE member=? AND lane=? AND page=?",
                (user, lane, page),
            ).fetchone()
            if prior is None:
                db.execute(
                    "INSERT INTO fm_scan_pages VALUES(?,?,?,?,?)",
                    (user, lane, page, fingerprint, int(has_more)),
                )
                db.executemany(
                    """INSERT INTO fm_scan_rows VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(member,lane,stamp,artist,track,album)
                    DO UPDATE SET copies=fm_scan_rows.copies+excluded.copies""",
                    [(user, lane, *row, count) for row, count in counts.items()],
                )
                if names:
                    db.executemany(
                        """INSERT INTO fm_names VALUES(?,?,?,?)
                        ON CONFLICT(member,kind,key) DO UPDATE SET display=excluded.display""",
                        [(user, kind, key, display) for (kind, key), display in names.items()],
                    )
                next_page = page + step if has_more else 1
                published = 0
            elif prior != (fingerprint, int(has_more)):
                # A changed window is discarded, never merged with the old result.
                clear_scan(db, user, lane)
                next_page = 1
                published = 0
            elif has_more:
                next_page = page + step
                published = 0
            else:
                published = db.execute(
                    "SELECT coalesce(sum(copies),0) FROM fm_scan_rows WHERE member=? AND lane=?",
                    (user, lane),
                ).fetchone()[0]
                if lane == "review" and (expected is None or published != expected):
                    clear_scan(db, user, lane)
                    db.execute("UPDATE fm_review SET page=1 WHERE member=?", (user,))
                    return self.read(db, user, generation), 0
                if lane == "review":
                    first, last, _ = checkpoint["review"]
                    db.execute(
                        """DELETE FROM fm_listens AS l WHERE member=? AND stamp BETWEEN ? AND ?
                           AND NOT EXISTS (
                               SELECT 1 FROM fm_scan_rows r
                               WHERE r.member=l.member AND r.lane=? AND r.stamp=l.stamp
                                 AND r.artist=l.artist AND r.track=l.track AND r.album=l.album
                           )""",
                        (user, first, last, lane),
                    )
                    db.execute(
                        "UPDATE fm_review SET due=?,first_stamp=0,last_stamp=0 WHERE member=?",
                        (now + REVIEW_INTERVAL, user),
                    )
                db.execute(
                    """INSERT INTO fm_listens SELECT member,stamp,artist,track,album,copies
                              FROM fm_scan_rows WHERE member=? AND lane=?
                              ON CONFLICT(member,stamp,artist,track,album) DO UPDATE SET copies=excluded.copies""",
                    (user, lane),
                )
                clear_scan(db, user, lane)
                next_page = 0 if lane == "history" else 1
                if lane == "recent":
                    db.execute(
                        "UPDATE fm_sync SET recent_through=recent_end,recent_end=0 WHERE member=?",
                        (user,),
                    )
            if lane == "review":
                db.execute(
                    "UPDATE fm_review SET page=? WHERE member=?", (next_page, user)
                )
                if total is not None:
                    db.execute("UPDATE fm_review SET total=? WHERE member=?", (total, user))
            else:
                db.execute(
                    f"UPDATE fm_sync SET {column}=? WHERE member=?", (next_page, user)
                )
                if total is not None:
                    db.execute(f"UPDATE fm_sync SET {lane}_total=? WHERE member=?", (total, user))
            state = self.read(db, user, generation)
            partial = bool(state["history_page"] or state["recent_end"])
            db.execute(
                "UPDATE fm_participants SET through=?,refreshed=?,partial=? WHERE member=?",
                (state["recent_through"], now, int(partial), user),
            )
            db.execute(
                "UPDATE fm_sync SET retry_at=0,failures=0,next_run=? WHERE member=?",
                # Unfinished imports are due again at once; the worker serves the
                # longest-waiting member first, so busy imports take turns fairly.
                (now if partial else now + 900, user),
            )
            return self.read(db, user, generation), published

    def failed(self, user, generation, private, rate_limited):
        with _connection(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.read(db, user, generation)
            failures = min(10, row["failures"] + 1)
            delay = max(300 if rate_limited else 0, min(3600, 30 * 2**failures))
            due = int(time.time()) + delay
            if private:
                db.execute(
                    "UPDATE fm_participants SET refreshed=0 WHERE member=?", (user,)
                )
                due = max(due, int(time.time()) + 3600)
            db.execute(
                "UPDATE fm_sync SET failures=?,retry_at=?,next_run=? WHERE member=?",
                (failures, due, due, user),
            )
            return due

    def due(self, now, limit=2):
        from lastfm.listening import prepare

        with _connection(self.root) as db:
            prepare(db)
            return [
                int(row[0])
                for row in db.execute(
                    """SELECT member FROM (
                           SELECT member,next_run FROM fm_sync WHERE next_run<=?
                           UNION ALL
                           SELECT p.member,0 FROM fm_participants p
                           WHERE NOT EXISTS (SELECT 1 FROM fm_sync s WHERE s.member=p.member)
                       ) ORDER BY next_run,member LIMIT ?""",
                    (now, limit),
                )
            ]

    def status(self, user):
        from lastfm.listening import prepare

        with _connection(self.root) as db:
            prepare(db)
            row = db.execute(
                "SELECT generation,refreshed,partial FROM fm_participants WHERE member=?",
                (str(user),),
            ).fetchone()
            if not row:
                return None
            plays = db.execute(
                """SELECT coalesce(sum(l.copies), 0)
                   FROM fm_listens l JOIN fm_reconciled r ON l.member=r.member
                   WHERE l.member=? AND r.generation=?""",
                (str(user), row[0]),
            ).fetchone()[0]
            if not db.execute(
                "SELECT 1 FROM fm_sync WHERE member=?", (str(user),)
            ).fetchone():
                return {
                    "history_page": 1,
                    "recent_page": 0,
                    "recent_end": 0,
                    "retry_at": 0,
                    "refreshed": row[1],
                    "published_plays": plays,
                }
            state = self.read(db, str(user), row[0])
            return {
                **state,
                "refreshed": row[1],
                "published_plays": plays,
                "progress": {
                    lane: self.lane_progress(db, str(user), state, lane)
                    for lane in ("history", "recent", "review")
                    if (state["review"] if lane == "review" else state[f"{lane}_page"])
                    and (lane != "recent" or state["recent_end"])
                },
            }

    @staticmethod
    def lane_progress(db, user, state, lane):
        """Downloaded, verified and remaining work for one import lane."""
        page, size = lane_position(state, lane)
        total = state.get(f"{lane}_total", 0)
        started = state.get(f"{lane}_started", 0)
        downloaded = db.execute(
            "SELECT coalesce(sum(copies),0) FROM fm_scan_rows WHERE member=? AND lane=?",
            (user, lane),
        ).fetchone()[0]
        verifying = bool(db.execute(
            "SELECT 1 FROM fm_scan_pages WHERE member=? AND lane=? AND more=0", (user, lane)
        ).fetchone())
        checked = min(total, (page - 1) * UNIT) if verifying else 0
        if verifying and total:
            downloaded = max(downloaded, total)
        return {
            "phase": "verifying" if verifying else "downloading",
            "total": total, "downloaded": downloaded, "checked": checked,
            "size": size, "started": started,
        }
