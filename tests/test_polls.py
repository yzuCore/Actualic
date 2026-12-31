from datetime import datetime, timezone
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord

import bot as botmod
from core.command_ui import UsageError
from database.configuration import Configuration
from database.storage import _connection
from tests.fixtures import CommunityCase, TempFolderCase
from utilities import polls
from utilities.polls import PollView


class PollTests(TempFolderCase):
    async def test_persistent_poll_restores_votes_and_deadline(self):
        state = Configuration(self.root / "active_polls.json")
        record = {"message": 1, "deadline": 2_000_000_000, "votes": {"21": 0}}
        ctx = NS(author=NS(id=10), poll_state=state, poll_views={})
        view = PollView(ctx, "Pick", ["A", "B"], record=record)
        interaction = NS(user=NS(id=21, bot=False), response=NS(defer=AsyncMock()),
                         edit_original_response=AsyncMock())
        await view.children[1].callback(interaction)
        restored = PollView(ctx, "Pick", ["A", "B"], record=state.data["1"])
        self.assertTrue(restored.is_persistent())
        self.assertEqual(restored.votes, {"21": 1})
        self.assertEqual(restored.deadline, record["deadline"])
        view.stop()
        restored.stop()

    def test_poll_allows_two_creations_per_ten_seconds(self):
        poll = botmod.bot.get_command("poll")
        self.assertEqual((poll.cooldown.rate, poll.cooldown.per), (2, 10))


class PlanTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.cog = polls.Plans(self.bot, self.root)
        self.bot.is_ready = lambda: True
        self.room = self.guild.channel()
        self.room.get_partial_message = Mock(return_value=NS(edit=AsyncMock(), jump_url="https://discord.com/x"))
        self.guild.get_channel_or_thread = self.guild.get_channel
        self.bot.get_channel = self.guild.get_channel
        self.ctx = NS(guild=self.guild, author=self.guild.members[5], channel=self.room, clean_prefix=".",
                      send=AsyncMock(return_value=NS(id=900, channel=self.room, edit=AsyncMock())))

    def test_times_are_read_however_they_are_written(self):
        now = int(time.time())
        for written, after, text in (("2h tidy up", 7200, "tidy up"), ("in 10 minutes to stretch", 600, "stretch"),
                                     ("me in 1d 2h that it's on", 93600, "it's on"), ("5m 2 milk cartons", 300, "2 milk cartons"),
                                     (f"<t:{now + 900}:R> go", 900, "go")):
            due, rest = polls.when_and_text(written)
            self.assertAlmostEqual(due - now, after, delta=2, msg=written)
            self.assertEqual(rest, text)
        self.assertEqual(polls.when_and_text(datetime.fromtimestamp(now + 7200, timezone.utc).isoformat() + " x"), (now + 7200, "x"))
        for wrong in ("soon tidy up", "5s x", "400d x", "2020-01-01T00:00+00:00 x", "<t:99999999999> x", "2h30", ""):
            with self.assertRaises(UsageError, msg=wrong):
                polls.when_and_text(wrong)

    async def test_a_reminder_pings_only_its_owner_and_is_then_deleted(self):
        await polls.Plans.remind.callback(self.cog, self.ctx, "2h", text="wash @everyone up")
        await self.cog.sweep.coro(self.cog)
        self.room.send.assert_not_awaited()
        await self.cog.run("UPDATE reminders SET due=?", (int(time.time()) - 1,))
        await self.cog.sweep.coro(self.cog)
        call = self.room.send.await_args
        self.assertEqual((call.args, call.kwargs["allowed_mentions"].to_dict()), (("<@5>",), {"parse": [], "users": [5]}))
        self.assertIn("wash", call.kwargs["embed"].description)
        self.assertEqual(await self.cog.run("SELECT * FROM reminders"), [])

    async def test_a_reminder_goes_to_dms_once_the_channel_cannot_be_read(self):
        self.room.permissions_for = lambda _: NS(view_channel=False)
        user = NS(send=AsyncMock())
        self.bot.get_user = lambda _: user
        await self.cog.run("INSERT INTO reminders VALUES (1,5,100,?,'x',1)", (self.room.id,))
        await self.cog.sweep.coro(self.cog)
        self.room.send.assert_not_awaited()
        user.send.assert_awaited_once()

    async def test_reminders_are_retried_listed_and_removed(self):
        self.room.send.side_effect = discord.HTTPException(NS(status=500, reason=""), "")
        await self.cog.run("INSERT INTO reminders VALUES (1,5,100,?,'x',1)", (self.room.id,))
        await self.cog.sweep.coro(self.cog)
        await self.cog.sweep.coro(self.cog)
        self.room.send.assert_awaited_once()
        self.assertEqual(len(await self.cog.mine(self.ctx)), 1)
        stranger = NS(**{**vars(self.ctx), "author": self.guild.members[4]})
        with self.assertRaises(UsageError):
            await polls.Plans.remove_reminder.callback(self.cog, stranger, 1)
        await polls.Plans.remove_reminder.callback(self.cog, self.ctx, 1)
        self.assertEqual(await self.cog.mine(self.ctx), [])

    def press(self, member):
        return NS(message=NS(id=900), user=NS(id=member), channel=self.room,
                  response=NS(edit_message=AsyncMock(), send_message=AsyncMock()))

    async def test_an_event_fills_up_and_the_next_in_line_gets_the_place(self):
        await polls.Plans.create_event.callback(self.cog, self.ctx, "2d", name="Movie night | 1")
        event = self.cog.events[900]
        self.assertEqual((event.title, event.places), ("Movie night", 1))
        for member in (1, 2):
            await self.cog.answer(self.press(member), "going")
        self.assertEqual(polls.seats(event, await self.cog.answers(900)), ([1], [2]))
        self.room.send.assert_not_awaited()
        await self.cog.answer(self.press(1), "no")
        self.assertEqual(polls.seats(event, await self.cog.answers(900)), ([2], []))
        self.assertEqual(self.room.send.await_args.args, ("<@2>",))
        await self.cog.answer(self.press(2), "going")
        self.assertEqual(polls.seats(event, await self.cog.answers(900)), ([], []))

    async def test_the_start_pings_people_going_once_and_forgets_the_event(self):
        await polls.Plans.create_event.callback(self.cog, self.ctx, "2d", name="Quiz")
        await self.cog.answer(self.press(1), "going")
        await self.cog.answer(self.press(2), "maybe")
        self.cog.events[900] = self.cog.events[900]._replace(starts=int(time.time()) - 1)
        await self.cog.sweep.coro(self.cog)
        await self.cog.sweep.coro(self.cog)
        self.room.send.assert_awaited_once()
        self.assertEqual(self.room.send.await_args.args, ("<@1>",))
        self.assertEqual((self.cog.events, await self.cog.answers(900)), ({}, []))
        late = self.press(3)
        await self.cog.answer(late, "going")
        late.response.send_message.assert_awaited_once()

    async def test_plans_are_exported_and_forgotten(self):
        await polls.Plans.create_event.callback(self.cog, self.ctx, "2d", name="Quiz")
        await self.cog.answer(self.press(5), "going")
        await polls.Plans.remind.callback(self.cog, self.ctx, "2h", text="x")
        with _connection(self.root) as db:
            saved = polls.member_plans(db, 5)
            self.assertEqual((len(saved["reminders"]), saved["event_answers"][0]["answer"]), (1, "going"))
            polls.forget_member(db, 5)
            self.assertEqual(polls.member_plans(db, 5), {"reminders": [], "event_answers": []})
        polls.forget_guild(self.root, self.guild.id)
        self.assertEqual(await self.cog.run("SELECT * FROM events"), [])
