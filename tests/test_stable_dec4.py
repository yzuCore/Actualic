"""Exact copies of tests in test_badges, test_command_ui, test_levels, test_polls and test_server_logs."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from community.events import moderation_source
from core.badges import badge_labels, change_badges
from database.data_manager import prepare_intent
from database.configuration import Configuration
from utilities.utility_features import PollView


class UpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)


    def test_audit_attribution_is_guild_scoped(self):
        intent = prepare_intent(self.root, guild_id=1, member=2, moderator=3,
                                severity="high", action="ban", reason="Example", counters=[])
        entry = NS(reason=f"Example [Actualic:{intent.stem}]", user_id=4,
                   guild=NS(id=1, me=NS(id=4)), target=NS(id=2))
        record, reason = moderation_source(entry, self.root)
        self.assertEqual((record["moderator_id"], reason), (3, "Example"))
        entry.guild.id = 99
        self.assertEqual(moderation_source(entry, self.root), (None, "Example"))
        entry.user_id = 5
        self.assertEqual(moderation_source(entry, self.root), (None, entry.reason))


    def test_badges_persist_and_official_badges_are_reserved(self):
        change_badges(self.root, 1, "add", "developer")
        self.assertEqual(change_badges(self.root, 1, "list"), ["developer"])
        self.assertEqual(change_badges(self.root, 2, "list"), [])
        with self.assertRaises(ValueError):
            change_badges(self.root, 1, "add", "official")
        self.assertIn("Actualic Official", badge_labels([], owner=True))
        self.assertIn("Official Bot", badge_labels([], official_bot=True))
        self.assertEqual(change_badges(self.root, 1, "remove", "developer"), [])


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


    def test_embed_limits_keep_original_and_total_budget(self):
        import discord
        from core.command_ui import embed_limits

        embed = discord.Embed(title="Title", description="x" * 4500)
        for _ in range(28):
            embed.add_field(name="Field", value="y" * 1200)
        bounded = embed_limits(embed)
        self.assertLessEqual(len(bounded), 6000)
        self.assertLessEqual(len(bounded.fields), 25)
        self.assertEqual(len(embed.description), 4500)
        self.assertEqual(len(embed.fields), 28)


    def test_monthly_summary_ignores_other_guilds(self):
        from datetime import datetime, timezone
        from community.activity_insights import monthly_activity
        from database.storage import _connection
        now = datetime(2026, 12, 3, tzinfo=timezone.utc)
        day = int(now.timestamp()) // 86400
        with _connection(self.root) as db:
            db.execute("CREATE TABLE activity_daily (guild, member, day, xp)")
            db.executemany("INSERT INTO activity_daily VALUES(?,?,?,?)",
                           [(1, 2, day, 50), (1, 2, day-1, 20), (2, 3, day, 500)])
        summary = monthly_activity(self.root, 1, now=now)
        self.assertEqual(summary["awards"], 7)
        self.assertEqual(summary["members"], 1)
        self.assertEqual(summary["busiest"], [day, 5])
