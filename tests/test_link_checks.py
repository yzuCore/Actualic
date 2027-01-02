import os
import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from security import linktrace
from security.link_checks import CREDIT, RETRY, WAIT, LinkChecks, feed_health
from security.ops_cog import StaffOperations
from security.scam_links import ScamLinkStore

BAD = "https://bad.example/login"


class WithList:
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.checks = LinkChecks(self.root)
        self.addCleanup(self.checks.close)

    def load(self):
        store = self.checks.start().store
        store.replace_phish([("bad.example/login", 7, "Netflix")])
        store.note(fetched=store.clock(), tried=store.clock(), entries=1)
        self.checks.start()


class LinkCheckTests(WithList, unittest.TestCase):
    def test_confirmed_scams_come_before_suspicious_links(self):
        self.load()
        found = self.checks.check(f"https://d1scord.com/gift {BAD} https://example.com/")
        self.assertEqual([(confirmed, host) for confirmed, host, _, _ in found],
                         [(True, "bad.example"), (False, "d1scord.com")])
        self.assertIn("PhishTank confirmed", found[0][3])

    def test_ordinary_messages_and_game_servers_are_left_alone(self):
        self.load()
        for content in ("hello", "http://8.8.8.8:8123/", "https://discord.com/channels/1", "https://bit.ly/a"):
            with self.subTest(content):
                self.assertEqual(self.checks.check(content), [])

    def test_a_failed_download_is_reported_and_names_still_work(self):
        with patch.object(linktrace.phishtank.update, "__kwdefaults__", {
                **linktrace.phishtank.update.__kwdefaults__, "fetch": self.fail_to_download}):
            self.assertIn("couldn't be reached", self.checks.refresh())
        self.assertEqual(self.checks.health()["status"], "unavailable")
        self.assertTrue(self.checks.health()["last_attempt_failed"])
        self.assertEqual(self.checks.check("https://d1scord.com/")[0][:2], (False, "d1scord.com"))

    @staticmethod
    def fail_to_download(etag):
        raise linktrace.FeedProblem("PhishTank couldn't be reached.")

    def test_health_is_shown_unless_linktrace_is_switched_off(self):
        self.load()
        ops = NS(link_checks=self.checks)
        with patch.dict(os.environ, {"ACTUALIC_LINKTRACE": ""}):
            self.assertEqual(feed_health(ops, True)["status"], "ready")
            self.assertEqual(feed_health(ops, False)["status"], "disabled")
        with patch.dict(os.environ, {"ACTUALIC_LINKTRACE": "0"}):
            self.assertIn("switched off", feed_health(ops, True)["reason"])
        self.assertIsNone(feed_health(NS(), True))

    def test_two_bots_stay_within_the_download_limit(self):
        self.assertLess(2 * 3 * 86_400 / min(WAIT, RETRY), 75)



class MessageTests(WithList, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.load()
        self.scam = {"enabled": True, "channel": "9", "mode": "delete", "punish": "ban"}
        self.staff = NS(send=AsyncMock())
        self.cog = object.__new__(StaffOperations)
        self.cog.cooldowns, self.cog.scam_recent, self.cog.bot = OrderedDict(), OrderedDict(), None
        self.cog.ops = NS(config=lambda _: {"scam": self.scam}, incident=AsyncMock(), optional_record=AsyncMock(),
                          private=lambda *_: self.staff)
        self.cog.links, self.cog.link_checks = ScamLinkStore(self.root), self.checks
        self.cog.links.setup()
        punish = patch("security.auto_actions.punish", AsyncMock(return_value="Banned"))
        self.punish = punish.start()
        self.addCleanup(punish.stop)
        settings = patch.dict(os.environ, {"ACTUALIC_LINKTRACE": ""})
        settings.start()
        self.addCleanup(settings.stop)

    async def send(self, content):
        channel = NS(id=10, permissions_for=lambda _: discord.Permissions(manage_messages=True))
        message = NS(guild=NS(id=8, me=object(), get_channel=lambda _: None), author=NS(id=7, bot=False),
                     webhook_id=None, id=11, content=content, channel=channel, delete=AsyncMock())
        return await self.cog.scan(message), message

    async def test_a_confirmed_scam_follows_the_servers_settings(self):
        deleted, message = await self.send(f"look {BAD}")
        self.assertTrue(deleted)
        message.delete.assert_awaited_once()
        self.punish.assert_awaited_once()
        self.assertEqual(self.staff.send.await_args.kwargs["embed"].footer.text, CREDIT)

    async def test_a_punishment_needs_the_same_settings_all_the_way_through(self):
        await self.send(BAD)
        still = self.punish.await_args.kwargs["still_authorized"]
        self.assertTrue(still())
        for change in ({"enabled": False}, {"punish": "alert"}, {"punish_seconds": 60}, {"trusted": ["bad.example"]}):
            before = dict(self.scam)
            self.scam.update(change)
            with self.subTest(change=change):
                self.assertFalse(still())
            self.scam.clear()
            self.scam.update(before)
        self.assertTrue(still())

    async def test_turning_it_off_while_a_link_is_checked_stops_everything(self):
        check = self.checks.check

        def slow(content):
            self.scam["enabled"] = False
            return check(content)

        with patch.object(self.checks, "check", slow):
            deleted, message = await self.send(BAD)
        self.assertFalse(deleted)
        message.delete.assert_not_awaited()
        self.punish.assert_not_awaited()
        self.cog.ops.incident.assert_not_awaited()

    async def test_a_suspicious_link_only_ever_tells_staff(self):
        deleted, message = await self.send("free https://d1scord.com/gift")
        self.assertFalse(deleted)
        message.delete.assert_not_awaited()
        self.punish.assert_not_awaited()
        self.assertIn("Suspicious link", self.staff.send.await_args.kwargs["embed"].title)
        self.assertEqual(self.cog.ops.incident.await_args.args[1], "Suspicious link")

    async def test_trusted_and_allowed_links_are_never_flagged(self):
        self.scam["trusted"] = ["bad.example"]
        await self.send(BAD)
        self.scam["trusted"] = []
        self.cog.links.allow(8, "domain", "bad.example", actor=5)
        await self.send(BAD)
        self.cog.ops.incident.assert_not_awaited()

    async def test_nothing_is_checked_where_protection_is_off(self):
        self.scam["enabled"] = False
        with patch.object(self.checks, "check") as check:
            await self.send(BAD)
            self.scam["enabled"] = True
            with patch.dict(os.environ, {"ACTUALIC_LINKTRACE": "0"}):
                await self.send(BAD)
        check.assert_not_called()
        self.cog.ops.incident.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
