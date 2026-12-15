"""Spotting raids and mass deletions, and who is ignored."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

import bot as botmod
from security.security_features import Protection
from tests.fixtures import ProtectionCase
from tests.support import Member


class AntiNukeTests(ProtectionCase):
    async def test_modes_default_off_even_with_legacy_enabled(self):
        service = Protection(
            self.bot, self.root / "absent", lambda: {"100": {"enabled": True}}
        )
        self.assertEqual(service.config(100)["antinuke"], "off")
        await service.audit(self.entry(1))
        self.channel.send.assert_not_awaited()
        self.assertFalse(await service.moderate(self.message(2, mentions=8)))

    async def test_audit_counts_distinct_fresh_actor_entries_only(self):
        self.service.update(100, antinuke="alerts")
        entry = self.entry(1)
        await self.service.audit(entry)
        await self.service.audit(entry)
        await self.service.audit(self.entry(2, age=20))
        await self.service.audit(self.entry(3, actor=5))
        self.channel.send.assert_not_awaited()
        await self.service.audit(self.entry(4))
        await self.service.audit(
            self.entry(5, action=discord.AuditLogAction.role_delete)
        )
        self.channel.send.assert_awaited_once()
        self.assertIn("`4`", self.channel.send.call_args.kwargs["embed"].description)
        self.guild.members[4].edit.assert_not_awaited()

    async def test_owner_bot_exempt_role_and_unknown_actor_never_trigger(self):
        self.service.update(
            100, antinuke="quarantine", threshold=1, exempt_roles=[self.guild.mod.id]
        )
        with patch.object(
            self.service.quarantine, "apply", new_callable=AsyncMock
        ) as apply:
            for i, actor in enumerate((3, 99, 4, None)):
                await self.service.audit(self.entry(i + 10, actor=actor))
            apply.assert_not_awaited()

    async def test_raid_signal_and_alert_budget(self):
        self.service.update(100, automod="alerts")
        for uid in range(10, 20):
            self.guild.members[uid] = Member(self.guild, uid, [self.guild.default_role])
            await self.service.moderate(self.message(uid, actor=uid, mentions=8))
        embeds = [call.kwargs["embed"] for call in self.channel.send.call_args_list]
        self.assertEqual(sum(e.title == "Automoderation" for e in embeds), 5)
        self.assertEqual(sum(e.title == "Possible coordinated spam" for e in embeds), 1)

    async def test_configuration_change_clears_old_burst_evidence(self):
        self.service.update(100, antinuke="alerts", threshold=3)
        await self.service.audit(self.entry(1))
        await self.service.audit(self.entry(2))
        self.service.update(100, threshold=2)
        await self.service.audit(self.entry(3))
        self.channel.send.assert_not_awaited()

    async def test_new_commands_are_registered_with_admin_checks(self):
        for name in ("archivenuke", "protection", "automod", "antinuke", "quarantine"):
            command = botmod.bot.get_command(name)
            self.assertIsNotNone(command)
            self.assertGreaterEqual(len(command.checks), 2)


class AutoModTests(ProtectionCase):
    async def test_automod_mentions_repeat_edits_exemptions_and_snipe_marker(self):
        self.service.update(100, automod="delete")
        mention = self.message(1, mentions=6)
        self.assertTrue(await self.service.moderate(mention))
        mention.delete.assert_awaited_once()
        self.assertTrue(self.service.was_deleted(1))
        for i in range(2, 6):
            msg = self.message(i, text="same text")
            deleted = await self.service.moderate(msg)
            self.assertEqual(deleted, i == 5)
        edited = self.message(6, mentions=7)
        self.assertTrue(await self.service.moderate(edited, edited=True))
        self.service.update(100, exempt_roles=[self.guild.mod.id])
        ignored = self.message(7, mentions=10)
        self.assertFalse(await self.service.moderate(ignored))
        ignored.delete.assert_not_awaited()

    async def test_failed_delete_reports_instead_of_claiming_success(self):
        self.service.update(100, automod="delete")
        msg = self.message(1, mentions=6)
        msg.delete.side_effect = discord.Forbidden(
            NS(status=403, reason="denied"), "denied"
        )
        self.assertFalse(await self.service.moderate(msg))
        self.assertIn(
            "not deleted", self.channel.send.call_args.kwargs["embed"].description
        )

    async def test_timeouts_apply_only_when_chosen_and_follow_a_settings_change(self):
        with patch("security.auto_actions.punish", new_callable=AsyncMock, return_value="Timed out") as punish:
            self.service.update(100, automod="delete")
            await self.service.moderate(self.message(1, mentions=6))
            punish.assert_not_awaited()
            await self.service.set_spam_response(self.guild, "timeout", 600)
            self.assertEqual(self.service.config(100)["automod"], "delete", "older releases must still understand it")
            self.service.alert_times.clear()  # Alerts about one member are limited, and this is the second.
            await self.service.moderate(self.message(2, mentions=6))
            self.assertEqual(punish.await_args.kwargs["seconds"], 600)
            self.assertIn("Timed out for 10m", self.channel.send.call_args.kwargs["embed"].description)
            still_on = punish.await_args.kwargs["still_authorized"]
            self.assertTrue(still_on())
            await self.service.set_spam_response(self.guild, "alerts")
            self.assertFalse(still_on())
            self.assertEqual(self.service.config(100)["spam_timeout"], 0)
