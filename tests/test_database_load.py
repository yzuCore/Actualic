"""Many requests using the database at the same moment, as on a busy server."""
import asyncio
import sqlite3
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import tempfile

from community.levels import LevelStore
from database import cases
from database.storage import DATABASE, _connection, add_column, get_record, update_record
from lastfm import listening, milestones, music_games
from security import chat_backup, recovery_store
from tests.fixtures import TempFolderCase

WORKERS = 12


def together(work, count=WORKERS):
    """Run work(0), work(1)… at the same moment and return the errors they raised."""
    barrier, errors = threading.Barrier(count), []

    def run(number):
        barrier.wait()
        try:
            work(number)
        except Exception as error:  # noqa: BLE001 - every failure is reported by the test
            errors.append(f"{type(error).__name__}: {error}")

    with ThreadPoolExecutor(count) as pool:
        list(pool.map(run, range(count)))
    return errors


class FirstUseTests(TempFolderCase):
    """Tables are made on first use, which several requests can reach together."""

    def check(self, prepare, rounds=8):
        for _ in range(rounds):
            with tempfile.TemporaryDirectory() as folder:
                def first(_):
                    with _connection(Path(folder)) as db:
                        prepare(db)

                self.assertEqual(together(first), [])

    def test_lastfm_tables_survive_several_first_requests(self):
        for prepare in (listening.prepare, music_games.prepare_players, milestones.prepare):
            with self.subTest(prepare=prepare.__module__):
                self.check(prepare)

    def test_message_copy_tables_survive_several_first_requests(self):
        for prepare in (chat_backup.prepare, recovery_store.prepare):
            with self.subTest(prepare=prepare.__module__):
                self.check(prepare)

    def test_older_tables_gain_each_column_exactly_once(self):
        for _ in range(8):
            with tempfile.TemporaryDirectory() as folder:
                root, added = Path(folder), []
                with _connection(root) as db:
                    db.execute("CREATE TABLE old(id INTEGER)")
                    db.execute("INSERT INTO old VALUES (7)")

                def upgrade(_):
                    with _connection(root) as db:
                        added.append(add_column(db, "old", "note", "TEXT NOT NULL DEFAULT 'kept'"))

                self.assertEqual(together(upgrade), [])
                self.assertEqual(Counter(added), {True: 1, False: WORKERS - 1})
                with _connection(root) as db:
                    self.assertEqual(db.execute("SELECT * FROM old").fetchall(), [(7, "kept")])


class BusyServerTests(TempFolderCase):
    def test_simultaneous_changes_to_one_record_all_count(self):
        path = self.root / "user_data.json"

        def add(_):
            for _ in range(15):
                update_record(path, "shared", lambda value: {"n": (value or {"n": 0})["n"] + 1})

        self.assertEqual(together(add), [])
        self.assertEqual(get_record(path, "shared"), {"n": WORKERS * 15})

    def test_simultaneous_cases_get_their_own_numbers(self):
        def warn(number):
            for turn in range(5):
                cases.append_with_stats(self.root, {
                    "id": f"{number}-{turn}", "guild_id": 10, "member": 4, "counters": ["warns"],
                    "case": {"moderator_id": 1, "reason": "spam", "timestamp": "2026-12-15"}})

        self.assertEqual(together(warn), [])
        numbers = [case["case_id"] for case in cases.read(self.root, 10, 4)]
        self.assertEqual(numbers, list(range(1, WORKERS * 5 + 1)))
        self.assertEqual(get_record(self.root / "data.json", "moderator_stats")["10"]["1"]["warns"], WORKERS * 5)

    def test_one_member_earns_xp_once_per_cooldown(self):
        store, earned = LevelStore(self.root), []
        store.create()
        self.assertEqual(together(lambda _: earned.append(store.award_points(10, 4, 1_000, 60, {})[0])), [])
        self.assertEqual(sorted(earned, key=str), [10] + [None] * (WORKERS - 1))

    def test_mixed_load_loses_nothing_and_stays_readable(self):
        recovery_store.scope_policy(self.root, 10, 0, 3)

        def use(number):
            for turn in range(10):
                message = number * 100 + turn
                recovery_store.remember(self.root, 10, number, message, number, "hello", 1_000, "now")
                recovery_store.consent(self.root, 10, number, True, 1)
                chat_backup.opt_out(self.root, 10, message, True)
                recovery_store.recovery_status(self.root, 10, number, 1_001)

        self.assertEqual(together(use), [])
        self.assertEqual(recovery_store.recovery_status(self.root, 10, 0, 1_001)[1], WORKERS * 10)
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM chat_backup_optout").fetchone()[0], WORKERS * 10)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_a_copy_taken_under_load_is_complete(self):
        path, stop = self.root / "user_data.json", threading.Event()
        update_record(path, "a", lambda _: 0)
        update_record(path, "b", lambda _: 0)

        def write():
            turn = 0
            while not stop.is_set():
                turn += 1
                with _connection(self.root) as db:  # Both records always change together.
                    db.execute("UPDATE state SET value=? WHERE collection='user_data.json'", (str(turn),))

        writer = threading.Thread(target=write)
        writer.start()
        try:
            for number in range(5):
                with closing(sqlite3.connect(self.root / DATABASE)) as live, \
                        closing(sqlite3.connect(self.root / f"copy{number}.sqlite3")) as copy:
                    live.backup(copy)
                    values = {row[0] for row in copy.execute("SELECT value FROM state WHERE collection='user_data.json'")}
                    self.assertEqual(len(values), 1)
                    self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            stop.set()
            writer.join()

    async def test_the_bot_keeps_responding_while_the_database_is_busy(self):
        path = self.root / "user_data.json"
        held = threading.Event()

        def hold():
            # Another writer keeps the database for a third of a second, so every save below has to wait.
            with _connection(self.root) as db:
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                held.set()
                time.sleep(0.3)

        holder = asyncio.create_task(asyncio.to_thread(hold))
        await asyncio.to_thread(held.wait, 5)
        writes = [asyncio.to_thread(update_record, path, number, lambda _: {"n": 1}) for number in range(60)]
        beats = 0

        async def heartbeat():
            nonlocal beats
            while True:
                await asyncio.sleep(0)
                beats += 1

        pulse = asyncio.create_task(heartbeat())
        await asyncio.gather(holder, *writes)
        pulse.cancel()
        self.assertGreater(beats, 60)
