"""Staff records are saved completely or not at all."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from database.ops_store import OpsStore


class OperationsTransactionTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_cancellation_keeps_cache_and_audit_in_commit_order(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = OpsStore(root)
            await store.start()
            entered, release = Event(), Event()

            def hold(_):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("Test did not release the transaction.")

            first = asyncio.create_task(store.configure(7, 11, "staff", {"enabled": True}, hold))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                first.cancel()
                await asyncio.sleep(0)
                first.cancel()
                await asyncio.sleep(0)
                self.assertFalse(first.done())
                self.assertTrue(store.writer.locked())
                self.assertNotIn(7, store.settings)
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await first
            self.assertEqual(store.settings[7], {"staff": {"enabled": True}})
            await store.configure(7, 12, "staff", {"infraction_days": 5}, lambda _: None)
            restarted = OpsStore(root)
            await restarted.start()
            self.assertEqual(restarted.settings, store.settings)
            self.assertEqual([row["actor"] for row in await restarted.records(7, ("audit",))], ["12", "11"])

    async def test_failed_guard_preserves_settings_and_audit(self):
        with TemporaryDirectory() as tmp:
            store = OpsStore(Path(tmp))
            await store.start()

            def refuse(_):
                raise ValueError("Permission changed")

            with self.assertRaisesRegex(ValueError, "Permission changed"):
                await store.configure(7, 11, "staff", {"enabled": True}, refuse)
            self.assertEqual(store.settings, {})
            self.assertEqual(await store.records(7, ("audit",)), [])
