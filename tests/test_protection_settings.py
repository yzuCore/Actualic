"""Protection settings, exemptions and who may change them."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord

import bot
from core.command_input import OwnerSettingsRequired
from core.command_ui import UsageError
from security.security_features import Protection
from security.quarantine_records import QuarantineRecords
from security.protection_rules import gained_permissions
from tests.fixtures import TempFolderCase
from tests.support import Guild


class ProtectionSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def test_whitelist_adds_current_exemption_without_legacy_config(self):
        from security.antinuke_shortcuts import whitelist

        guild = Guild()
        with tempfile.TemporaryDirectory() as directory:
            target = NS(id=4, guild=guild, mention="<@4>")
            service = Protection(NS(user=guild.me), Path(directory), lambda: {})
            service.update(guild.id, antinuke="alerts")
            ctx = NS(guild=guild, author=guild.members[guild.owner_id],
                     bot=NS(protection=service), send=AsyncMock(), clean_prefix=".")
            await whitelist.callback(ctx, "add", target)
            self.assertEqual(service.config(guild.id)["exempt_users"], [4])
            await whitelist.callback(ctx, "remove", target)
            self.assertEqual(service.config(guild.id)["exempt_users"], [])

    async def test_current_remove_retires_legacy_exemption_and_survives_reopen(self):
        guild = Guild()
        legacy = {str(guild.id): {"whitelisted_users": [4]}}
        owner = guild.members[guild.owner_id]
        with tempfile.TemporaryDirectory() as directory:
            target = NS(id=4, guild=guild, mention="<@4>")
            service = Protection(NS(user=guild.me), Path(directory), lambda: legacy)
            self.assertTrue(service.exempt(guild, 4))
            with self.assertRaises(OwnerSettingsRequired):
                await service.change_exemption(guild, guild.members[1], "add", target)
            await service.change_exemption(guild, owner, "remove", target)
            reopened = Protection(NS(user=guild.me), Path(directory), lambda: legacy)
            self.assertFalse(reopened.exempt(guild, 4))
            self.assertEqual(legacy[str(guild.id)]["whitelisted_users"], [4])
            await reopened.change_exemption(guild, owner, "add", target)
            self.assertTrue(reopened.exempt(guild, 4))

    async def test_revocations_are_removed_from_rollback_reader(self):
        from database.storage import get_record, update_record

        guild = Guild()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "anti_nuke_config.json"
            update_record(legacy, guild.id, lambda _: {
                "whitelisted_users": [4, 5, 6], "whitelisted_roles": [20], "enabled": True,
            })
            update_record(root / "protection_settings.json", guild.id,
                          lambda _: {"revoked_legacy_exempt_users": [4]})
            service = Protection(NS(user=guild.me), root)
            owner = guild.members[guild.owner_id]
            await service.change_exemption(guild, owner, "remove", NS(id=5, guild=guild))
            self.assertEqual(get_record(legacy, guild.id), {
                "whitelisted_users": [6], "whitelisted_roles": [20], "enabled": True,
            })
            self.assertEqual(service.exemption_ids(guild.id, "users"), {6})

    async def test_guided_setup_rejects_changes_to_effective_legacy_roles(self):
        guild = Guild()
        with tempfile.TemporaryDirectory() as directory:
            legacy = {str(guild.id): {"whitelisted_roles": [20]}}
            service = Protection(NS(user=guild.me), Path(directory), lambda: legacy)
            snapshot = service.config(guild.id)
            legacy[str(guild.id)]["whitelisted_roles"].append(21)
            with self.assertRaisesRegex(UsageError, "Exemptions changed"):
                await service.apply_setup(guild.id, snapshot, {"alert_channel": 123}, expected_roles={20})

    async def test_protection_setup_rejects_stale_preview_and_preserves_other_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            guild = Guild()
            service = Protection(NS(user=guild.me), Path(directory), lambda: {})
            review = service.config(guild.id)
            service.update(guild.id, raid_count=15)
            await service.apply_setup(guild.id, review, {"antinuke": "alerts", "alert_channel": 123})
            result = service.config(guild.id)
            self.assertEqual((result["antinuke"], result["raid_count"]), ("alerts", 15))
            with self.assertRaisesRegex(UsageError, "settings changed"):
                await service.apply_setup(guild.id, review, {"recovery": "approval"})
            self.assertEqual(service.config(guild.id)["recovery"], "off")

    async def test_details_denied_after_admin_revocation(self):
        member = NS(id=42, guild_permissions=discord.Permissions.none())
        guild = NS(id=2, fetch_member=AsyncMock(return_value=member))
        view = QuarantineRecords(NS(author=member, guild=guild), NS())
        view.selection = ("12", 30)
        interaction = NS(
            user=member, response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock())
        )
        await view.details.callback(interaction)
        self.assertIn("Administrator", interaction.followup.send.await_args.args[0])

    def test_escalation_only_includes_new_sensitive_flags(self):
        entry = NS(action=discord.AuditLogAction.role_update,
                   before=NS(permissions=discord.Permissions(manage_channels=True)),
                   after=NS(permissions=discord.Permissions(manage_channels=True, manage_roles=True, send_messages=True)))
        self.assertEqual(gained_permissions(entry), ["manage roles"])


class AlertDestinationTests(TempFolderCase):
    async def test_public_alert_destination_blocks_delivery(self):
        guild = Guild()
        channel = guild.channel()
        permissions = lambda member: discord.Permissions.all()
        channel.permissions_for = permissions
        service = Protection(NS(user=guild.me), self.root, lambda: {})
        service.update(guild.id, alert_channel=channel.id)
        with self.assertRaises(UsageError):
            service.validate_alert_channel(guild)
        await service.alert(guild, "Moderator event", "Private details", key="fixture")
        channel.send.assert_not_awaited()

    async def test_legacy_exemption_rejects_everyone(self):
        guild = Guild()
        guild.default_role.guild = guild
        from security.antinuke_shortcuts import whitelist
        from security.security_features import Protection
        protection = Protection(NS(user=guild.me), self.root, lambda: {})
        ctx = NS(guild=guild, author=guild.members[guild.owner_id], bot=NS(protection=protection))
        with self.assertRaises(UsageError):
            await whitelist.callback(ctx, "add", guild.default_role)
