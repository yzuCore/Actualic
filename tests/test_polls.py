"""Polls and how they survive a restart."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import bot as botmod
from database.configuration import Configuration
from tests.fixtures import TempFolderCase
from utilities.utility_features import PollView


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
