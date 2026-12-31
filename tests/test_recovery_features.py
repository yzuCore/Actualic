import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

import bot as app
from security.recovery_features import Recovery
from security.protection_commands import install_protection
from tests.support import Guild


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parent.parent
        )
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
        self.addAsyncCleanup(self.bot.close)
        self.guild = Guild()
        self.service = install_protection(self.bot, self.root, lambda: {})
        self.recovery = self.service.recovery
        self.service.alert = AsyncMock()
        self.actor = self.guild.members[1]
        self.ctx = NS(guild=self.guild, author=self.actor, send=AsyncMock())
        self.channel = self.guild.channel()
        self.channel.category_id = None
        self.channel.permissions_synced = False
        self.channel.nsfw = True
        self.channel.topic = "Private planning"
        self.channel.slowmode_delay = 10
        self.channel.default_auto_archive_duration = 1440
        self.channel.default_thread_slowmode_delay = 5
        self.channel.overwrites = {
            discord.Object(
                id=self.guild.id, type=discord.Role
            ): discord.PermissionOverwrite(view_channel=False)
        }
        self.guild.create_text_channel = AsyncMock(return_value=NS(id=999, mention="<#999>"))
        self.entry = NS(
            action=discord.AuditLogAction.channel_delete,
            target=self.channel,
            guild=self.guild,
            created_at=discord.utils.utcnow(),
            user_id=4,
        )

    def mode(self, mode):
        self.service.update(self.guild.id, recovery=mode)

    def case(self):
        return self.recovery.records(self.guild)[str(self.channel.id)]

    async def test_off_and_persisted_approval(self):
        await self.recovery.deleted(self.channel)
        self.assertFalse(self.recovery.records(self.guild))
        self.mode("approval")
        await self.recovery.deleted(self.channel)
        await self.recovery.audit(self.entry)
        self.guild.create_text_channel.assert_not_awaited()
        restarted = Recovery(self.service, self.root)
        result = await restarted.restore(
            self.guild, self.channel.id, reviewer=self.actor
        )
        self.assertIn("999", result)
        opts = self.guild.create_text_channel.await_args.kwargs
        self.assertEqual(opts["topic"], "Private planning")
        self.assertTrue(opts["nsfw"])
        self.assertIs(opts["overwrites"][self.guild.default_role].view_channel, False)
        await restarted.restore(self.guild, self.channel.id, reviewer=self.actor)
        self.guild.create_text_channel.assert_awaited_once()

    async def test_auto_accepts_either_event_order_and_deduplicates(self):
        self.mode("auto")
        await self.recovery.audit(self.entry)
        await self.recovery.deleted(self.channel)
        await self.recovery.audit(self.entry)
        await self.recovery.deleted(self.channel)
        self.assertEqual(self.case()["state"], "restored")
        self.guild.create_text_channel.assert_awaited_once()
        self.channel.id += 1
        await self.recovery.deleted(self.channel)
        self.assertEqual(self.case()["state"], "pending")
        await self.recovery.audit(self.entry)
        self.assertEqual(self.case()["state"], "restored")
        self.assertEqual(self.guild.create_text_channel.await_count, 2)

    async def test_stale_wrong_type_and_exempt_actor_stay_pending(self):
        from datetime import timedelta

        self.mode("auto")
        await self.recovery.deleted(self.channel)
        self.entry.created_at -= timedelta(seconds=65)
        await self.recovery.audit(self.entry)
        self.entry.created_at = discord.utils.utcnow()
        self.entry.action = discord.AuditLogAction.role_delete
        await self.recovery.audit(self.entry)
        self.entry.action = discord.AuditLogAction.channel_delete
        self.service.update(self.guild.id, exempt_roles=[self.guild.mod.id])
        await self.recovery.audit(self.entry)
        self.guild.create_text_channel.assert_not_awaited()
        self.assertEqual(self.case()["state"], "pending")

    async def test_actualics_own_deletions_are_not_cases_in_either_order(self):
        import time

        self.mode("auto")
        self.recovery.notice_delay = 0
        self.service.bot = NS(user=self.guild.me)
        own = NS(**dict(vars(self.entry), user_id=self.guild.me.id))
        await self.recovery.audit(own)
        await self.recovery.deleted(self.channel)
        self.assertNotIn(str(self.channel.id), self.recovery.records(self.guild))
        self.channel.id += 1
        own.target = self.channel
        self.recovery.notice_delay = 0.5
        await self.recovery.deleted(self.channel)
        await self.recovery.audit(own)
        await asyncio.gather(*self.recovery.pending_notices)
        self.assertEqual(self.case()["state"], "dismissed")
        self.service.alert.assert_not_awaited()
        self.guild.create_text_channel.assert_not_awaited()
        self.mode("approval")
        self.channel.id += 1
        await self.recovery.deleted(self.channel)
        await asyncio.gather(*self.recovery.pending_notices)
        self.service.alert.assert_awaited_once()
        self.assertEqual(self.case()["state"], "pending")
        old = dict(self.case(), observed=time.time() - 31 * 86400)
        self.recovery.save(self.guild, self.channel.id, old)
        self.recovery.save(self.guild, 1, dict(old, observed=time.time()))
        self.assertNotIn(str(self.channel.id), self.recovery.records(self.guild))

    async def test_many_deletions_at_once_share_one_alert(self):
        self.mode("approval")
        self.recovery.notice_delay = 0
        all_deleted = asyncio.Event()
        with patch("security.recovery_features.asyncio.sleep", lambda seconds: all_deleted.wait()):
            for _ in range(12):
                self.channel.id += 1
                await self.recovery.deleted(self.channel)
            all_deleted.set()
            await asyncio.gather(*self.recovery.pending_notices)
        self.service.alert.assert_awaited_once()
        self.assertIn("12 channels and roles were deleted", self.service.alert.await_args.args[2])
        self.assertEqual(self.recovery.unsent, {})

    async def test_chat_backup_autorestore_brings_back_exempt_deletions(self):
        backups = NS(always_restore=lambda guild_id, channel_id: self.always)
        self.service.bot = NS(user=None, get_cog=lambda name: backups if name == "ChatBackup" else None,
                              dispatch=lambda *args: None)
        self.service.update(self.guild.id, exempt_roles=[self.guild.mod.id])
        self.always = False
        self.mode("auto")
        await self.recovery.deleted(self.channel)
        await self.recovery.audit(self.entry)
        self.guild.create_text_channel.assert_not_awaited()
        self.assertEqual(self.case()["state"], "pending")
        self.always = True
        self.mode("off")
        self.channel.id += 1
        self.entry.created_at = discord.utils.utcnow()
        await self.recovery.deleted(self.channel)
        await self.recovery.audit(self.entry)
        self.guild.create_text_channel.assert_awaited_once()
        self.assertEqual(self.case()["state"], "restored")

    async def test_missing_deny_role_refuses_creation(self):
        self.mode("approval")
        self.channel.overwrites = {
            discord.Object(id=777, type=discord.Role): discord.PermissionOverwrite(
                view_channel=False
            )
        }
        await self.recovery.deleted(self.channel)
        response = await self.recovery.restore(
            self.guild, self.channel.id, reviewer=self.actor
        )
        self.assertIn("777", response)
        self.assertEqual(self.case()["state"], "pending")
        self.guild.create_text_channel.assert_not_awaited()

    async def test_interrupted_creation_cannot_duplicate_after_restart(self):
        self.mode("auto")
        self.guild.create_text_channel.side_effect = TimeoutError
        await self.recovery.deleted(self.channel)
        await self.recovery.audit(self.entry)
        self.assertEqual(self.case()["state"], "creating")
        restarted = Recovery(self.service, self.root)
        await restarted.restore(self.guild, self.channel.id, reviewer=self.actor)
        self.guild.create_text_channel.assert_awaited_once()

    async def test_channel_created_private_for_current_quarantinee(self):
        self.mode("approval")
        self.service.quarantine.running.add((self.guild.id, 4))
        await self.service.quarantine.save_member(
            self.guild.id, 4, {"status": "active", "overwrites": {}}
        )
        await self.recovery.deleted(self.channel)
        await self.recovery.restore(self.guild, self.channel.id, reviewer=self.actor)
        overwrites = self.guild.create_text_channel.await_args.kwargs["overwrites"]
        member = next(m for m in overwrites if m.id == 4)
        self.assertIs(overwrites[member].view_channel, False)
        saved = self.service.quarantine.active(self.guild.id, 4)
        self.assertEqual(
            saved["overwrites"]["999"], dict(existed=False, view=None, send=None)
        )

    async def test_category_relinks_only_children_still_unparented(self):
        self.mode("approval")
        category = self.guild.channel(category=True)
        category.nsfw = False
        category.type = discord.ChannelType.category
        category.category_id = None
        category.permissions_synced = False
        category.overwrites = {}
        other = self.guild.channel()
        other.category_id = 888
        self.channel.category_id = None
        category.channels = [self.channel, other]
        new = Mock(spec=discord.CategoryChannel)
        new.id = 500
        self.guild.create_category = AsyncMock(return_value=new)
        await self.recovery.deleted(category)
        self.channel.edit = AsyncMock()
        await self.recovery.restore(self.guild, category.id, reviewer=self.actor)
        self.assertEqual(self.channel.edit.await_args.kwargs["category"], new)
        self.assertFalse(self.channel.edit.await_args.kwargs["sync_permissions"])
        other.edit.assert_not_awaited()

    async def test_privileged_role_created_unassigned_without_elevated_grants(self):
        self.mode("approval")
        role = Mock(spec=discord.Role)
        role.id = 8
        role.guild = self.guild
        role.managed = role.hoist = role.mentionable = False
        role.is_default.return_value = False
        role.name = "Moderation"
        role.position = 4
        role.colour = discord.Colour(123)
        role.permissions = discord.Permissions(administrator=True)
        replacement = NS(id=700, mention="<@&700>", edit=AsyncMock())
        self.guild.create_role = AsyncMock(return_value=replacement)
        await self.recovery.deleted(role)
        await self.recovery.restore(self.guild, 8, reviewer=self.actor)
        self.assertEqual(
            self.guild.create_role.await_args.kwargs["permissions"].value, 0
        )
        replacement.edit.assert_awaited_once()
        self.assertIn("position", replacement.edit.await_args.kwargs)

    async def test_manual_q_confirms_even_with_anti_nuke_off_and_can_release(self):
        self.assertIs(app.bot.get_command("q"), app.bot.get_command("quarantine"))
        self.guild.create_text_channel = AsyncMock(side_effect=self.guild.text)
        member = self.guild.members[4]
        await self.bot.get_command("q").callback(
            self.ctx, member, reason="Deleted a staff role"
        )
        view = self.ctx.send.await_args.kwargs["view"]
        self.assertFalse(self.service.quarantine.active(100, 4))
        interaction = NS(
            user=self.actor,
            response=NS(edit_message=AsyncMock(), send_message=AsyncMock()),
            followup=NS(send=AsyncMock()),
        )
        await view.confirm.callback(interaction)
        await view.confirm.callback(interaction)
        record = self.service.quarantine.active(100, 4)
        self.assertEqual(record["requested_by"], self.actor.id)
        self.assertIn("Deleted a staff role", record["reason"])
        member.edit.assert_awaited_once()
        await self.bot.get_command("q release").callback(self.ctx, 4)
        self.assertFalse(self.service.quarantine.active(100, 4))
        self.assertIn(self.guild.mod, member.roles)

    async def test_manual_q_rechecks_promotions_and_exemptions(self):
        self.guild.create_text_channel = AsyncMock(side_effect=self.guild.text)
        member = self.guild.members[4]
        await self.bot.get_command("q").callback(
            self.ctx, member, reason="review activity"
        )
        view = self.ctx.send.await_args.kwargs["view"]
        member.roles.append(self.guild.admin)
        interaction = NS(
            user=self.actor,
            response=NS(edit_message=AsyncMock()),
            followup=NS(send=AsyncMock()),
        )
        await view.confirm.callback(interaction)
        self.assertIn("below yours", interaction.followup.send.await_args.args[0])
        member.edit.assert_not_awaited()
        member.roles.remove(self.guild.admin)
        self.service.update(100, exempt_users=[4])
        with self.assertRaises(commands.BadArgument):
            await self.bot.get_command("q").callback(self.ctx, member, reason="review")
        member.edit.assert_not_awaited()
