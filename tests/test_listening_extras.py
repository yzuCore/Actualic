import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord

from database.storage import _connection
from lastfm import discovery, milestones as ms
from lastfm.lastfm_client import LastFmError
from lastfm.listening import clear_index, prepare as prepare_index


class DiscoveryTests(unittest.TestCase):
    def test_rank_skips_known_artists_and_explains_why(self):
        picks = discovery.rank(
            ["Deftones", "Chino"],
            [[{"name": "Hum", "match": "0.9"}, {"name": "Chino", "match": "1"}, {"name": "Known", "match": "1"}],
             [{"name": "hum", "match": "0.5"}, {"name": "Team Sleep", "match": "0.8"}, {"name": "", "match": "x"}]],
            ["known"])
        self.assertEqual(picks[0], ("Hum", ["Deftones", "Chino"]))
        self.assertEqual([name for name, _ in picks], ["Hum", "Team Sleep"])

    def test_rank_survives_bad_match_values_and_limits_results(self):
        rows = [[{"name": f"a{i}", "match": "bad" if i == 0 else str(1 - i / 100)} for i in range(30)]]
        picks = discovery.rank(["Seed"], rows, [])
        self.assertEqual(len(picks), discovery.SHOWN)
        self.assertNotIn("a0", [name for name, _ in picks])

    def test_artist_names_accepts_a_single_artist_object(self):
        self.assertEqual(discovery.artist_names({"topartists": {"artist": {"name": "Solo"}}}), ["Solo"])


class MilestoneTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plays = {"Deftones": "990", "Hum": "40"}
        self.total = "9990"
        self.epoch = object()

        async def request(method, **params):
            if method == "user.getInfo":
                return {"user": {"playcount": self.total}}
            return {"topartists": {"artist": [{"name": n, "playcount": p} for n, p in self.plays.items()]}}
        self.service = NS(account=lambda uid: "lfm", generation=lambda uid: self.epoch,
                          require_generation=lambda uid, epoch: None, request=AsyncMock(side_effect=request))
        self.channel = NS(id=30, send=AsyncMock(), permissions_for=lambda me: discord.Permissions(send_messages=True, embed_links=True))
        self.member = NS(id=5, mention="<@5>")
        self.guild = NS(id=10, me=NS(), get_member=lambda uid: self.member if uid == 5 else None,
                        get_channel=lambda cid: self.channel if cid == 30 else None)
        self.bot = NS(get_guild=lambda gid: self.guild if gid == 10 else None)
        self.cog = ms.ListeningMilestones(self.bot, self.service, self.root)
        patcher = unittest.mock.patch.object(ms.discord, "TextChannel", NS)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_first_check_is_silent_then_new_marks_are_announced_once(self):
        ms.set_channel(self.root, 10, 30)
        ms.set_member(self.root, 5, 10, True)
        self.assertEqual(ms.due(self.root), ["5"])
        await self.cog.check("5")
        self.channel.send.assert_not_awaited()
        self.plays["Deftones"], self.total = "1001", "10002"
        await self.cog.check("5")
        text = self.channel.send.await_args.kwargs["embed"].description
        self.assertIn("1,000** plays of **Deftones", text)
        self.assertIn("10,000** scrobbles", text)
        await self.cog.check("5")
        self.assertEqual(self.channel.send.await_count, 1)

    async def test_a_busy_database_does_not_stop_later_milestone_checks(self):
        with unittest.mock.patch.object(ms, "due", side_effect=OSError("busy")), self.assertLogs(ms.log, "WARNING"):
            await self.cog.sweep.coro(self.cog)
        with (unittest.mock.patch.object(ms, "due", return_value=["5"]), self.assertLogs(ms.log, "WARNING"),
              unittest.mock.patch.object(self.cog, "check", AsyncMock(side_effect=OSError("busy")))):
            await self.cog.sweep.coro(self.cog)

    async def test_opting_out_everywhere_and_unlinking_remove_data(self):
        ms.set_channel(self.root, 10, 30)
        ms.set_member(self.root, 5, 10, True)
        await self.cog.check("5")
        ms.set_member(self.root, 5, 10, False)
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM fm_milestone_marks").fetchone()[0], 0)
        ms.set_member(self.root, 5, 10, True)
        await self.cog.check("5")
        with _connection(self.root) as db:
            prepare_index(db)
            clear_index(db, 5)
            self.assertEqual(sum(db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in
                                 ("fm_milestone_members", "fm_milestone_marks", "fm_milestone_seen")), 0)

    async def test_no_announcement_without_channel_membership_or_link(self):
        ms.set_member(self.root, 5, 10, True)
        self.assertEqual(ms.due(self.root), [])
        ms.set_channel(self.root, 10, 30)
        self.service.account = lambda uid: (_ for _ in ()).throw(LastFmError("unlinked"))
        await self.cog.check("5")
        self.service.request.assert_not_awaited()

    async def test_stale_request_after_opt_out_is_not_recorded(self):
        ms.set_channel(self.root, 10, 30)
        ms.set_member(self.root, 5, 10, True)
        self.assertEqual(ms.record(self.root, 5, {"x": ("X", 1000)}), [])
        ms.set_member(self.root, 5, 10, False)
        self.assertEqual(ms.record(self.root, 5, {"x": ("X", 2500)}), [])
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM fm_milestone_marks").fetchone()[0], 0)

    async def test_leaving_a_server_removes_its_settings(self):
        ms.set_channel(self.root, 10, 30)
        ms.set_member(self.root, 5, 10, True)
        await self.cog.on_guild_remove(NS(id=10))
        self.assertEqual(ms.status(self.root, 5, 10), (30, False))
        await self.cog.forget_server(NS(id=10))
        self.assertEqual(ms.status(self.root, 5, 10), (None, False))

    async def test_marks_go_with_the_last_server_a_member_joined(self):
        for guild in (10, 11):
            ms.set_channel(self.root, guild, 30)
        ms.set_member(self.root, 5, 10, True)
        ms.set_member(self.root, 5, 11, True)
        ms.set_member(self.root, 6, 10, True)
        ms.record(self.root, 5, {"x": ("X", 1000)})
        ms.record(self.root, 6, {"x": ("X", 1000)})
        await self.cog.on_guild_remove(NS(id=10))

        def members(table):
            with _connection(self.root) as db:
                return {row[0] for row in db.execute(f"SELECT member FROM {table}")}
        self.assertEqual(members("fm_milestone_marks"), {"5"})
        self.assertEqual(members("fm_milestone_seen"), {"5"})

    async def test_failed_alert_is_retried_after_restart_and_optout_removes_it(self):
        ms.set_channel(self.root, 10, 30)
        ms.set_member(self.root, 5, 10, True)
        await self.cog.check("5")
        self.total = "10001"
        self.channel.send.side_effect = discord.HTTPException(NS(status=500, reason="temporary"), "temporary")
        with unittest.mock.patch.object(ms, "time", return_value=1000):
            await self.cog.check("5")
            self.assertFalse(ms.pending(self.root))
        recovered = ms.ListeningMilestones(self.bot, self.service, self.root)
        self.channel.send.side_effect = None
        with unittest.mock.patch.object(ms, "time", return_value=2800):
            await recovered.deliver_pending()
            self.assertFalse(ms.pending(self.root))
            self.assertEqual(self.channel.send.await_count, 2)
            self.assertIn("10,000", self.channel.send.await_args.kwargs["embed"].description)
            ms.record(self.root, 5, {"": (None, 25000)})
            self.assertTrue(ms.pending(self.root))
            ms.set_member(self.root, 5, 10, False)
            self.assertFalse(ms.pending(self.root))

    async def test_failed_provider_account_yields_to_other_members(self):
        ms.set_channel(self.root, 10, 30)
        for member in (5, 6):
            ms.set_member(self.root, member, 10, True)
        self.service.request.side_effect = LastFmError("temporary")
        self.assertEqual(ms.due(self.root, 1), ["5"])
        await self.cog.check("5")
        self.assertEqual(ms.due(self.root, 1), ["6"])
        await self.cog.check("6")
        self.assertEqual(ms.due(self.root), [])

    def test_marks_use_the_highest_threshold(self):
        self.assertEqual(ms.reached(26000, ms.ARTIST_MARKS), 25000)
        self.assertEqual(ms.reached(999, ms.ARTIST_MARKS), 0)


if __name__ == "__main__":
    unittest.main()
