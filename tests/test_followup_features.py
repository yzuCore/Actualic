from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from PIL import Image

from core.command_ui import BriefUsageError
from database.ops_store import OpsStore
from lastfm.listening import ListeningIndex
from security.applications import apply_record, decide_record, form_questions, load_application
from security.threat_feed import ThreatFeed
from utilities.message_effects import render_image, transform_text


class FollowupTests(unittest.IsolatedAsyncioTestCase):
    def test_image_processing_bounds_and_clean_output(self):
        raw = BytesIO()
        Image.new("RGB", (40, 60), (10, 40, 90)).save(raw, format="PNG")
        image = Image.open(render_image(raw.getvalue(), "invert"))
        self.assertEqual(image.getpixel((0, 0)), (245, 215, 165))
        self.assertNotIn("exif", image.info)
        self.assertGreater(Image.open(render_image(raw.getvalue(), "caption", "A caption")).height, 60)
        with self.assertRaises(OSError):
            render_image(b"not an image", "pixelate")
        self.assertEqual(transform_text("mock", "ABC 123 DEF"), "aBc 123 DeF")

    def test_openphish_explains_host_and_guild_configuration(self):
        feed = ThreatFeed()
        now = datetime.now(timezone.utc)
        self.assertIn("host", feed.health(now, False)["reason"])
        self.assertIn("this server", feed.health(now, True, guild_enabled=False)["reason"])
        self.assertEqual(feed.health(now, True, guild_enabled=False)["status"], "disabled")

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
