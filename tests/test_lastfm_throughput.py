"""Larger Last.fm pages, safe fallbacks, fair turns, progress and storage mode."""

import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from database import storage
from database.storage import _connection
from lastfm.lastfm_client import LastFmError
from lastfm.listening import (
    ListeningIndex, clear_index, display_names, lane_summary, prepare,
)
from lastfm.sync_checkpoints import UNIT, request_page

NOW = 1_700_000_000


def scrobbles(count, artist="Sigur Rós", track="Hoppípolla"):
    return [
        {"artist": {"#text": artist}, "name": track, "album": {"#text": "Takk..."},
         "date": {"uts": str(NOW - 10 - offset)}}
        for offset in range(count)
    ]


class History:
    """A Last.fm double that honours limit, page and the from/to window."""

    def __init__(self, tracks, *, report=lambda size: size, fail=None):
        self.tracks, self.report, self.fail, self.calls = tracks, report, fail, []

    async def __call__(self, method, **args):
        self.calls.append(args)
        if self.fail and self.fail(args):
            raise LastFmError("Last.fm is temporarily offline.", code=11)
        rows = [t for t in self.tracks if args["from"] < int(t["date"]["uts"]) < args["to"]]
        size = self.report(args["limit"])
        page = args["page"]
        attrs = {"page": str(page), "total": str(len(rows)),
                 "totalPages": str((len(rows) + (size or 100) - 1) // (size or 100))}
        if size:
            attrs["perPage"] = str(size)
        width = size or 100
        return {"recenttracks": {"@attr": attrs, "track": rows[(page - 1) * width : page * width]}}


class ThroughputTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2])
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.users = {"7": {"authenticated": True, "lastfm_username": "Tester"},
                      "8": {"authenticated": True, "lastfm_username": "Other"}}
        self.service = NS(root=self.root, users=lambda: self.users,
                          write_lock=asyncio.Lock(), request=AsyncMock())
        self.index = ListeningIndex(self.service)
        clock = patch("lastfm.listening.time.time", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    async def import_all(self, user=7, turns=20):
        published = 0
        for _ in range(turns):
            count, pending = await self.index.sync(user)
            published += count
            if not pending:
                return published
        self.fail("import did not finish")

    async def test_imports_with_1000_scrobble_pages_and_keeps_100_unit_positions(self):
        history = History(scrobbles(2500))
        self.service.request.side_effect = history.__call__
        await self.index.participation(7, True)
        await self.index.sync(7, pages=1)
        # One 1,000-row page is ten of the original 100-row positions.
        state = self.index.checkpoints.status(7)
        self.assertEqual((state["history_page"], state["history_size"]), (11, 1000))
        self.assertEqual(history.calls[0]["limit"], 1000)
        self.assertEqual(await self.import_all() + 0, 2500)
        self.assertEqual(self.index.totals("Sigur Rós", "", "artist")[0][2], 2500)
        # Two passes (download, then verify) of three pages, instead of 50 at 100 rows.
        self.assertLessEqual(len(history.calls), 8)
        self.assertEqual({call["limit"] for call in history.calls}, {1000})

    async def test_uses_the_page_size_last_fm_reports(self):
        history = History(scrobbles(450), report=lambda size: 200)
        self.service.request.side_effect = history.__call__
        await self.index.participation(7, True)
        self.assertEqual(await self.import_all(), 450)
        self.assertEqual(self.index.checkpoints.status(7)["history_page"], 0)
        self.assertEqual(history.calls[-1]["limit"], 200)
        self.assertEqual(self.index.totals("Sigur Rós", "Hoppípolla", "track")[0][2], 450)

    async def test_refetches_at_the_original_size_when_page_size_is_unreported(self):
        history = History(scrobbles(250), report=lambda size: None)
        self.service.request.side_effect = history.__call__
        await self.index.participation(7, True)
        self.assertEqual(await self.import_all(), 250)
        self.assertEqual(history.calls[0]["limit"], 1000)
        self.assertEqual({call["limit"] for call in history.calls[1:]}, {UNIT})
        self.assertEqual(self.index.totals("Sigur Rós", "", "artist")[0][2], 250)

    async def test_unfinished_original_lane_keeps_its_size(self):
        await self.index.participation(7, True)
        generation = self.index.read_participant(7)[4]
        self.index.checkpoints.begin("7", generation, NOW)
        with _connection(self.root) as db:
            # As an older build leaves it: halfway through, 100 rows per page.
            db.execute("UPDATE fm_sync SET history_page=37,history_size=100 WHERE member='7'")
            db.execute("INSERT INTO fm_scan_pages VALUES('7','history',1,'x',1)")
        history = History(scrobbles(4000))
        self.service.request.side_effect = history.__call__
        await self.index.sync(7, pages=1)
        self.assertEqual((history.calls[0]["limit"], history.calls[0]["page"]), (100, 37))

    def test_positions_convert_exactly_between_page_sizes(self):
        self.assertEqual(request_page(1, 1000), 1)
        self.assertEqual(request_page(21, 1000), 3)
        self.assertEqual(request_page(21, 100), 21)  # An older build resumes at row 2,000.
        self.assertEqual(request_page(5, 200), 3)
        with self.assertRaises(LastFmError):
            request_page(12, 1000)

    async def test_repeated_failures_restart_a_large_lane_at_the_original_size(self):
        history = History(scrobbles(3000))
        self.service.request.side_effect = history.__call__
        await self.index.participation(7, True)
        await self.index.sync(7, pages=1)
        generation = self.index.read_participant(7)[4]
        with _connection(self.root) as db:
            db.execute("UPDATE fm_sync SET failures=3 WHERE member='7'")
        state = self.index.checkpoints.begin("7", generation, NOW)
        self.assertEqual((state["history_page"], state["history_size"]), (1, UNIT))
        with _connection(self.root) as db:
            self.assertFalse(db.execute("SELECT 1 FROM fm_scan_rows WHERE lane='history'").fetchone())

    async def test_failed_large_page_keeps_the_checkpoint(self):
        history = History(scrobbles(2500), fail=lambda args: args["page"] == 2)
        self.service.request.side_effect = history.__call__
        await self.index.participation(7, True)
        with self.assertRaises(LastFmError):
            await self.index.sync(7)
        state = self.index.checkpoints.status(7)
        self.assertEqual((state["history_page"], state["history_size"], state["failures"]), (11, 1000, 1))
        self.assertEqual(state["progress"]["history"]["downloaded"], 1000)

    async def test_original_capitalisation_is_kept_and_removed_with_the_index(self):
        self.service.request.side_effect = History(scrobbles(3, artist="AURORA", track="Runaway")).__call__
        await self.index.participation(7, True)
        await self.import_all()
        with _connection(self.root) as db:
            self.assertEqual(display_names(db, 7, "artist", ["aurora", "unknown"]),
                             {"aurora": "AURORA", "unknown": "unknown"})
            self.assertEqual(display_names(db, 7, "track", ["runaway"]), {"runaway": "Runaway"})
            clear_index(db, 7)
            self.assertFalse(db.execute("SELECT 1 FROM fm_names").fetchone())

    async def test_unfinished_imports_take_turns_fairly(self):
        self.service.request.side_effect = History(scrobbles(3000)).__call__
        await self.index.participation(7, True)
        await self.index.participation(8, True)
        await self.index.sync(7, pages=1)
        await self.index.sync(8, pages=1)
        # Both are due again at once; the member who waited longest goes first.
        due = self.index.checkpoints.due(NOW, 4)
        self.assertEqual(due[:2], [7, 8])
        with patch("lastfm.listening.time.time", return_value=NOW + 5):
            await self.index.sync(7, pages=1)
        self.assertEqual(self.index.checkpoints.due(NOW + 5, 4)[0], 8)

    async def test_status_reports_download_verification_percentage_and_time_left(self):
        self.service.request.side_effect = History(scrobbles(2500)).__call__
        await self.index.participation(7, True)
        await self.index.sync(7, pages=2)
        progress = self.index.checkpoints.status(7)["progress"]["history"]
        self.assertEqual((progress["phase"], progress["downloaded"], progress["total"]),
                         ("downloading", 2000, 2500))
        line = lane_summary(progress, NOW + 600)
        self.assertIn("Downloading · 2,000 of 2,500 scrobbles (40%)", line)
        self.assertIn("about 15 min left", line)
        await self.index.sync(7, pages=2)
        progress = self.index.checkpoints.status(7)["progress"]["history"]
        self.assertEqual(progress["phase"], "verifying")
        self.assertIn("Verifying · 1,000 of 2,500 checked", lane_summary(progress, NOW))
        self.assertEqual(lane_summary({**progress, "total": 0, "phase": "downloading"}, NOW), "Starting")

    async def test_old_rows_gain_original_defaults(self):
        with _connection(self.root) as db:
            prepare(db)
            # The insert an older build makes still works and reads as 100-row pages.
            db.execute("INSERT INTO fm_participants(member,username,generation) VALUES('9','old','g')")
            db.execute("INSERT INTO fm_sync(member,generation,history_end,history_page,recent_through) VALUES('9','g',5,3,5)")
            row = db.execute("SELECT history_size,recent_size,history_total FROM fm_sync WHERE member='9'").fetchone()
        self.assertEqual(row, (UNIT, UNIT, 0))


class PeriodTests(unittest.IsolatedAsyncioTestCase):
    async def test_period_reports_count_every_scrobble_up_to_the_cap(self):
        from lastfm.music_profiles import period_scrobbles

        now = datetime.fromtimestamp(NOW, timezone.utc)
        history = History(scrobbles(1800))
        async def request(method, **args):
            return await history(method, **{"from": 0, **args})

        service = NS(request=AsyncMock(side_effect=request))
        rows, total = await period_scrobbles(service, "tester", now - timedelta(days=30), now)
        self.assertEqual((len(rows), total), (1800, 1800))
        self.assertEqual([c["limit"] for c in history.calls], [1000, 1000])
        history.calls.clear()
        rows, total = await period_scrobbles(service, "tester", now - timedelta(days=30), now, pages=1)
        self.assertEqual((len(rows), total), (1000, 1800))

    async def test_period_reports_fall_back_to_documented_page_size(self):
        from lastfm.music_profiles import period_scrobbles

        now = datetime.fromtimestamp(NOW, timezone.utc)
        history = History(scrobbles(300), fail=lambda args: args["limit"] == 1000)
        async def request(method, **args):
            return await history(method, **{"from": 0, **args})

        service = NS(request=AsyncMock(side_effect=request))
        rows, total = await period_scrobbles(service, "tester", now - timedelta(days=7), now)
        self.assertEqual((len(rows), total), (300, 300))
        self.assertEqual([c["limit"] for c in history.calls], [1000, 200, 200])
        private = AsyncMock(side_effect=LastFmError("Private", code=17))
        with self.assertRaises(LastFmError):
            await period_scrobbles(NS(request=private), "tester", None, now)
        self.assertEqual(private.await_count, 1)


class StorageModeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2])
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        storage._journal_ready.clear()
        self.addCleanup(storage._journal_ready.clear)

    def mode(self):
        with closing(sqlite3.connect(self.root / storage.DATABASE)) as db:
            return db.execute("PRAGMA journal_mode").fetchone()[0]

    def test_wal_by_default_and_switchable_back(self):
        with _connection(self.root) as db:
            db.execute("SELECT 1")
        self.assertEqual(self.mode(), "wal")
        with patch.dict(os.environ, {"ACTUALIC_SQLITE_JOURNAL": "delete"}):
            with _connection(self.root):
                pass
        self.assertEqual(self.mode(), "delete")
        with patch.dict(os.environ, {"ACTUALIC_SQLITE_JOURNAL": "memory"}):
            self.assertEqual(storage.journal_mode(), "wal")

    def test_readers_are_not_blocked_by_an_open_write(self):
        with _connection(self.root) as db:
            db.execute("CREATE TABLE t(x)")
            db.execute("INSERT INTO t VALUES(1)")
        with closing(sqlite3.connect(self.root / storage.DATABASE, timeout=0)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("INSERT INTO t VALUES(2)")
            with _connection(self.root) as reader:
                self.assertEqual(reader.execute("SELECT count(*) FROM t").fetchone(), (1,))
            writer.rollback()

    def test_legacy_move_settles_wal_files_left_by_read_only_connections(self):
        from management.migrate import companions, settle_database

        with _connection(self.root) as db:
            db.execute("CREATE TABLE t(x)")
        with closing(sqlite3.connect((self.root / storage.DATABASE).as_uri() + "?mode=ro", uri=True)) as ro:
            ro.execute("SELECT count(*) FROM t").fetchone()
        with patch("management.migrate.legacy_running", return_value=False):
            settle_database(self.root)
        self.assertFalse(any(path.exists() for path in companions(self.root)))


if __name__ == "__main__":
    unittest.main()
