import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from database.storage import _connection
from lastfm import crowns
from lastfm.listening import ListeningIndex, clear_index, prepare

G = 10


def rows(*pairs):
    return [(member, member, plays, 0, "gen") for member, plays in pairs]


class CrownStorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def claim(self, *pairs, kind="artist", key="radiohead", now=1000):
        return crowns.claim(self.root, G, kind, key, "Radiohead", rows(*pairs), now=now)

    def test_crowns_are_off_until_a_server_turns_them_on(self):
        self.assertIsNone(self.claim(("1", 500)))
        self.assertEqual(crowns.settings(self.root, G), (False, crowns.DEFAULT_MINIMUM))
        self.assertEqual(crowns.held_by(self.root, G, 1), [])

    def test_claim_needs_the_minimum_and_a_clear_lead(self):
        crowns.configure(self.root, G, enabled=True)
        self.assertIsNone(self.claim(("1", 29))["holder"])
        self.assertIsNone(self.claim(("1", 40), ("2", 40))["holder"])
        crown = self.claim(("1", 41), ("2", 40))
        self.assertEqual((crown["holder"], crown["changed"], crown["previous"]), ("1", True, None))

    def test_holder_keeps_it_on_a_tie_and_loses_it_when_passed(self):
        crowns.configure(self.root, G, enabled=True)
        self.claim(("1", 50))
        tie = self.claim(("2", 50), ("1", 50), now=2000)
        self.assertEqual((tie["holder"], tie["changed"], tie["since"]), ("1", False, 1000))
        stolen = self.claim(("2", 51), ("1", 50), now=3000)
        self.assertEqual((stolen["holder"], stolen["previous"], stolen["since"]), ("2", "1", 3000))
        changes = crowns.history(self.root, G)
        self.assertEqual([(row[2], row[3]) for row in changes], [("2", "1"), ("1", None)])
        self.assertEqual(crowns.history(self.root, G, "radio")[0][1], "Radiohead")
        self.assertEqual(crowns.history(self.root, G, "%"), [])

    def test_missing_holder_keeps_the_crown_until_someone_qualifies(self):
        crowns.configure(self.root, G, enabled=True, minimum=10)
        self.claim(("1", 50))
        self.assertIsNone(self.claim(("2", 5))["holder"])
        self.assertEqual(crowns.held_by(self.root, G, 1)[0][2], 50)
        self.assertEqual(self.claim(("2", 12))["previous"], "1")

    def test_crowns_and_history_go_with_listening_data_and_the_server(self):
        crowns.configure(self.root, G, enabled=True)
        self.claim(("1", 60))
        self.claim(("2", 61), ("1", 60), now=2000)
        self.claim(("1", 90), key="muse")
        with _connection(self.root) as db:
            clear_index(db, 1)
        self.assertEqual(crowns.held_by(self.root, G, 1), [])
        self.assertEqual([(row[2], row[3]) for row in crowns.history(self.root, G)], [("2", None)])
        crowns.forget_guild(self.root, G)
        self.assertEqual(crowns.leaders(self.root, G), [])
        self.assertEqual(crowns.settings(self.root, G), (False, crowns.DEFAULT_MINIMUM))

    def test_crown_line_says_who_holds_it_and_who_lost_it(self):
        name = {"1": "Ana", "2": "Ben"}.get
        self.assertIsNone(crowns.crown_line(None, name))
        self.assertIn("nobody yet", crowns.crown_line({"holder": None, "minimum": 30}, name))
        self.assertIn("**Ben** just took it from Ana",
                      crowns.crown_line({"holder": "2", "previous": "1", "changed": True}, name))
        self.assertIn("since <t:5:D>",
                      crowns.crown_line({"holder": "1", "previous": None, "changed": False, "since": 5}, name))


class CrownCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cog = crowns.Crowns(NS(), self.root)
        self.members = {1: NS(id=1, display_name="Ana"), 2: NS(id=2, display_name="Ben")}
        self.guild = NS(id=G, get_member=self.members.get)

    def ctx(self, author=1):
        return NS(guild=self.guild, author=self.members[author], clean_prefix=".", send=AsyncMock(),
                  command=None)

    def sent(self, ctx):
        return ctx.send.await_args.kwargs["embed"]

    async def test_off_server_explains_how_to_turn_on(self):
        ctx = self.ctx()
        await self.cog.crowns.callback(self.cog, ctx)
        self.assertIn("crowns on", str(self.sent(ctx).to_dict()))

    async def test_lists_crowns_and_leaders(self):
        crowns.configure(self.root, G, enabled=True)
        crowns.claim(self.root, G, "artist", "muse", "Muse", rows(("1", 80)), now=100)
        crowns.claim(self.root, G, "album", "muse\x1fabsolution", "Absolution by Muse", rows(("1", 40)), now=100)
        crowns.claim(self.root, G, "artist", "abba", "ABBA", rows(("2", 99)), now=100)
        crowns.claim(self.root, G, "artist", "gone", "Gone", rows(("3", 99)), now=100)
        ctx = self.ctx()
        await self.cog.crowns.callback(self.cog, ctx)
        text = self.sent(ctx).description
        self.assertLess(text.index("Muse"), text.index("Absolution"))
        ctx = self.ctx()
        await self.cog.top.callback(self.cog, ctx)
        board = self.sent(ctx)
        self.assertIn("**Ana** · 2 crowns", board.description)
        self.assertNotIn("former", board.description)
        self.assertIn("#1", board.footer.text)

    async def test_empty_member_gets_how_to_earn_one(self):
        crowns.configure(self.root, G, enabled=True, minimum=12)
        ctx = self.ctx(2)
        await self.cog.crowns.callback(self.cog, ctx)
        self.assertIn("**12** plays", str(self.sent(ctx).to_dict()))

    async def test_crown_minimum_refuses_values_that_are_too_low(self):
        with self.assertRaises(crowns.UsageError):
            await self.cog.minimum.callback(self.cog, self.ctx(), 4)
        await self.cog.minimum.callback(self.cog, self.ctx(), 25)
        self.assertEqual(crowns.settings(self.root, G)[1], 25)

    def test_settings_commands_need_manage_server(self):
        for command in (self.cog.turn_on, self.cog.turn_off, self.cog.minimum):
            self.assertTrue(any("has_guild_permissions" in repr(check) for check in command.checks))


class AutomaticCrownTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        crowns.settled.clear()
        self.users = {uid: {"authenticated": True, "lastfm_username": f"user{uid}"} for uid in "1234"}
        self.service = NS(root=self.root, users=lambda: self.users, write_lock=asyncio.Lock())
        self.index = self.service.index = ListeningIndex(self.service)
        now = int(time.time())
        with _connection(self.root) as db:
            prepare(db)
            for uid in "1234":
                db.execute("INSERT INTO fm_participants VALUES (?,?,1,?,0,'g')", (uid, f"user{uid}", now))
                db.execute("INSERT INTO fm_reconciled(member,generation) VALUES (?,'g')", (uid,))
            plays = {"1": {"muse": 90, "abba": 40, "blur": 5}, "2": {"muse": 50, "abba": 40}, "3": {"muse": 200}}
            for uid, artists in plays.items():
                for artist, count in artists.items():
                    db.execute("INSERT INTO fm_listens VALUES (?,?,?,'track','',?)", (uid, now, artist, count))
            db.execute("INSERT INTO fm_names(member,kind,key,display) VALUES ('1','artist','muse','Muse')")
        self.guild = NS(id=G, chunked=True, get_member=lambda uid: NS(id=uid, display_name="Ana") if uid in (1, 2, 4) else None)

    async def test_leading_here_and_on_actualic_are_told_apart(self):
        here, everywhere, held = await self.index.top_spots("1", self.guild, ["Muse", "ABBA", "Blur"])
        self.assertEqual((here, everywhere, held), ({"muse"}, set(), None))
        here, everywhere, _ = await self.index.top_spots("3", self.guild, ["Muse"])
        self.assertEqual((here, everywhere), (set(), {"muse"}))
        self.assertEqual(await self.index.top_spots("99", self.guild, ["Muse"]), (set(), set(), None))

    async def test_crowns_are_claimed_without_a_who_knows_search(self):
        crowns.configure(self.root, G, enabled=True)
        _, _, held = await self.index.top_spots("1", self.guild, ["Muse"])
        self.assertEqual(held, 1)
        self.assertEqual(crowns.held_by(self.root, G, 1)[0][:3], ("artist", "Muse", 90))
        self.assertEqual(crowns.held_by(self.root, G, 3), [])

    async def test_someone_who_unlinked_never_counts(self):
        crowns.configure(self.root, G, enabled=True)
        self.users["1"]["authenticated"] = False
        await crowns.settle_server(self.index, self.guild)
        self.assertEqual([row[0] for row in crowns.leaders(self.root, G)], ["2"])

    async def test_a_server_is_worked_out_at_most_every_ten_minutes(self):
        crowns.configure(self.root, G, enabled=True)
        with patch.object(self.index, "artist_rankings", wraps=self.index.artist_rankings) as ranked:
            await crowns.settle_server(self.index, self.guild)
            await crowns.settle_server(self.index, self.guild)
        ranked.assert_called_once()


class WhoKnowsCrownTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_shows_the_crown_line_only_when_given(self):
        index = ListeningIndex.__new__(ListeningIndex)
        index.service = NS(embed_colour=lambda *_: 0, settings=lambda *_: {})
        member = NS(display_name="Ana")
        ctx = NS(guild=NS(name="Home", get_member=lambda uid: member), author=NS(id=1), clean_prefix=".",
                 send=AsyncMock())
        listed = [("1", "ana", 50, 0, "g")]
        await index.send_report(ctx, "artist", False, "Muse", "", None, None, listed, 0,
                                crown={"holder": "1", "previous": None, "changed": True, "since": 1})
        self.assertIn("**Ana** claimed it", ctx.send.await_args.kwargs["embed"].description)
        await index.send_report(ctx, "artist", False, "Muse", "", None, None, listed, 0)
        self.assertNotIn("Crown", ctx.send.await_args.kwargs["embed"].description)

    async def test_report_prioritises_top_ten_and_preserves_coverage_context(self):
        index = ListeningIndex.__new__(ListeningIndex)
        index.service = NS(embed_colour=lambda *_: 0, settings=lambda *_: {})
        ctx = NS(guild=None, author=NS(id=11), clean_prefix=".", send=AsyncMock())
        rows = [(str(rank), f"listener {rank}", 100 - rank, 0, "g") for rank in range(1, 12)]
        await index.send_report(ctx, "artist", True, "Muse", "", None, None, rows, 1)
        embed = ctx.send.await_args.kwargs["embed"]
        lines = embed.description.splitlines()
        self.assertEqual(lines[0], "1\\.\u2002[listener 1](https://www.last.fm/user/listener%201) - **99** plays")
        self.assertEqual(lines[10:], ["**11\\.\u2002[listener 11](https://www.last.fm/user/listener%2011) - 89 plays**"])
        self.assertNotIn("indexed plays", embed.description)
        self.assertEqual(embed.footer.text, "11 listeners · 1,034 plays · 94 average\nSome members are still syncing")
        self.assertEqual((embed.title, embed.url), ("Muse globally", "https://www.last.fm/music/Muse"))
        await index.send_report(ctx, "track", True, "Some Band", "A/B Song", None, None, rows, 0)
        self.assertEqual(ctx.send.await_args.kwargs["embed"].url, "https://www.last.fm/music/Some+Band/_/A%2FB+Song")

    async def test_the_footer_has_genres_and_no_average_for_one(self):
        index = ListeningIndex.__new__(ListeningIndex)
        index.service = NS(embed_colour=lambda *_: 0, settings=lambda *_: {})
        ctx = NS(guild=NS(name="Home", get_member=lambda uid: None), author=NS(id=1), clean_prefix=".", send=AsyncMock())
        await index.send_report(ctx, "artist", False, "Muse", "", None, None, [("1", "ana", 1, 0, "g")], 0, genres=["hip-hop/rap", "uk drill"])
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertEqual((embed.title, embed.footer.text), ("Muse in Home", "Hip-Hop/Rap · UK Drill\n1 listener · 1 play"))
        await index.send_report(ctx, "artist", False, "Muse", "", None, None, [], 0)
        self.assertIsNone(ctx.send.await_args.kwargs["embed"].footer.text)


if __name__ == "__main__":
    unittest.main()
