import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

import bot as botmod
from core.command_ui import UsageError
from security.quarantine_records import QuarantineRecords
from tests.fixtures import ProtectionCase


class QuarantineReleaseTests(ProtectionCase):
    def allow(self, *channels):
        for channel in channels:
            channel.overwrites[self.guild.members[4]] = discord.PermissionOverwrite(view_channel=True)

    async def test_release_http_failure_is_persisted_and_retried_after_restart(self):
        from core.command_ui import UsageError
        from security.quarantine_features import QuarantineManager

        self.service.update(100, antinuke="quarantine")
        second = self.guild.channel("second")
        self.allow(second, self.channel)
        await self.service.quarantine.apply(self.guild, 4, "test")
        room_id = self.service.quarantine.active(100, 4)["room_id"]
        original = second.set_permissions.side_effect
        second.set_permissions.side_effect = discord.Forbidden(
            NS(status=403, reason="denied"), "denied"
        )
        self.channel.set_permissions.reset_mock()
        with self.assertRaisesRegex(UsageError, "Release is incomplete"):
            await self.service.quarantine.release(self.ctx, 4)
        self.channel.set_permissions.assert_awaited_once()
        manager = QuarantineManager(self.bot, self.root, self.service)
        record = manager.active(100, 4)
        self.assertEqual(record["status"], "release_partial")
        self.assertEqual(record["room_id"], room_id)
        self.assertIn(str(self.channel.id), record["release_channels"])
        self.assertIn(self.guild.mod.id, record["roles"])
        second.set_permissions.side_effect = original
        await manager.release(self.ctx, 4)
        self.channel.set_permissions.assert_awaited_once()
        self.assertIsNone(manager.active(100, 4))
        self.assertIn(self.guild.mod, self.guild.members[4].roles)

    async def test_new_release_records_keep_legacy_and_repeat_history(self):
        manager = self.service.quarantine
        manager.state.put(100, {"released": {"4": {"reason": "legacy"}}})
        self.service.update(100, antinuke="quarantine")
        for reason in ("first", "second"):
            await manager.apply(self.guild, 4, reason)
            await manager.release(self.ctx, 4)

        from security.quarantine_features import QuarantineManager

        reopened = QuarantineManager(self.bot, self.root, self.service)
        records = reopened.state.data["100"]["released"]
        self.assertEqual(records["4"], {"reason": "legacy"})
        self.assertEqual(
            {
                entry["reason"]
                for entry in records.values()
                if entry.get("member_id") == 4
            },
            {"first", "second"},
        )
        from database.storage import _connection

        with _connection(self.root) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    async def test_release_rechecks_hierarchy_before_restoring_roles(self):
        self.service.update(100, antinuke="quarantine")
        await self.service.quarantine.apply(self.guild, 4, "test")
        self.guild.mod.position = 100
        self.guild.members[4].edit.reset_mock()
        with self.assertRaises(commands.CheckFailure):
            await self.service.quarantine.release(self.ctx, 4)
        self.guild.members[4].edit.assert_not_awaited()

    async def test_release_checkpoints_successful_writes_and_resumes_after_reopen(self):
        from security.quarantine_features import QuarantineManager

        self.service.update(100, antinuke="quarantine")
        failed = self.guild.channel("fails")
        completed = self.guild.channel("works")
        self.allow(failed, completed)
        await self.service.quarantine.apply(self.guild, 4, "test")
        original = failed.set_permissions.side_effect
        failed.set_permissions.side_effect = discord.Forbidden(NS(status=403, reason="denied"), "denied")
        with self.assertRaisesRegex(botmod.UsageError, "Release is incomplete"):
            await self.service.quarantine.release(self.ctx, 4)
        record = self.service.quarantine.active(100, 4)
        self.assertEqual(record["status"], "release_partial")
        self.assertIn(str(completed.id), record["release_channels"])
        completed.set_permissions.reset_mock()
        failed.set_permissions.side_effect = original
        reopened = QuarantineManager(self.bot, self.root, self.service)
        await reopened.release(self.ctx, 4)
        completed.set_permissions.assert_not_awaited()
        self.assertIsNone(reopened.active(100, 4))

    async def test_release_stops_before_roles_when_bot_loses_admin_midflight(self):
        self.service.update(100, antinuke="quarantine")
        channel = self.guild.channel("changes-permissions")
        self.allow(channel)
        await self.service.quarantine.apply(self.guild, 4, "test")
        original = channel.set_permissions.side_effect

        async def mutate(*args, **kwargs):
            await original(*args, **kwargs)
            self.guild.botrole.permissions.administrator = False

        channel.set_permissions.side_effect = mutate
        target = self.guild.members[4]
        target.edit.reset_mock()
        with self.assertRaisesRegex(commands.CheckFailure, "Permissions changed"):
            await self.service.quarantine.release(self.ctx, 4)
        target.edit.assert_not_awaited()
        self.guild.botrole.permissions.administrator = True
        await self.service.quarantine.release(self.ctx, 4)
        self.assertIn(self.guild.mod, target.roles)

    async def test_synced_category_benchmark_and_release(self):
        import time

        self.service.update(100, antinuke="quarantine")
        member = self.guild.members[4]
        category = self.guild.channel("Category", category=True)
        children = [self.guild.channel(parent=category) for _ in range(40)]
        for child in children:
            child.permissions_synced = True
        loose = self.guild.channel("Independent")
        loose.overwrites[member] = discord.PermissionOverwrite(view_channel=True)
        channels = [category, *children, loose]
        baseline_start = time.perf_counter()
        for channel in channels:
            await asyncio.sleep(0.003)
        baseline = time.perf_counter() - baseline_start
        original = category.set_permissions.side_effect

        async def propagate(*args, **kwargs):
            await asyncio.sleep(0.003)
            await original(*args, **kwargs)
            for child in children:
                child.overwrites = dict(category.overwrites)

        category.set_permissions.side_effect = propagate
        self.guild.fetch_channels = AsyncMock(
            side_effect=lambda: list(self.guild.channels)
        )
        start = time.perf_counter()
        await self.service.quarantine.apply(self.guild, member.id, "test")
        elapsed = time.perf_counter() - start
        calls = sum(channel.set_permissions.await_count for channel in channels)
        self.assertEqual(calls, 3)
        marker = self.guild.get_role(self.service.quarantine.active(100, member.id)["role_id"])
        self.assertTrue(all(channel.overwrites_for(marker).view_channel is False for channel in channels))
        self.assertIs(loose.overwrites_for(member).view_channel, False)
        await self.service.quarantine.release(self.ctx, member.id)
        self.assertTrue(loose.overwrites_for(member).view_channel)
        self.assertTrue(
            all(child.overwrites_for(member).view_channel is None for child in children)
        )
        print(
            f"Quarantine benchmark fixture: {len(channels)} -> {calls} writes, mock timing {baseline:.3f}s / {elapsed:.3f}s."
        )


class ReleaseViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_quarantine_view_refreshes_after_failed_confirmation(self):
        guild = NS(id=8, get_member=lambda _: None, get_channel=lambda _: None)
        manager = NS(
            releasing=set(),
            records=lambda _: {"7": {"status": "release_partial", "room_id": 91}},
            release=AsyncMock(side_effect=UsageError("Release is incomplete.")),
        )
        ctx = NS(guild=guild, author=NS(id=3))
        view = QuarantineRecords(ctx, manager)
        view.message = NS(edit=AsyncMock())
        view.selection = ("7", 91)
        interaction = NS(response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()))
        await view.release_selected.callback(interaction)
        manager.release.assert_awaited_once_with(
            ctx, 7, expected_room=91, reviewed=True
        )
        self.assertIn(
            "Release incomplete",
            view.message.edit.await_args.kwargs["embed"].description,
        )
        self.assertIn("incomplete", interaction.followup.send.await_args.args[0])
        self.assertTrue(view.release_selected.disabled)
        view.stop()
