"""Member suggestions and voting."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord
from discord.ext import commands

from community import suggestions as s
from core.command_ui import UsageError

G = 10


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_numbers_votes_and_withdrawal(self):
        first = s.create(self.root, G, 1, "Add a music channel", 50)
        second = s.create(self.root, G, 1, "Weekly movie nights", 50)
        self.assertEqual((first, second), (1, 2))
        self.assertEqual(s.create(self.root, 11, 1, "Another server", 60), 1)
        self.assertEqual(s.vote(self.root, G, 1, 2, 1), 1)
        self.assertEqual(s.vote(self.root, G, 1, 3, -1), -1)
        self.assertEqual(s.vote(self.root, G, 1, 3, 1), 1)  # changing a vote
        self.assertEqual(s.vote(self.root, G, 1, 2, 1), 0)  # pressing again takes it back
        record = s.load(self.root, G, number=1)
        self.assertEqual((record["up"], record["down"]), (1, 0))
        s.attach(self.root, G, 1, 777)
        self.assertEqual(s.load(self.root, G, message=777)["number"], 1)
        s.remove(self.root, G, 1)
        self.assertIsNone(s.load(self.root, G, number=1))
        self.assertEqual(s.vote(self.root, G, 2, 9, 1), 1)
        s.forget_guild(self.root, G)
        self.assertIsNone(s.load(self.root, G, number=2))
        self.assertEqual(s.load(self.root, 11, number=1)["text"], "Another server")

    def test_profile_deletion_removes_votes_and_unlinks_suggestions(self):
        from community.privacy import erase_profile
        from database.storage import _connection

        with _connection(self.root) as db:  # levels creates this on a real install
            db.execute("CREATE TABLE activity (guild INTEGER, member INTEGER, xp INTEGER, last INTEGER)")
        s.create(self.root, G, 1, "Add a music channel", 50)
        s.create(self.root, G, 2, "Weekly movie nights", 50)
        s.vote(self.root, G, 2, 1, 1)
        s.vote(self.root, G, 1, 3, 1)
        erase_profile(self.root, 1)
        mine, theirs = s.load(self.root, G, number=1), s.load(self.root, G, number=2)
        self.assertEqual((mine["author"], mine["text"], mine["up"]), (0, "Add a music channel", 1))
        self.assertEqual((theirs["author"], theirs["up"]), (2, 0))
        self.assertIn("former member", s.suggestion_card(mine, "A former member").fields[0].value)

    def test_card_shows_status_votes_and_note(self):
        record = {"number": 4, "text": "Idea", "status": "declined", "note": "Not this year",
                  "up": 3, "down": 1}
        embed = s.suggestion_card(record, "Ana")
        text = str(embed.to_dict())
        self.assertIn("Suggestion #4", embed.title)
        self.assertIn("Declined", text)
        self.assertIn("Not this year", text)
        self.assertNotIn("▲", text)  # The buttons already show the votes.
        self.assertIsNone(embed.footer.text)
        view = s.SuggestionView(NS(), record)
        self.assertTrue(view.upvote.disabled)
        self.assertEqual((view.upvote.label, view.downvote.label), ("▲ 3", "▼ 1"))


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bot = Mock()
        self.cog = s.Suggestions(self.bot, self.root)
        self.posted = NS(id=900)
        self.board = Mock(spec=discord.TextChannel)
        self.board.id, self.board.mention = 50, "<#50>"
        self.board.permissions_for.return_value = discord.Permissions(view_channel=True, send_messages=True,
                                                                      embed_links=True)
        self.board.send = AsyncMock(return_value=self.posted)
        self.board.get_partial_message.return_value = NS(edit=AsyncMock(), delete=AsyncMock())
        self.members = {1: self.person(1), 2: self.person(2), 3: self.person(3, manage=True)}
        self.guild = NS(id=G, owner_id=99, me=NS(), get_member=self.members.get,
                        get_channel=lambda cid: self.board if cid == 50 else None)

    def person(self, uid, manage=False):
        return NS(id=uid, mention=f"<@{uid}>", guild_permissions=discord.Permissions(manage_guild=manage))

    def ctx(self, uid):
        return NS(guild=self.guild, author=self.members[uid], clean_prefix="?", send=AsyncMock())

    def click(self, uid):
        return NS(guild=self.guild, user=self.members[uid], message=NS(id=900),
                  response=NS(send_message=AsyncMock(), defer=AsyncMock()), followup=NS(send=AsyncMock()),
                  edit_original_response=AsyncMock())

    async def test_off_until_a_channel_is_set(self):
        with self.assertRaisesRegex(UsageError, "off in this server"):
            await self.cog.suggest.callback(self.cog, self.ctx(1), idea="A long enough idea")

    async def test_post_vote_and_staff_status(self):
        s.set_channel(self.root, G, 50)
        ctx = self.ctx(1)
        await self.cog.suggest.callback(self.cog, ctx, idea="Add a music channel please")
        self.assertIn("Suggestion #1", self.board.send.await_args.kwargs["embed"].title)
        self.assertEqual(s.load(self.root, G, number=1)["message"], 900)
        own = self.click(1)
        await self.cog.cast(own, 1)
        own.response.defer.assert_awaited_once()  # acknowledged before any database work
        self.assertIn("own suggestion", own.followup.send.await_args.args[0])
        self.assertTrue(own.followup.send.await_args.kwargs["ephemeral"])
        vote = self.click(2)
        await self.cog.cast(vote, 1)
        self.assertEqual(vote.edit_original_response.await_args.kwargs["view"].upvote.label, "▲ 1")
        self.assertIn("voted for", vote.followup.send.await_args.args[0])
        lagging = self.click(3)
        lagging.edit_original_response.side_effect = discord.HTTPException(NS(status=500, reason="x"), "x")
        await self.cog.cast(lagging, 1)
        self.assertEqual(s.load(self.root, G, number=1)["up"], 2)  # saved even though the card didn't redraw
        self.assertIn("voted for", lagging.followup.send.await_args.args[0])
        await self.cog.cast(self.click(3), 1)  # pressing again takes it back
        with self.assertRaises(commands.MissingPermissions):
            await self.cog.suggestion.callback(self.cog, self.ctx(2), "approve", 1)
        await self.cog.suggestion.callback(self.cog, self.ctx(3), "decline", 1, note="Not this year")
        record = s.load(self.root, G, number=1)
        self.assertEqual((record["status"], record["note"]), ("declined", "Not this year"))
        self.board.get_partial_message.return_value.edit.assert_awaited()
        closed = self.click(2)
        await self.cog.cast(closed, -1)
        self.assertIn("closed", closed.followup.send.await_args.args[0])

    async def test_withdraw_by_author_or_staff_only(self):
        s.set_channel(self.root, G, 50)
        await self.cog.suggest.callback(self.cog, self.ctx(1), idea="Weekly movie nights")
        with self.assertRaisesRegex(UsageError, "Only the author"):
            await self.cog.suggestion.callback(self.cog, self.ctx(2), "withdraw", 1)
        await self.cog.suggestion.callback(self.cog, self.ctx(1), "withdraw", 1)
        self.assertIsNone(s.load(self.root, G, number=1))
        self.board.get_partial_message.return_value.delete.assert_awaited_once()

    async def test_length_and_unknown_numbers(self):
        s.set_channel(self.root, G, 50)
        with self.assertRaisesRegex(UsageError, "between 10"):
            await self.cog.suggest.callback(self.cog, self.ctx(1), idea="short")
        with self.assertRaisesRegex(UsageError, "no suggestion #5"):
            await self.cog.suggestion.callback(self.cog, self.ctx(3), "done", 5)

    async def test_failed_post_leaves_no_record(self):
        s.set_channel(self.root, G, 50)
        self.board.send.side_effect = discord.HTTPException(NS(status=403, reason="no"), "no")
        with self.assertRaisesRegex(UsageError, "couldn't post"):
            await self.cog.suggest.callback(self.cog, self.ctx(1), idea="Add a music channel please")
        self.assertIsNone(s.load(self.root, G, number=1))

    def test_board_settings_need_manage_server(self):
        for command in (self.cog.set_board, self.cog.board_off):
            self.assertTrue(any("has_guild_permissions" in repr(check) for check in command.checks))


if __name__ == "__main__":
    unittest.main()
