import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from aiohttp import web

from dashboard.staff_api import staff_api
from lastfm.music_profiles import chart_image, chart_period, report_start
from security.ops_cog import StaffOperations
from security.ops_policy import config_revision
from security.threat_feed import ThreatFeed


class StageReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_incidents_independent_of_alert_cooldown(self):
        guild = NS(id=8, me=object(), get_channel=lambda _: None)
        destination = NS(send=AsyncMock())
        ops = NS(
            config=lambda _: {"scam": {"enabled": True, "channel": "9"}},
            incident=AsyncMock(),
            optional_record=AsyncMock(),
            private=lambda *args: destination,
        )
        cog = object.__new__(StaffOperations)
        from collections import OrderedDict

        cog.cooldowns = OrderedDict()
        cog.scam_recent = OrderedDict()
        cog.ops = ops
        cog.feed = NS(match=lambda *args: "example.invalid")
        message = NS(
            guild=guild,
            author=NS(id=7, bot=False),
            webhook_id=None,
            channel=NS(id=10),
            id=11,
            content="fixture",
        )
        with patch.dict(os.environ, ACTUALIC_OPENPHISH="1"):
            await cog.scan(message)
            message.id = 12
            await cog.scan(message)
            await cog.scan(message)
        self.assertEqual(ops.incident.await_count, 2)
        self.assertEqual(ops.optional_record.await_count, 2)
        destination.send.assert_awaited_once()

    async def test_dashboard_stale_automation_edit_rejected(self):
        current = {"enabled": False, "rules": []}

        def apply(guild, actor, section, *, edit):
            return edit(current)

        configure = AsyncMock(side_effect=apply)
        service = NS(
            allowed=lambda *args: True,
            configure=configure,
            config=lambda *_: {"automation": current},
        )
        request = NS(
            method="POST",
            json=AsyncMock(
                return_value={
                    "action": "configure",
                    "section": "automation",
                    "value": {"enabled": True},
                    "revision": config_revision({"enabled": True, "rules": []}),
                }
            ),
        )
        with self.assertRaises(web.HTTPConflict):
            await staff_api(request, object(), object(), service)
        self.assertFalse(current["enabled"])
        request.json.return_value["revision"] = config_revision(current)
        response = await staff_api(request, object(), object(), service)
        self.assertEqual(response.status, 200)

    def test_feed_refresh_intervals_and_periods(self):
        now = datetime.now(timezone.utc)
        feed = ThreatFeed()
        self.assertTrue(feed.refresh_due(now))
        feed.attempted = now - timedelta(minutes=31)
        self.assertFalse(feed.refresh_due(now))
        feed.failed = True
        self.assertTrue(feed.refresh_due(now))
        self.assertEqual(chart_period("6 months"), "6month")
        self.assertEqual(report_start(now, "month").day, 1)
        self.assertIsNone(report_start(now, "lifetime"))

    def test_collage_handles_missing_and_invalid_covers(self):
        from PIL import Image

        with Image.open(chart_image([None, b"invalid"], 2, "#AF4120")) as image:
            self.assertEqual(image.size, (450, 228))
            self.assertEqual(image.getpixel((7, 7)), (175, 65, 32))
