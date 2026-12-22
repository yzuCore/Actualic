"""Database backups, join alerts and the security panel."""
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands
from bot import bot

from core.command_ui import UsageError
from database.database_backups import backup
from security.security_features import Protection
from security.quarantine_records import EnableQuarantineView
from security.security_tools import JoinMonitor
from security.security_setup import ProtectionSwitch, SecurityPanel, SetupView, ThresholdModal
from security.security_reports import audit_roles, dashboard
from database.storage import DATABASE, save_json
from tests.support import Guild


class Backups(TestCase):
    def test_verified_daily_snapshot_and_retention(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent) as tmp:
            root = Path(tmp)
            first = date(2026, 1, 1)
            for index in range(9):
                save_json(root / "user_data.json", {"sample": index})
                backup(root, first + timedelta(days=index))
            copies = sorted((root / "actualic_backups").glob("*.sqlite3"))
            self.assertEqual(len(copies), 7)
            save_json(root / "user_data.json", {"sample": 42})
            backup(root, first + timedelta(days=8))
            with closing(sqlite3.connect(copies[-1])) as db:
                self.assertEqual(
                    db.execute("select value from state").fetchone(), ("8",)
                )
            copies[-1].write_bytes(b"broken")
            backup(root, first + timedelta(days=8))
            with closing(sqlite3.connect(copies[-1])) as db:
                self.assertEqual(
                    db.execute("select value from state").fetchone(), ("42",)
                )

    def test_corrupt_source_preserves_existing_backups(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent) as tmp:
            root = Path(tmp)
            save_json(root / "data.json", {})
            backup(root, date(2026, 1, 1))
            good = list((root / "actualic_backups").iterdir())[0]
            before = good.read_bytes()
            (root / DATABASE).write_bytes(b"corrupt fixture")
            with self.assertRaises(sqlite3.DatabaseError):
                backup(root, date(2026, 1, 2))
            self.assertEqual(list(good.parent.iterdir()), [good])
            self.assertEqual(good.read_bytes(), before)


class BackupWorkers(IsolatedAsyncioTestCase):
    async def test_database_errors_leave_workers_available_for_later_sweeps(self):
        from database.database_backups import install_backups

        worker_bot = NS(add_listener=lambda *args: None)
        install_backups(worker_bot, Path("."))
        with (
            patch("database.cases.prune_case_history", side_effect=sqlite3.OperationalError),
            patch("database.database_backups.backup") as snapshot,
            patch("database.data_manager.recover_actions", side_effect=sqlite3.OperationalError),
            patch("database.database_backups.metrics.event") as record,
        ):
            await worker_bot.database_maintenance.coro()
            await worker_bot.moderation_recovery.coro()
        snapshot.assert_called_once()
        self.assertEqual([call.args[0] for call in record.call_args_list],
                         ["database_maintenance_error", "moderation_recovery_error"])


