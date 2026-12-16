"""Moderation case numbers, history and how they are saved."""
import ast
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from database import data_manager, data_manager as dm
from database.cases import append, history_page
from database.storage import load_json, update_record
from tests.fixtures import TempFolderCase

ROOT = Path(__file__).resolve().parent.parent


class CaseRecordTests(unittest.IsolatedAsyncioTestCase):
    def test_cases_scoped_persisted_and_legacy_preserved(self):
        with (
            tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp,
            patch.object(dm, "DATA_FILE", Path(tmp) / "data.json"),
            patch.object(
                dm,
                "data",
                {
                    "user_warnings": {"8": [{"case_id": 1}]},
                    "moderator_stats": {},
                    "guild_cases": {},
                },
            ),
        ):
            dm.save_data(dm.data)  # Existing legacy record on disk.
            dm.add_case(8, "low", guild_id=100)
            dm.add_case(8, "high", guild_id=100)
            dm.add_case(8, "low", guild_id=101)
            self.assertEqual([r["case_id"] for r in dm.get_cases(100, 8)], [1, 2])
            self.assertEqual(len(dm.get_cases(101, 8)), 1)
            self.assertEqual(dm.get_cases(102, 8), [])
            dm.log_moderator_action(100, 1, "warns")
            saved = dm.load_data()
            self.assertEqual(saved["moderator_stats"]["100"]["1"]["warns"], 1)
            self.assertIn("8", saved["user_warnings"])

    def test_all_case_calls_have_guild(self):
        for filename in ("bot.py", "moderation/commands.py", "moderation/case_commands.py"):
            tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in {"add_case", "record_action"}
                ):
                    self.assertIn("guild_id", {kw.arg for kw in node.keywords})

    def test_case_history_is_bounded_and_scoped(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for _ in range(10):
                append(root, 1, 2, {"reason": "test"})
            append(root, 2, 2, {"reason": "different guild"})
            newest, cursor = history_page(root, 1, 2)
            older, final = history_page(root, 1, 2, cursor)
        self.assertEqual([row["case_id"] for row in newest], list(range(10, 2, -1)))
        self.assertEqual([row["case_id"] for row in older], [2, 1])
        self.assertIsNone(final)


class CaseNumberTests(TempFolderCase):
    def test_failed_write_does_not_use_up_a_case_number(self):
        path = self.root / "data.json"
        with patch.object(data_manager, "DATA_FILE", path), patch.object(
            data_manager, "data", {}
        ):
            with ThreadPoolExecutor(4) as workers:
                cases = list(
                    workers.map(
                        lambda _: data_manager.add_case(4, "low", guild_id=100),
                        range(12),
                    )
                )
            self.assertEqual(
                sorted(case["case_id"] for case in cases), list(range(1, 13))
            )
            original = load_json(path)
            with self.assertRaises(ValueError):
                update_record(path, "guild_cases", lambda _: float("nan"))
            self.assertEqual(load_json(path), original)
