"""The desktop versions of the offline apps."""
import asyncio
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from ecosystem.history import archive_store, event_rows, listening_rows, listening_summary
from ecosystem.simulation import atlas


class EcosystemDataTests(unittest.TestCase):
    def test_archives_merge_overlapping_imports_and_reject_an_existing_bot_database(self):
        rows = listening_rows()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.db"
            self.assertCountEqual(archive_store(path, rows), rows)
            self.assertCountEqual(archive_store(path, rows[:2]), rows)
            self.assertCountEqual(archive_store(path, rows[:1] * 2), [*rows, rows[0]])
            self.assertCountEqual(archive_store(path), [*rows, rows[0]])
            self.assertEqual(listening_summary(rows)[0]["Arc Station"], 2)
            private = Path(tmp) / "actualic.sqlite"
            db = sqlite3.connect(private)
            db.execute("CREATE TABLE private_records(id INTEGER)")
            db.close()
            before = private.read_bytes()
            with self.assertRaises(ValueError):
                archive_store(private, rows)
            self.assertEqual(private.read_bytes(), before)

    def test_listening_extracts_only_dated_listens_and_timeline_aggregates(self):
        payload = {"recenttracks": {"track": [
            {"artist": {"#text": "Artist"}, "name": "Track", "date": {"uts": "1764673200"}, "secret": "x"},
            {"artist": {"#text": "Artist"}, "name": "Currently playing"},
            {"artist": {"#text": "Artist"}, "name": "Bad date", "date": {"uts": "12345678901234567890"}},
        ]}}
        self.assertEqual(listening_rows(payload), [(1764673200, "Artist", "", "Track")])
        rows = [{"date": "2026-12-14", "kind": "recovery", "count": 2, "private": "x"},
                {"date": "2026-12-14", "kind": "recovery", "count": 1}]
        self.assertEqual(event_rows(rows), [("2026-12-14", "recovery", 3)])
        with self.assertRaises(ValueError):
            event_rows([{"date": "20261214", "kind": "moderation", "count": True}])

    def test_atlas_combines_roles_before_member_overwrites(self):
        snapshot = {"name": "Studio", "roles": {"@everyone": ["view_channel"], "Crew": [], "Guest": [],
                                                 "Admin": ["administrator"]},
                    "members": {"Sam": ["Crew", "Guest"], "Lee": ["Crew", "Guest"], "Pat": ["Admin"]},
                    "channels": [{"name": "studio", "category": "Crew", "kind": "voice", "overwrites": {
                        "Crew": {"connect": True}, "Guest": {"connect": False}, "Sam": {"connect": False},
                        "Pat": {"view_channel": False},
                    }}]}
        access = atlas([snapshot])[0]["channels"][0]["members"]
        self.assertEqual(access["Sam"], ["view_channel"])
        self.assertIn("connect", access["Lee"])
        self.assertIn("view_channel", access["Pat"])


@unittest.skipUnless(all(find_spec(name) for name in ("numpy", "textual")), "needs console dependencies")
class EcosystemAppTests(unittest.TestCase):
    def test_every_studio_room_mounts_and_shows_data_in_a_narrow_terminal(self):
        from textual.widgets import Static

        from ecosystem.__main__ import studio_app

        checks = {"laboratory": ("#lab-status", "ALL AS EXPECTED"), "atlas": ("#access", "# general"),
                  "blueprint": ("#module-head", "bot.py"), "archive": ("#stat-plays", "2,400"),
                  "frequencies": ("#stat-player", "LavaPlayer"), "composer": ("#composer-status", "VALID"),
                  "timeline": ("#day", "December 2026"), "museum": ("#museum-head", "winter.zip")}

        async def drive():
            for name, (selector, expect) in checks.items():
                with self.subTest(room=name):
                    args = SimpleNamespace(app=name, compare=None, input=None, store=None, export=None,
                                           reduced_motion=True)
                    app = studio_app(args, None)
                    async with app.run_test(size=(68, 31)) as pilot:
                        await pilot.pause()
                        await app.workers.wait_for_complete()
                        await pilot.pause()
                        self.assertEqual(app.room.key, name)
                        self.assertTrue(app.screen.has_class("narrow"))
                        content = app.query_one(selector, Static).content
                        self.assertIn(expect, str(content))

        asyncio.run(drive())

    def test_composer_validates_edits_and_exports_without_overwriting(self):
        from textual.widgets import Static, TextArea

        from ecosystem.__main__ import ROOT
        from ecosystem.studio.launch import build

        async def drive(path):
            payload = {"rules": [{"template": "rules"}], "trigger": "command", "content": "rules"}
            app = build("composer", payload, root=ROOT, export=path, reduced_motion=True)
            async with app.run_test() as pilot:
                room = app.room
                status = app.query_one("#composer-status", Static)
                editor = app.query_one("#workflow", TextArea)
                initial = editor.text
                editor.text = "{"
                await pilot.pause()
                self.assertIn("NOT VALID", str(status.content))
                await pilot.press("e")
                self.assertFalse(path.exists())
                editor.text = initial
                await pilot.pause()
                self.assertIn("VALID", str(status.content))
                self.assertNotIn("NOT VALID", str(status.content))
                await pilot.press("e")
                self.assertEqual(json.loads(path.read_bytes())["rules"][0]["action"], "reply")
                original = path.read_bytes()
                self.assertFalse(room.export(path))
                self.assertEqual(path.read_bytes(), original)

        with TemporaryDirectory() as folder:
            asyncio.run(drive(Path(folder) / "workflow.json"))

    def test_import_cycle_ignores_other_components_and_finds_the_shortest_return(self):
        from ecosystem.studio.rooms.blueprint import import_cycle

        modules = {name: {"imports": edges} for name, edges in {"a": ["b", "c"], "b": ["d"], "c": ["a"],
                                                              "d": ["b"], "e": ["d"]}.items()}
        self.assertEqual(import_cycle(modules, "a"), ("a", "c", "a"))
        self.assertEqual(import_cycle(modules, "e"), ())
