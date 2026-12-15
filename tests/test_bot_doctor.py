"""The ?doctor report and background worker health."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from database.storage import _connection
from security.doctor import lastfm_health, local_health
from tests.fixtures import TempFolderCase


class BotDoctorTests(TempFolderCase):
    def test_memory_keeps_the_first_latest_and_highest_readings(self):
        from core import metrics

        with patch.dict(metrics._MEMORY, clear=True):
            for used in (100, 300, 200):
                metrics.memory(used)
            self.assertEqual(metrics.snapshot()["memory"], {"first": 100, "now": 200, "peak": 300})

    def test_loop_delay_records_work_that_blocks_the_bot(self):
        import asyncio
        import time
        from collections import deque

        from core import metrics

        async def block_once():
            asyncio.get_running_loop().call_later(0.01, time.sleep, 0.2)
            await metrics.measure_loop_delay(0.05, step=0.05)

        with patch.dict(metrics._TIMINGS, loop_delay=deque(maxlen=10)):
            asyncio.run(block_once())
            self.assertGreater(metrics.snapshot()["loop_delay"]["max_ms"], 100)

    def test_worker_order_and_lastfm_success_in_same_second(self):
        from core import metrics
        from security.doctor import worker_health

        with patch.object(metrics, "time_ns", return_value=2_000_000_000_000):
            metrics.event("lastfm_error")
            metrics.event("lastfm_success")
            metrics.event("starboard_retries_success")
            metrics.event("starboard_retries_error")
        report = metrics.snapshot()
        self.assertIn("Healthy", lastfm_health(True, report, 2000))
        starboard = NS(is_running=lambda: True)
        self.assertIn(
            "Degraded", worker_health(NS(starboard_retries=starboard), report, 2000)
        )
        self.assertIn(
            "Stale", worker_health(NS(starboard_retries=starboard), report, 3000)
        )

    def test_doctor_distinguishes_stale_success_and_recent_failure(self):
        recent = {"last_seen": {"lastfm_success": 1000, "lastfm_429": 1002}}
        self.assertIn("Degraded", lastfm_health(True, recent, 1003))
        self.assertIn("<t:1000:R>", lastfm_health(True, recent, 1003))
        self.assertIn("Unverified", lastfm_health(True, recent, 3000))
        recent["last_seen"]["lastfm_success"] = 1004
        self.assertIn("Healthy", lastfm_health(True, recent, 1005))

    def test_doctor_report_summarises_severity_and_backup_timestamps(self):
        from core import theme
        from security.doctor import report

        sections = (
            ("Server setup", (("Moderation", "Healthy · Details"), ("Tickets", "Off"))),
            (
                "Services",
                (
                    ("Database", "Healthy · Last verified <t:200:R>."),
                    ("Backups", "Present · Newest copy <t:100:R>."),
                ),
            ),
        )
        summary = report(".", sections)
        self.assertEqual(summary.colour.value, theme.SUCCESS)
        self.assertIn("All checked systems ready", summary.description)
        self.assertIn(".setup", summary.description)
        self.assertEqual(summary.fields[0].value, "🟢 **Moderation**")
        self.assertIn("<t:200:R>", summary.fields[1].value)
        self.assertIn("<t:100:R>", summary.fields[1].value)
        details = report(".", sections, detailed=True)
        self.assertIn("**Tickets** · Off", details.fields[0].value)
        self.assertIn("Details", details.fields[0].value)
        warning = report(
            ".", (("Services", (("Last.fm", "Degraded · Try again later"),)),)
        )
        self.assertEqual(warning.colour.value, theme.WARNING)
        self.assertIn("Needs attention", warning.description)
        failed = report(
            ".", (("Services", (("Database", "Unavailable · Check the backup"),)),)
        )
        self.assertEqual(failed.colour.value, theme.CRITICAL)
        self.assertIn("Critical issue", failed.description)

    def test_doctor_uses_newest_backup_age(self):
        import os
        from time import time

        folder = self.root / "actualic_backups"
        folder.mkdir(exist_ok=True)
        for name, age in (
            ("actualic-2026-01-01.sqlite3", 200000),
            ("manual-example.sqlite3", 300),
        ):
            copy = folder / name
            copy.touch()
            stamp = int(time()) - age
            os.utime(copy, (stamp, stamp))
        self.assertEqual(
            local_health(self.root)[1], f"Present · Newest copy <t:{stamp}:R>."
        )

    async def test_doctor_controls_keep_details_private_and_recheck_permissions(self):
        from discord.ext import commands
        from security.doctor import install

        with _connection(self.root):
            pass
        user = NS(
            id=42,
            guild_permissions=discord.Permissions(manage_guild=True),
            send=AsyncMock(),
        )
        guild = NS(
            id=1,
            me=NS(guild_permissions=discord.Permissions.all()),
            get_channel=lambda _: None,
            get_member=lambda _: user,
            fetch_member=AsyncMock(return_value=user),
        )
        async with commands.Bot(
            command_prefix=".", intents=discord.Intents.none()
        ) as bot:
            bot.get_guild = lambda _: guild
            bot.community = NS(config=lambda _: {}, enabled=lambda *_: False)
            bot.protection = NS(config=lambda _: {})
            install(bot, self.root, NS(api_key=None))
            ctx = NS(author=user, guild=guild, clean_prefix=".", send=AsyncMock())
            await bot.get_command("doctor").callback(ctx)
            view = user.send.await_args.kwargs["view"]
            self.assertIn("by DM", ctx.send.await_args.args[0])
            stranger = NS(user=NS(id=43), response=NS(send_message=AsyncMock()))
            self.assertFalse(await view.interaction_check(stranger))
            interaction = NS(
                user=user,
                response=NS(defer=AsyncMock()),
                edit_original_response=AsyncMock(),
                followup=NS(send=AsyncMock()),
            )
            self.assertTrue(await view.interaction_check(interaction))
            await view.details.callback(interaction)
            interaction.response.defer.assert_awaited_once()
            self.assertIn(
                "Details",
                interaction.edit_original_response.await_args.kwargs["embed"].title,
            )
            self.assertEqual(view.details.label, "Summary")
            user.guild_permissions = discord.Permissions.none()
            view.next_refresh = 0
            interaction.edit_original_response.reset_mock()
            await view.refresh.callback(interaction)
            interaction.edit_original_response.assert_not_awaited()
            self.assertIn("Manage Server", interaction.followup.send.await_args.args[0])
            view.stop()

    def test_doctor_does_not_create_a_missing_database(self):
        database, backup = local_health(self.root)
        self.assertIn("Unavailable", database)
        self.assertIn("Degraded", backup)
        self.assertFalse((self.root / "actualic.sqlite3").exists())
        with _connection(self.root):
            pass
        self.assertIn("Healthy", local_health(self.root)[0])
