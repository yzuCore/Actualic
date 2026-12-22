"""Saving and loading JSON records without losing data."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from database import data_manager as dm
from database.storage import load_json, save_json

ROOT = Path(__file__).resolve().parent.parent


class JsonStorageTests(unittest.TestCase):
    def test_records_round_trip_and_a_corrupt_file_is_kept(self):
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
            p = Path(tmp) / "state.json"
            save_json(p, {"test": "é"})
            self.assertEqual(load_json(p), {"test": "é"})
            p.write_text("{broken")
            with self.assertRaises(RuntimeError):
                save_json(p, {})
            self.assertEqual(p.read_text(), "{broken")

    def test_file_holding_a_list_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
            p = Path(tmp) / "state.json"
            p.write_text("[]")
            with self.assertRaises(RuntimeError):
                load_json(p)

    def test_files_are_never_written_in_a_shape_they_cannot_be_read_back(self):
        from database.json_files import load_json as read_file, save_json as write_file

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            write_file(path, {"kept": 1})
            for bad in ([1, 2], "text", {"x": float("nan")}, {"x": float("inf")}):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    write_file(path, bad)
            self.assertEqual(read_file(path), {"kept": 1})
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["settings.json"])

    def test_old_json_folder_is_read_when_the_new_file_is_missing(self):
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
            root = Path(tmp)
            (root / "json").mkdir()
            (root / "json" / "data.json").write_text('{"user_warnings":{"8":[]}}')
            with patch.object(dm, "DATA_FILE", root / "data.json"):
                self.assertIn("8", dm.load_data()["user_warnings"])
