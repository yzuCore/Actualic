import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from core.command_ui import ActualicContext, card
from database.storage import _connection
from security.badwords import normalise
from security.message_recovery import MessageRecovery, configure, remember, scope_policy
from security.word_import import parse_words, word_file


class StabilityReviewTests(unittest.IsolatedAsyncioTestCase):
    def test_category_retention_only_changes_its_inherited_copies(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            scope_policy(root, 1, 0, 7)
            scope_policy(root, 1, 10, 7)
            scope_policy(root, 1, 20, 7)
            configure(root, 1, 12, 7)
            for idx, (channel, category) in enumerate(
                [(11, 10), (12, 10), (21, 20), (31, 30)], 1
            ):
                self.assertTrue(
                    remember(
                        root,
                        1,
                        channel,
                        idx,
                        99,
                        "text",
                        100,
                        "live",
                        category=category,
                    )
                )
            scope_policy(root, 1, 10, 1)
            scope_policy(root, 1, 0, 2)
            with _connection(root) as db:
                rows = db.execute(
                    "SELECT channel,expires FROM recovery_messages ORDER BY channel"
                ).fetchall()
                self.assertEqual(
                    rows, [(11, 86500), (12, 604900), (21, 604900), (31, 172900)]
                )
                db.execute("DELETE FROM recovery_messages WHERE guild=1 AND channel=11")
                self.assertEqual(
                    db.execute(
                        "SELECT count(*) FROM recovery_capture_policy"
                    ).fetchone(),
                    (3,),
                )

    async def test_recovery_locks_are_guild_scoped(self):
        recovery = MessageRecovery(None, Path("."))
        first = recovery.guild_guard(1)
        async with first:
            self.assertIs(first, recovery.guild_guard(1))
            self.assertFalse(recovery.guild_guard(2).locked())

    async def test_context_keeps_intentionally_removed_metadata(self):
        ctx = object.__new__(ActualicContext)
        ctx.message = SimpleNamespace(
            guild=None, author=SimpleNamespace(), channel=None
        )
        ctx.command = None
        embed = card("Compact")
        embed.remove_footer()
        embed.timestamp = None
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await ctx.send(embed=embed)
        sent = send.await_args.kwargs["embed"]
        self.assertIsNone(sent.footer.text)
        self.assertIsNone(sent.timestamp)

    def test_escape_round_trip_and_legacy_continuation(self):
        slash = chr(92)
        phrases = ["a/b", slash + "/", "abc" + slash, "a" + slash * 2 + "b"]
        file = word_file({"normal": {"words": phrases}})
        self.addCleanup(file.close)
        result = parse_words(file.fp.read().decode(), normalise)
        self.assertEqual(result.words["normal"], phrases)
        result = parse_words("normal: hello" + slash + "\npriority: cool", normalise)
        self.assertEqual(result.words, {"normal": ["hello"], "priority": ["cool"]})
