from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from database.cases import append, history_page
from tests.test_actualic import context
from utilities.community_commands import CommunityCommands


class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_joke_falls_back_on_timeout(self):
        ctx = context()
        with patch(
            "utilities.community_commands.aiohttp.ClientSession",
            side_effect=TimeoutError,
        ):
            await CommunityCommands.joke.callback(CommunityCommands(), ctx)
        self.assertEqual(ctx.send.await_args.kwargs["embed"].title, "Joke")

    def test_case_history_is_bounded_and_scoped(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for _ in range(10):
                append(root, 1, 2, {"reason": "test"})
            append(root, 2, 2, {"reason": "different guild"})
            newest, cursor = history_page(root, 1, 2)
            older, final = history_page(root, 1, 2, cursor)
        self.assertEqual([row["case_id"] for row in newest], list(range(10, 2, -1)))
        self.assertEqual([row["case_id"] for row in older], [2, 1])
        self.assertIsNone(final)
