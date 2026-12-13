from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace

import discord
from discord.ext import commands

from community.levels import activity_summary, install
from community.music_library import edit_playlist, save_queue
from community.privacy import Privacy
from database.storage import _connection, get_record
from security.message_recovery import (
    MessageRecovery,
    configure,
    confirm_channel_loss,
    expire,
    read_saved,
    remember,
    recovery_status,
    transfer_policy,
)
from utilities.service_commands import countdown_jobs


class NextUpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    async def test_application_command_payload_has_valid_descriptions(self):
        async with commands.Bot(
            command_prefix="?", intents=discord.Intents.none()
        ) as bot:
            await bot.add_cog(Privacy(bot))
            cog = MessageRecovery(bot, self.root)
            await bot.add_cog(cog)
            commands_by_name = {
                command.name: command.to_dict(bot.tree)
                for command in bot.tree.get_commands()
            }
            self.assertIn("mydata", commands_by_name)
            self.assertIn("Save for channel recovery", commands_by_name)
            for command in commands_by_name.values():
                if command["type"] == 1:
                    self.assertTrue(
                        1 <= len(command["description"]) <= 100, command["name"]
                    )
            await bot.remove_cog("MessageRecovery")

    def test_saved_text_is_complete_bounded_and_policy_moves(self):
        configure(self.root, 1, 20, 7)
        original = "x" * 3800
        for number in range(1, 18):
            remember(self.root, 1, 20, number, 5, original, 1000, "online")
        confirm_channel_loss(self.root, 1, 20, "online", 1000)
        self.assertFalse(remember(self.root, 1, 20, 19, 5, original, 1001, "online"))
        transfer_policy(self.root, 1, 20, 21)
        policies, count, _, _ = recovery_status(self.root, 1, 5, 1001)
        self.assertEqual(policies, [(21, 7)])
        self.assertEqual(count, 17)
        self.assertEqual(read_saved(self.root, 1, 20, 5, 1001), [(original,)] * 17)
        expire(self.root, 1000 + 7 * 86400)
        self.assertEqual(read_saved(self.root, 1, 20, 5, 1000 + 7 * 86400), [])

    def test_older_countdown_and_retry_cannot_replace_newer_one(self):
        for sequence in [(2, 200, 3000), (2, 199, 3000), (2, 201, 2999)]:
            countdown_jobs(self.root, schedule=sequence)
        countdown_jobs(self.root, finish=(2, 199, 4000))
        self.assertEqual(countdown_jobs(self.root, now=3000), [(2, 200, 3000)])

    async def test_activity_is_aggregate_and_guild_scoped(self):
        async with commands.Bot(
            command_prefix="?", intents=discord.Intents.none()
        ) as bot:
            bot.community = SimpleNamespace()
            install(bot, self.root)
        with _connection(self.root) as db:
            db.executemany(
                "INSERT INTO activity_daily VALUES (?,?,?,?)",
                [(1, 50, 7, 20), (1, 49, 7, 30), (1, 30, 8, 10), (2, 50, 9, 100)],
            )
        summary = activity_summary(self.root, 1, 50)
        self.assertEqual(summary["periods"][0], {"days": 7, "members": 1, "awards": 5})
        self.assertEqual(summary["periods"][1], {"days": 30, "members": 2, "awards": 6})

    def test_library_edit_keeps_other_playlists_and_users(self):
        path = self.root / "music_library.json"
        save_queue(path, 1, "original", [["id1", "One"], ["id2", "Two"]])
        save_queue(path, 2, "original", [["id3", "Three"]])
        edit_playlist(path, 1, "original", rename="new")
        edit_playlist(path, 1, "new", position=1)
        self.assertEqual(get_record(path, 1)["queues"], {"new": [["id2", "Two"]]})
        self.assertEqual(
            get_record(path, 2)["queues"], {"original": [["id3", "Three"]]}
        )

    async def test_previous_release_can_insert_pending_reward_after_migration(self):
        async with commands.Bot(
            command_prefix="?", intents=discord.Intents.none()
        ) as bot:
            bot.community = SimpleNamespace()
            install(bot, self.root)
        with _connection(self.root) as db:
            db.execute("INSERT INTO pending_level_rewards VALUES (1, 2, 3, 4)")
            self.assertEqual(
                db.execute("SELECT * FROM pending_level_rewards").fetchone(),
                (1, 2, 3, 4),
            )
