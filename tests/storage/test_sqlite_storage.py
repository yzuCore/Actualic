"""Moving older JSON data into SQLite."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from database.storage import DATABASE, load_json, save_json


class SQLiteMigrationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=Path(__file__).resolve().parents[2])
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_one_time_import_and_deletion_survive_restart(self):
        users = self.root / "user_data.json"
        users.write_text('{"12":{"verified":true}}')
        sessions = self.root / ".lastfm_sessions.json"
        original = b'{"12":{"protected_key":"opaque","username":"tester"}}'
        sessions.write_bytes(original)
        self.assertEqual(load_json(users)["12"], {"verified": True})
        self.assertEqual(load_json(sessions)["12"]["protected_key"], "opaque")
        save_json(sessions, {})
        users.write_text('{"unexpected":{}}')
        self.assertEqual(load_json(sessions), {})
        self.assertIn("12", load_json(users))
        self.assertEqual(sessions.read_bytes(), original)

    def test_failed_import_retries_all_collections(self):
        users = self.root / "user_data.json"
        users.write_text('{"1":{}}')
        bad = self.root / "update_state.json"
        bad.write_text("{")
        with self.assertRaises(RuntimeError):
            load_json(users)
        users.write_text('{"2":{}}')
        bad.write_text('{"version":"ok"}')
        self.assertEqual(load_json(users), {"2": {}})
        self.assertEqual(load_json(bad), {"version": "ok"})

    def test_static_configuration_remains_editable(self):
        path = self.root / "update_config.json"
        save_json(path, {"channel_id": "123"})
        self.assertFalse((self.root / DATABASE).exists())
        self.assertEqual(json.loads(path.read_bytes()), {"channel_id": "123"})

    def test_failed_save_preserves_previous_record(self):
        path = self.root / "quarantine_state.json"
        save_json(path, {"123": ["before"]})
        with self.assertRaises(TypeError):
            save_json(path, {"123": ["after"], "bad": object()})
        self.assertEqual(load_json(path), {"123": ["before"]})
