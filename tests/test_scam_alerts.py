"""Scam link alerts and the threat feed behind them."""
import os
import unittest
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from lastfm.profile_cards import chart_period, report_start
from security.ops_cog import StaffOperations
from security.threat_feed import ThreatFeed


class ScamAlertTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_notification_store_does_not_suppress_incidents(self):
        guild = NS(id=8, me=object(), get_channel=lambda _: None)
        ops = NS(
            config=lambda _: {"scam": {"enabled": True, "channel": "9"}},
            incident=AsyncMock(),
            optional_record=AsyncMock(),
            private=AsyncMock(),
        )
        cog = object.__new__(StaffOperations)
        cog.cooldowns = OrderedDict((i, 500) for i in range(4096))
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
        with patch.dict(os.environ, ACTUALIC_OPENPHISH="1"), patch(
            "security.ops_cog.monotonic", return_value=100
        ):
            await cog.scan(message)
            await cog.scan(message)
            message.id = 12
            await cog.scan(message)
        self.assertEqual(ops.incident.await_count, 2)
        self.assertEqual(ops.optional_record.await_count, 2)
        ops.private.assert_not_called()

    def test_scam_dedup_expires_and_evicts_oldest(self):
        cog = object.__new__(StaffOperations)
        cog.scam_recent = OrderedDict()
        with patch("security.ops_cog.SCAM_RECENT_LIMIT", 2), patch(
            "security.ops_cog.monotonic"
        ) as clock:
            clock.return_value = 100
            self.assertTrue(cog.first_scam_match((1, 1)))
            self.assertFalse(cog.first_scam_match((1, 1)))
            self.assertTrue(cog.first_scam_match((2, 1)))
            self.assertTrue(cog.first_scam_match((1, 2)))
            self.assertEqual(list(cog.scam_recent), [(2, 1), (1, 2)])
            clock.return_value = 160
            self.assertTrue(cog.first_scam_match((1, 2)))
            self.assertEqual(len(cog.scam_recent), 1)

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


class ThreatFeedTests(unittest.IsolatedAsyncioTestCase):
    def test_openphish_explains_host_and_guild_configuration(self):
        feed = ThreatFeed()
        now = datetime.now(timezone.utc)
        self.assertIn("host", feed.health(now, False)["reason"])
        self.assertIn("this server", feed.health(now, True, guild_enabled=False)["reason"])
        self.assertEqual(feed.health(now, True, guild_enabled=False)["status"], "disabled")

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
