"""XP, level rewards and activity totals."""
from types import SimpleNamespace, SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from community import levels
from community.levels import install
from community.activity_insights import activity_summary
from database.storage import _connection
from tests.fixtures import CommunityCase, TempFolderCase


class LevelTests(CommunityCase):
    async def test_xp_cooldown_and_scope(self):
        levels.install(self.bot, self.root)
        for guild in [100, 101]:
            self.svc.change(guild, modules={"levels": True})
            message = NS(
                guild=NS(id=guild), author=NS(id=7, bot=False), content="hello"
            )
            await self.bot.award_xp(message)
            await self.bot.award_xp(message)
        with _connection(self.root) as db:
            self.assertEqual(
                db.execute("SELECT guild,xp FROM activity ORDER BY guild").fetchall(),
                [(100, 10), (101, 10)],
            )

    async def test_xp_cooldown_does_not_wait_for_the_write_lock(self):
        # Regression: every message inside the cooldown took SQLite's write lock
        # and waited behind other writers for up to the busy timeout.
        import sqlite3
        from contextlib import closing
        from time import perf_counter
        from database.storage import DATABASE

        _, _, _, message = self.level_fixture(xp=10)
        with patch("community.levels.time.time", return_value=200):
            await self.bot.award_xp(message)
        with closing(sqlite3.connect(self.root / DATABASE)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            started = perf_counter()
            with patch("community.levels.time.time", return_value=210):
                await self.bot.award_xp(message)
            self.assertLess(perf_counter() - started, 1)
            writer.rollback()
        with patch("community.levels.time.time", return_value=220):
            await self.bot.award_xp(message)
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT xp FROM activity").fetchone(), (30,))

    async def test_xp_reset_takes_effect_inside_the_old_cooldown(self):
        # Regression (review): an in-memory cooldown outlived a cleared XP record.
        _, _, _, message = self.level_fixture(xp=10)
        with patch("community.levels.time.time", return_value=200):
            await self.bot.award_xp(message)
        with _connection(self.root) as db:
            db.execute("DELETE FROM activity")
        with patch("community.levels.time.time", return_value=205):
            await self.bot.award_xp(message)
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT xp,last FROM activity").fetchone(), (10, 205))

    async def test_level_reward_and_configured_cooldown(self):
        from unittest.mock import patch

        levels.install(self.bot, self.root)
        guild = self.guild
        guild.member_count = 7
        user = guild.members[5]
        user.add_roles = AsyncMock(
            side_effect=[
                discord.HTTPException(NS(status=503, reason="Unavailable"), ""),
                None,
            ]
        )
        user.roles = [guild.default_role]
        role = guild.mod
        role.guild = guild
        role.permissions = discord.Permissions.none()
        guild.me.guild_permissions.manage_roles = True
        self.bot.protection = NS(
            config=lambda gid: dict(exempt_roles=[], staff_roles=[]),
            legacy=lambda: {},
            exemption_ids=lambda *_: set(),
            quarantine=NS(state=NS(data={}), active=lambda *args: False),
        )
        self.svc.change(
            guild.id,
            modules={"levels": True},
            rewards={"1": role.id},
            xp_cooldown=20,
            level_message="{user}: level {level}",
        )
        message = NS(
            guild=guild, author=user, content="activity", channel=NS(send=AsyncMock())
        )
        with _connection(self.root) as db:
            db.execute("INSERT INTO activity VALUES (?,?,90,100)", (guild.id, user.id))
        with patch("community.levels.time.time", return_value=119):
            await self.bot.award_xp(message)
        message.channel.send.assert_not_awaited()
        with patch("community.levels.time.time", return_value=120):
            await self.bot.award_xp(message)
        user.add_roles.assert_awaited_once()
        self.assertIn("level 1", message.channel.send.await_args.args[0])
        with _connection(self.root) as db:
            self.assertEqual(
                db.execute("SELECT level FROM pending_level_rewards").fetchall(),
                [(1,)],
            )
        restarted = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        restarted.community = self.svc
        restarted.protection = self.bot.protection
        levels.install(restarted, self.root)
        with patch("community.levels.time.time", return_value=140):
            await restarted.award_xp(message)
        await restarted.close()
        self.assertEqual(user.add_roles.await_count, 2)
        message.channel.send.assert_awaited_once()

    async def test_unsafe_level_reward_waits_until_the_role_is_safe(self):
        # Regression (review): an unsafe role was dropped, so the member never
        # received the reward after its permissions were corrected.
        _, user, role, message = self.level_fixture()
        role.permissions = discord.Permissions(administrator=True)
        with patch("community.levels.time.time", return_value=200), self.assertLogs(
            "community.levels", "WARNING"
        ):
            await self.bot.award_xp(message)
        user.add_roles.assert_not_awaited()
        self.assertEqual(self.pending_rewards(), [(1, 200 + levels.REWARD_BACKOFF_SECONDS)])
        role.permissions = discord.Permissions.none()
        with patch("community.levels.time.time", return_value=200 + levels.REWARD_BACKOFF_SECONDS + 15):
            await self.bot.award_xp(message)
        user.add_roles.assert_awaited_once()
        self.assertEqual(self.pending_rewards(), [])

    async def test_unassignable_level_reward_backs_off_then_retries(self):
        # Regression: a reward the bot could not assign was retried every message.
        guild, user, role, message = self.level_fixture()
        position = role.position
        role.position = guild.me.top_role.position + 1
        with patch("community.levels.time.time", return_value=200):
            await self.bot.award_xp(message)
        user.add_roles.assert_not_awaited()
        self.assertEqual(self.pending_rewards(), [(1, 200 + levels.REWARD_BACKOFF_SECONDS)])
        role.position = position
        with patch("community.levels.time.time", return_value=300):
            await self.bot.award_xp(message)
        user.add_roles.assert_not_awaited()
        with patch("community.levels.time.time", return_value=200 + levels.REWARD_BACKOFF_SECONDS + 15):
            await self.bot.award_xp(message)
        user.add_roles.assert_awaited_once()
        self.assertEqual(self.pending_rewards(), [])

    async def test_forbidden_level_reward_backs_off(self):
        _, user, _, message = self.level_fixture()
        user.add_roles.side_effect = discord.Forbidden(NS(status=403, reason="Forbidden"), "")
        with patch("community.levels.time.time", return_value=200):
            await self.bot.award_xp(message)
        self.assertEqual(self.pending_rewards(), [(1, 200 + levels.REWARD_BACKOFF_SECONDS)])


class ActivityTotalTests(TempFolderCase):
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
