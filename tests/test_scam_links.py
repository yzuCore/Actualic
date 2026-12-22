"""Scam-link store, matching, review queue, feed snapshots and Doctor.
All URLs are synthetic (.test and .invalid); no test opens a network connection."""

import os
import socket
import tempfile
import unittest
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from core.command_ui import UsageError
from community.privacy import erase_profile, export_profile
from community.retention import expire_activity
from database.storage import _connection
from security import scam_links as sl
from security.ops_cog import StaffOperations
from security.staff_commands import StaffCommands
from security.threat_feed import ThreatFeed

BAD = "https://login.scam.example.test/verify?id=1"
NOW = 1_800_000_000


def offline(*args, **kwargs):
    raise AssertionError("A scam check tried to open a network connection.")


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = sl.ScamLinkStore(self.root)
        self.store.setup()
        patcher = patch.object(socket.socket, "connect", offline)
        patcher.start()
        self.addCleanup(patcher.stop)

    def match(self, guild, text, now=NOW):
        return self.store.match(guild, sl.links(text), now)

    def test_failed_domain_approval_remains_pending_for_exact_approval(self):
        url = "https://discord.com/channels/1/2"
        report = self.store.report(1, url, reporter=5, now=NOW)
        with self.assertRaisesRegex(ValueError, "shared service"):
            self.store.decide(1, report, 6, True, "domain", now=NOW)
        self.assertEqual([item["id"] for item in self.store.pending(1)], [report])
        self.assertEqual(self.store.decide(1, report, 6, True, "url", now=NOW), url)
        self.assertEqual(self.match(1, url)["kind"], "url")

    def test_reports_expire_and_profile_deletion_preserves_staff_policy(self):
        expired = self.store.report(1, "https://expired.example.test/", reporter=5, now=NOW)
        current = self.store.report(2, BAD, reporter=5, now=NOW + 1)
        staff_report = self.store.report(2, "https://other.example.test/", reporter=7, now=NOW + 1)
        self.store.decide(2, staff_report, 5, True, now=NOW + 1)
        self.store.allow(2, "domain", "trusted.example.test", 5, now=NOW + 1)
        expire_activity(self.root, [], NOW + sl.REPORT_DAYS * 86400)
        self.assertEqual(self.store.pending(1), [])
        self.assertEqual([item["id"] for item in export_profile(self.root, 5)["scam_reports"]], [current])
        with _connection(self.root) as db:
            self.assertIsNone(db.execute("SELECT id FROM scam_reports WHERE id=?", (expired,)).fetchone())
            db.execute("CREATE TABLE activity(member INTEGER)")
        erase_profile(self.root, 5)
        self.assertEqual(export_profile(self.root, 5)["scam_reports"], [])
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT decided_by FROM scam_reports").fetchall(), [(None,)])
            self.assertEqual(db.execute("SELECT actor FROM scam_links").fetchall(), [(None,)])
            self.assertEqual(db.execute("SELECT actor FROM scam_allow").fetchall(), [(None,)])

    def test_exact_urls_do_not_flag_the_whole_host(self):
        self.store.block(1, "url", BAD, actor=5, now=NOW)
        self.assertEqual(self.match(1, f"free nitro {BAD}.")["kind"], "url")
        self.assertIsNone(self.match(1, "https://login.scam.example.test/other"))
        self.assertIsNone(self.match(2, BAD))  # Guild isolation.

    def test_domains_match_only_when_configured_and_never_shared_services(self):
        self.store.block(1, "domain", "scam.example.test", actor=5, now=NOW)
        self.assertEqual(self.match(1, "https://a.b.scam.example.test/x")["value"], "scam.example.test")
        self.assertEqual(self.match(1, "https://scam.example.test")["kind"], "domain")
        self.assertIsNone(self.match(1, "https://example.test/"))
        for shared in ("discord.com", "github.io", "co.uk", "*.github.io"):
            with self.assertRaisesRegex(ValueError, "shared service"):
                self.store.block(1, "domain", shared, actor=5)
        self.store.block(1, "domain", "someone.github.io", actor=5, now=NOW)  # One site is fine.
        self.assertIsNone(self.match(1, "https://other.github.io/"))
        with self.assertRaises(ValueError):
            self.store.block(1, "domain", "test", actor=5)

    def test_allowlist_overrides_and_expiry_lapses(self):
        self.store.block(1, "domain", "scam.example.test", actor=5, now=NOW)
        self.store.allow(1, "url", "https://safe.scam.example.test/page", actor=5)
        self.assertIsNone(self.match(1, "https://safe.scam.example.test/page"))
        self.assertIsNotNone(self.match(1, "https://safe.scam.example.test/other"))
        self.store.allow(1, "domain", "safe.scam.example.test", actor=5)
        self.assertIsNone(self.match(1, "https://safe.scam.example.test/other"))
        later = NOW + sl.REVIEWED_DAYS * 86400 + 1
        self.assertIsNone(self.match(1, "https://x.scam.example.test/", now=later))
        self.assertEqual(self.store.summary(1, later)["expired"], 1)
        self.store.block(1, "domain", "scam.example.test", actor=6, now=later)  # Confirmed again.
        self.assertIsNotNone(self.match(1, "https://x.scam.example.test/", now=later + 1))

    def test_scam_link_lookups_use_database_indexes(self):
        with _connection(self.root) as db:
            plan = " ".join(row[-1] for row in db.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM scam_links WHERE guild=1 AND kind='url' AND value='x'"))
            feed = " ".join(row[-1] for row in db.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM scam_links WHERE value='x' AND kind='url'"))
        for query_plan in (plan, feed):
            self.assertIn("SEARCH", query_plan)
            self.assertNotIn("SCAN", query_plan)

    def test_feed_snapshot_survives_failures_and_restarts(self):
        urls = frozenset(f"https://p{i}.example.invalid/" for i in range(12))
        self.store.replace_feed("feed:openphish", urls, NOW)
        self.store.record_failure("feed:openphish", NOW + 600)
        state, kept = sl.ScamLinkStore(self.root).feed_snapshot("feed:openphish")  # As after a restart.
        self.assertEqual(kept, urls)
        self.assertEqual(state, (NOW, NOW + 600, 1, 12))
        self.store.replace_feed("feed:openphish", frozenset(list(urls)[:10]), NOW + 900)
        self.assertEqual(len(self.store.feed_snapshot("feed:openphish")[1]), 10)
        self.assertIsNone(self.match(1, next(iter(urls))))  # Feed rows never match as reviewed links.
        blocked, allowed = self.store.listing(1)
        self.assertEqual((blocked, allowed), ([], []))  # Feed data is never listed to servers.

    def test_reports_need_a_moderator_decision(self):
        first = self.store.report(1, "https://gift.scam.example.test/claim?utm=x", reporter=7, now=NOW)
        self.assertIsNone(self.match(1, "https://gift.scam.example.test/claim?utm=x"))
        with self.assertRaisesRegex(ValueError, "already reported"):
            self.store.report(1, "https://gift.scam.example.test/claim?utm=x", reporter=8)
        second = self.store.report(1, "https://fine.example.test/", reporter=7)
        self.assertEqual([r["id"] for r in self.store.pending(1)], [first, second])
        self.assertEqual(self.store.decide(1, first, actor=5, approve=True, scope="domain", now=NOW),
                         "gift.scam.example.test")
        self.assertIsNone(self.store.decide(1, second, actor=5, approve=False))
        self.assertIsNotNone(self.match(1, "https://gift.scam.example.test/other"))
        self.assertIsNone(self.match(1, "https://fine.example.test/"))
        with self.assertRaisesRegex(ValueError, "isn't waiting"):
            self.store.decide(1, first, actor=5, approve=True)
        with patch.object(sl, "MAX_PENDING", 0), self.assertRaisesRegex(ValueError, "queue is full"):
            self.store.report(1, "https://new.example.test/", reporter=7)

    def test_doctor_line_explains_the_scam_link_feed(self):
        summary = dict(active=2, expired=1, pending=3, feeds={})
        self.assertTrue(sl.doctor_row(summary, False, False, NOW).startswith("Off"))
        row = sl.doctor_row(summary, False, True, NOW)
        self.assertIn("2 reviewed links", row)
        self.assertIn("written consent", row)
        summary["feeds"]["feed:openphish"] = dict(fetched=NOW - 3600, attempted=NOW, failed=True, entries=500)
        self.assertIn("refresh failed; using the snapshot", sl.doctor_row(summary, True, True, NOW))
        summary["feeds"]["feed:openphish"].update(fetched=NOW - 25 * 3600)
        self.assertIn("matching is paused", sl.doctor_row(summary, True, True, NOW))
        summary["feeds"]["feed:openphish"].update(fetched=NOW - 60, failed=False)
        self.assertTrue(sl.doctor_row(summary, True, True, NOW).startswith("Healthy"))


class ScanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        self.store = sl.ScamLinkStore(Path(tmp.name))
        self.store.setup()
        self.destination = NS(send=AsyncMock())
        self.config = {"scam": {"enabled": True, "channel": "9", "mode": "delete"}}
        self.ops = NS(config=lambda _: self.config, incident=AsyncMock(), optional_record=AsyncMock(),
                      private=lambda *args: self.destination)
        self.cog = object.__new__(StaffOperations)
        self.cog.cooldowns, self.cog.scam_recent = OrderedDict(), OrderedDict()
        self.cog.ops, self.cog.links = self.ops, self.store
        self.cog.feed = ThreatFeed()
        self.guild = NS(id=8, me=object(), get_channel=lambda _: None)
        patcher = patch.object(socket.socket, "connect", offline)
        patcher.start()
        self.addCleanup(patcher.stop)

    def message(self, content, number=11):
        return NS(guild=self.guild, author=NS(id=7, bot=False), webhook_id=None, id=number, content=content,
                  channel=NS(id=10, permissions_for=lambda me: discord.Permissions(manage_messages=True)),
                  delete=AsyncMock())

    async def test_reviewed_links_alert_without_the_feed_and_never_delete(self):
        self.store.block(8, "url", BAD, actor=5)
        message = self.message(f"claim {BAD}")
        with patch.dict(os.environ, {"ACTUALIC_OPENPHISH": ""}):
            self.assertFalse(await self.cog.scan(message))
        message.delete.assert_not_awaited()  # Delete mode applies to the feed only.
        self.assertEqual(self.ops.incident.await_args.args[1], "Reviewed scam link")
        self.assertEqual(self.ops.incident.await_args.kwargs["context"]["source"], "reviewed url")
        self.assertIn("flagged by your moderators (url)", self.destination.send.await_args.kwargs["embed"].description)

    async def test_trusted_hosts_allowlist_and_disabled_servers_are_respected(self):
        self.store.block(8, "domain", "scam.example.test", actor=5)
        self.config["scam"]["trusted"] = ["login.scam.example.test"]
        self.assertFalse(await self.cog.scan(self.message(BAD)))
        self.config["scam"]["trusted"] = []
        self.store.allow(8, "url", BAD, actor=5)
        self.assertFalse(await self.cog.scan(self.message(BAD, 12)))
        self.config["scam"]["enabled"] = False
        self.assertFalse(await self.cog.scan(self.message("https://x.scam.example.test/", 13)))
        self.ops.incident.assert_not_awaited()

    async def test_feed_matches_keep_their_mode_and_respect_the_allowlist(self):
        self.cog.feed.entries = frozenset({BAD})
        self.cog.feed.fetched = datetime.now(timezone.utc)
        with patch.dict(os.environ, {"ACTUALIC_OPENPHISH": "1"}):
            self.store.allow(8, "domain", "scam.example.test", actor=5)
            self.assertFalse(await self.cog.scan(self.message(BAD)))
            self.store.disallow(8, "domain", "scam.example.test")
            self.assertTrue(await self.cog.scan(self.message(BAD, 12)))  # Existing delete mode.
        self.assertEqual(self.ops.incident.await_args.args[1], "Phishing feed match")


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_moderator_changes_recheck_permission_after_fetching_the_member(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        store = sl.ScamLinkStore(Path(tmp.name))
        store.setup()
        allowed = {"value": True}
        ops = NS(allowed=lambda guild, actor, scope: allowed["value"] and scope == "scam",
                 config=lambda guild: {"scam": {"enabled": True}})
        cog = StaffCommands(NS(ops=ops, links=store))

        async def revoke(uid):
            allowed["value"] = False  # Permission removed while Discord was answering.
            return NS(id=uid)

        guild = NS(id=8, fetch_member=AsyncMock(side_effect=revoke))
        ctx = NS(guild=guild, author=NS(id=5), send=AsyncMock())
        with self.assertRaisesRegex(UsageError, "isn't allowed to change scam protection"):
            await StaffCommands.scam_block.callback(cog, ctx, "url", BAD)
        self.assertEqual(store.listing(8), ([], []))
        allowed["value"] = True
        guild.fetch_member = AsyncMock(side_effect=lambda uid: NS(id=uid))
        await StaffCommands.scam_block.callback(cog, ctx, "domain", "scam.example.test")
        self.assertEqual(store.listing(8)[0][0]["value"], "scam.example.test")
        with self.assertRaisesRegex(UsageError, "shared service"):
            await StaffCommands.scam_block.callback(cog, ctx, "domain", "discord.com")


if __name__ == "__main__":
    unittest.main()
