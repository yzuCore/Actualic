"""Staff applications and their review."""
import unittest

from core.command_ui import BriefUsageError
from database.ops_store import OpsStore
from security.applications import apply_record, decide_record, form_questions, load_application


class ApplicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_application_scope_exclusive_review_and_status(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as root:
            store = OpsStore(Path(root))
            await store.start()
            questions = form_questions("Why join? | What would you improve?")
            await store.configure(12, 21, "applications", {"enabled":True, "questions":questions}, lambda _:None)
            reference = await store.write(lambda db: apply_record(db, 12, 30, questions, ["One", "Two"]))
            self.assertIsNone(await store.read(lambda db: load_application(db, 13, reference)))
            with self.assertRaises(BriefUsageError):
                await store.write(lambda db: apply_record(db, 12, 30, questions, ["One", "Two"]))
            with self.assertRaises(BriefUsageError):
                await store.write(lambda db: decide_record(db, 12, reference, 30, "accepted", ""))
            await store.write(lambda db: decide_record(db, 12, reference, 21, "denied", "Reviewer note"))
            with self.assertRaises(BriefUsageError):
                await store.write(lambda db: decide_record(db, 12, reference, 22, "accepted", ""))
            _, kind, payload = await store.read(lambda db: load_application(db, 12, reference))
            self.assertEqual(kind, "application_decided")
            self.assertEqual(payload["decision"], "denied")
            self.assertEqual(payload["note"], "Reviewer note")