class Security(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        self.a, self.b = Guild(), Guild()
        self.b.id = 101
        self.service = Protection(NS(user=self.a.me), Path(tmp.name), lambda: {})
        self.ctx = NS(guild=self.a, author=self.a.members[self.a.owner_id])
        self.channel = self.a.channel()
        self.channel.permissions_for = lambda role: discord.Permissions.none() if role == self.a.default_role else discord.Permissions.all()
        self.service.alert = AsyncMock()

    async def test_distinct_joins_and_settings_isolated_by_guild(self):
        monitor = JoinMonitor(self.service)
        for guild in (self.a, self.b):
            self.service.update(guild.id, alert_channel=500, raid_count=2)
        for guild, uid in ((self.a, 1), (self.b, 1), (self.a, 1)):
            await monitor.joined(NS(guild=guild, id=uid, bot=False))
        self.service.alert.assert_not_awaited()
        await monitor.joined(NS(guild=self.b, id=2, bot=False))
        self.assertIs(self.service.alert.await_args.args[0], self.b)
        self.service.update(self.a.id, raid_mode="off")
        await monitor.joined(NS(guild=self.a, id=2, bot=False))
        self.assertEqual(self.service.alert.await_count, 1)
        self.assertEqual(self.service.config(self.b.id)["raid_mode"], "alerts")

    async def test_expired_joins_do_not_trigger(self):
        self.service.update(self.a.id, alert_channel=500, raid_count=2, raid_seconds=5)
        monitor = JoinMonitor(self.service)
        with patch("security.security_tools.monotonic", side_effect=[10, 16]):
            for uid in (1, 2):
                await monitor.joined(NS(guild=self.a, id=uid, bot=False))
        self.service.alert.assert_not_awaited()

    async def test_wizard_permission_and_guild_boundaries(self):
        view = SetupView(self.ctx, self.service)
        self.assertTrue(view.apply.disabled)
        interaction = NS(user=self.ctx.author, guild_id=self.b.id, response=AsyncMock())
        self.assertFalse(await view.interaction_check(interaction))
        interaction.guild_id = self.a.id
        interaction.user = NS(id=1, guild_permissions=discord.Permissions.none())
        self.assertFalse(await view.interaction_check(interaction))
        with self.assertRaises(UsageError):
            self.service.check_alert_permissions(self.a, self.b.channel())
        self.assertIsNone(self.service.config(self.a.id)["alert_channel"])

    async def test_setup_preview_and_apply_preserve_other_settings(self):
        self.service.update(self.a.id, antinuke="quarantine", raid_count=17)
        view = SetupView(self.ctx, self.service)
        interaction = NS(response=AsyncMock(), user=self.ctx.author, guild_id=self.a.id,
                         guild=self.a, message=AsyncMock(), followup=AsyncMock(),
                         edit_original_response=AsyncMock())
        self.assertTrue(await view.interaction_check(interaction))
        await SetupView.choose(view, interaction, NS(values=[self.channel]))
        self.assertFalse(view.apply.disabled)
        self.assertIsNone(self.service.config(self.a.id)["alert_channel"])
        await view.apply.callback(interaction)
        cfg = self.service.config(self.a.id)
        self.assertEqual(
            (cfg["alert_channel"], cfg["antinuke"], cfg["raid_count"]),
            (self.channel.id, "quarantine", 17),
        )
        self.assertIsNone(self.service.config(self.b.id)["alert_channel"])

    async def test_reports_only_use_current_server(self):
        self.b.mod.mention = "other server role"
        roles = dict(audit_roles(self.a))
        self.assertIn("manage channels", roles[self.a.mod.mention])
        self.assertNotIn(self.b.mod.mention, roles)
        self.service.update(self.b.id, antinuke="quarantine", alert_channel=777)
        report = str(dashboard(self.ctx, self.service).to_dict())
        self.assertNotIn("777", report)
        self.assertIn("Anti-nuke · off", report)

    async def test_all_security_entry_points_require_guild_administrator(self):
        ctx = NS(guild=self.a, author=self.a.members[4])
        for name in (
            "security",
            "security audit",
            "security dashboard",
            "security raid",
            "security setup",
        ):
            cmd = bot.get_command(name)
            self.assertIsNotNone(cmd.cooldown)
            with self.assertRaises(commands.MissingPermissions):
                await discord.utils.async_all(check(ctx) for check in cmd.checks)


class PanelTests(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        self.guild = Guild()
        self.service = Protection(NS(user=self.guild.me), Path(tmp.name), lambda: {})
        self.ctx = NS(guild=self.guild, author=self.guild.members[self.guild.owner_id])
        self.panel = SecurityPanel(self.ctx, self.service, "home")
        self.click = NS(
            response=AsyncMock(),
            original_response=AsyncMock(),
            message=AsyncMock(),
            guild_id=self.guild.id,
            user=self.ctx.author,
        )

    async def press(self, label):
        button = next(b for b in self.panel.children if b.label == label)
        await button.callback(self.click)

    async def test_navigation_does_not_change_settings(self):
        for label in ("Anti-nuke", "Spam filter", "Exemptions", "Overview"):
            await self.press(label)
            self.assertLessEqual(len(self.panel.embed().fields), 5)
        self.assertFalse(self.service.state.data)
        self.click.guild_id += 1
        self.assertFalse(await self.panel.interaction_check(self.click))

    async def test_alerts_require_channel_and_cannot_downgrade_quarantine(self):
        await self.press("Anti-nuke")
        button = next(b for b in self.panel.children if b.label == "Enable alerts only")
        await button.callback(self.click)
        self.assertEqual(self.service.config(self.guild.id)["antinuke"], "off")
        self.service.update(self.guild.id, alert_channel=self.guild.channel().id)
        await button.callback(self.click)
        self.assertEqual(self.service.config(self.guild.id)["antinuke"], "alerts")
        await self.press("Review quarantine")
        self.assertEqual(self.service.config(self.guild.id)["antinuke"], "alerts")
        self.assertIsInstance(
            self.click.response.edit_message.await_args.kwargs["view"],
            EnableQuarantineView,
        )
        self.service.update(self.guild.id, antinuke="quarantine")
        await button.callback(self.click)
        self.assertEqual(self.service.config(self.guild.id)["antinuke"], "quarantine")

    async def test_threshold_form_rejects_stale_and_invalid_input(self):
        await self.press("Anti-nuke")
        await self.press("Edit threshold")
        modal = self.click.response.send_modal.await_args.args[0]
        modal.count._value, modal.seconds._value = "22", "20"
        await modal.on_submit(self.click)
        self.assertEqual(self.service.config(self.guild.id)["threshold"], 3)
        modal.count._value = "4"
        await self.service.set_threshold(self.guild.id, 5, 15)
        await modal.on_submit(self.click)
        self.assertEqual(self.service.config(self.guild.id)["threshold"], 5)
        modal = ThresholdModal(self.panel)
        modal.count._value, modal.seconds._value = "4", "20"
        await modal.on_submit(self.click)
        self.assertEqual(self.service.config(self.guild.id)["threshold"], 4)

    async def switch(self, choice):
        menu = next(item for item in self.panel.children if isinstance(item, ProtectionSwitch))
        self.assertIn(choice, [option.value for option in menu.options])
        menu._values = [choice]
        await menu.callback(self.click)

    def modes(self):
        cfg = self.service.config(self.guild.id)
        return [cfg[key] for key in ProtectionSwitch.NAMES]

    async def test_every_protection_can_be_switched_off_and_on_from_the_overview(self):
        self.service.update(self.guild.id, alert_channel=self.guild.channel().id, antinuke="quarantine",
                            automod="delete", raid_mode="contain", recovery="auto")
        self.panel.refresh_buttons()
        for index, key in enumerate(ProtectionSwitch.NAMES):
            await self.switch(key)
            self.assertEqual(self.modes()[index], "off")
        self.assertEqual(self.panel.embed().description, "## 0 of 4 protections on")
        self.assertNotIn("all", [o.value for item in self.panel.children if isinstance(item, ProtectionSwitch)
                                 for o in item.options])
        for key in ProtectionSwitch.NAMES:
            await self.switch(key)
        self.assertEqual(self.modes(), ["alerts", "alerts", "alerts", "approval"])

    async def test_everything_can_be_switched_off_at_once_without_an_alert_channel(self):
        self.service.update(self.guild.id, antinuke="alerts", automod="delete", raid_mode="alerts", recovery="approval")
        self.panel.refresh_buttons()
        await self.switch("all")
        self.assertEqual(self.modes(), ["off"] * 4)
        report = str(self.panel.embed().to_dict())
        self.assertNotIn("Next step", report)  # Something switched off isn't a problem to fix.
        self.assertNotIn("Needs fixing", report)

    async def test_the_overview_menu_is_only_for_the_owner_and_needs_an_alert_channel(self):
        self.service.update(self.guild.id, raid_mode="off")
        self.panel.refresh_buttons()
        await self.switch("raid_mode")
        self.assertEqual(self.modes()[2], "off")
        self.assertTrue(self.click.response.send_message.await_args.kwargs["ephemeral"])
        self.service.update(self.guild.id, automod="delete")
        self.panel.refresh_buttons()
        self.click.user = self.guild.members[1]
        await self.switch("automod")
        self.assertEqual(self.modes()[1], "delete")

    async def test_audit_button_shows_private_result(self):
        await self.press("Run audit")
        self.assertTrue(self.click.response.send_message.await_args.kwargs["ephemeral"])
