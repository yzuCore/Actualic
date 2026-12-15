"""New bots, webhooks and integrations."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord

from tests.fixtures import ProtectionCase


class BotAndWebhookGuardTests(ProtectionCase):
    async def test_webhook_alert_is_independent_of_core_antinuke_mode(self):
        self.service.alert = AsyncMock()
        entry = NS(guild=self.guild, action=discord.AuditLogAction.webhook_create,
                   user_id=4, id=10001, target=NS(id=345), created_at=discord.utils.utcnow())
        await self.service.audit(entry)
        self.service.alert.assert_not_awaited()
        self.service.update(self.guild.id, alert_webhooks=True)
        await self.service.audit(entry)
        await self.service.audit(entry)
        self.service.alert.assert_awaited_once()
        self.assertEqual(self.service.alert.call_args.args[1], "Webhook created")

    async def test_integration_alerts_are_opt_in_and_deduplicated(self):
        entry = self.entry(10, action=discord.AuditLogAction.bot_add)
        await self.service.audit(entry)
        self.channel.send.assert_not_awaited()
        self.service.update(100, alert_bots=True)
        await self.service.audit(entry)
        await self.service.audit(entry)
        await self.service.audit(
            self.entry(11, action=discord.AuditLogAction.webhook_create)
        )
        self.channel.send.assert_awaited_once()
        self.assertIn("bot added", self.channel.send.await_args.kwargs["embed"].title)

    async def test_optional_integration_containment_uses_existing_threshold(self):
        self.service.update(
            100,
            antinuke="quarantine",
            alert_bots=True,
            contain_integrations=True,
            threshold=2,
        )
        apply = self.service.quarantine.apply = AsyncMock(return_value="Quarantined")
        await self.service.audit(self.entry(20, action=discord.AuditLogAction.bot_add))
        apply.assert_not_awaited()
        await self.service.audit(self.entry(21, action=discord.AuditLogAction.bot_add))
        apply.assert_awaited_once()
        self.assertEqual(apply.await_args.args[1], 4)

    async def test_integration_guard_is_off_by_default(self):
        self.added_bot()
        apply = self.service.quarantine.apply = AsyncMock(return_value="Quarantined")
        await self.service.audit(self.bot_entry(30))
        apply.assert_not_awaited()

    async def test_guard_quarantines_a_new_bot_but_not_its_adder_without_antinuke_quarantine(self):
        _, managed = self.added_bot()
        self.service.update(100, guard_integrations=True)
        apply = self.service.quarantine.apply = AsyncMock(return_value="Quarantined.")
        self.service.alert = AsyncMock()
        await self.service.audit(self.bot_entry(31))
        await self.service.audit(self.bot_entry(31))
        apply.assert_awaited_once()
        self.assertEqual(apply.await_args.args[1], 7)
        self.assertEqual(apply.await_args.kwargs["automatic"], "integration_guard")
        # The bot's own role can't be removed, so its permissions are cleared instead.
        self.assertEqual(managed.permissions.value, 0)
        description = self.service.alert.await_args.args[2]
        self.assertIn("isn't set to quarantine", description)
        self.assertEqual(self.service.alert.await_args.args[1], "Unapproved bot contained")

    async def test_guard_also_quarantines_the_adder_when_antinuke_quarantines(self):
        self.added_bot()
        self.service.update(100, guard_integrations=True, antinuke="quarantine")
        apply = self.service.quarantine.apply = AsyncMock(return_value="Quarantined.")
        self.service.alert = AsyncMock()
        await self.service.audit(self.bot_entry(32))
        self.assertEqual([call.args[1] for call in apply.await_args_list], [7, 4])
        self.assertNotIn("automatic", apply.await_args_list[1].kwargs)

    async def test_guard_saves_the_bot_role_permissions_for_release(self):
        _, managed = self.added_bot()
        original = managed.permissions.value
        self.service.update(100, guard_integrations=True)
        self.service.quarantine.apply = AsyncMock(return_value="Quarantined.")
        self.service.quarantine.active = Mock(return_value={"status": "active", "roles": []})
        save = self.service.quarantine.save_member = AsyncMock()
        self.service.alert = AsyncMock()
        await self.service.audit(self.bot_entry(33))
        self.assertEqual(save.await_args.args[2]["managed_permissions"], {"70": original})
        self.assertIn("come back if you release it", self.service.alert.await_args.args[2])

    async def test_guard_leaves_bots_added_by_the_owner_or_exempt_members_alone(self):
        self.added_bot()
        self.service.update(100, guard_integrations=True, antinuke="quarantine", exempt_users=[5])
        apply = self.service.quarantine.apply = AsyncMock(return_value="Quarantined.")
        await self.service.audit(self.bot_entry(34, actor=99))
        await self.service.audit(self.bot_entry(35, actor=5))
        apply.assert_not_awaited()

    async def test_guard_refuses_a_bot_whose_role_is_above_actualic(self):
        _, managed = self.added_bot(position=95)
        self.service.update(100, guard_integrations=True)
        apply = self.service.quarantine.apply = AsyncMock(return_value="Quarantined.")
        self.service.alert = AsyncMock()
        await self.service.audit(self.bot_entry(36))
        apply.assert_not_awaited()
        managed.edit.assert_not_awaited()
        self.assertIn("Kick it", self.service.alert.await_args.args[2])

    async def test_guard_deletes_a_new_webhook(self):
        hook = NS(id=345, name="Free Nitro", channel_id=self.channel.id, delete=AsyncMock())
        self.guild.webhooks = AsyncMock(return_value=[NS(id=1, name="Other", channel_id=None), hook])
        self.service.update(100, guard_integrations=True, antinuke="quarantine")
        apply = self.service.quarantine.apply = AsyncMock(return_value="Quarantined.")
        self.service.alert = AsyncMock()
        await self.service.audit(NS(guild=self.guild, action=discord.AuditLogAction.webhook_create,
                                    user_id=4, id=10002, target=NS(id=345), created_at=discord.utils.utcnow()))
        hook.delete.assert_awaited_once()
        self.assertEqual([call.args[1] for call in apply.await_args_list], [4])
        self.assertEqual(self.service.alert.await_args.args[1], "Unapproved webhook removed")
        self.assertIn("Free Nitro", self.service.alert.await_args.args[2])

    async def test_guarded_bot_is_really_quarantined_and_release_restores_its_role(self):
        bot, managed = self.added_bot()
        original = managed.permissions.value
        self.service.update(100, guard_integrations=True)
        self.service.alert = AsyncMock()
        await self.service.audit(self.bot_entry(40))
        record = self.service.quarantine.active(100, 7)
        self.assertEqual(record["status"], "active")
        self.assertEqual(record["managed_permissions"], {"70": original})
        self.assertIn(managed, bot.roles)
        self.assertEqual(managed.permissions.value, 0)
        self.assertFalse(self.channel.overwrites_for(bot).view_channel)
        result = await self.service.quarantine.release(self.ctx, 7)
        self.assertIn("released", result)
        self.assertEqual(managed.permissions.value, original)
        self.assertIsNone(self.service.quarantine.active(100, 7))
