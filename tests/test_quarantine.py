"""Quarantining members: what is saved, limited and shown."""
import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from core.command_ui import UsageError
from database.storage import load_json
from security.quarantine_features import QuarantineManager
from security.quarantine_records import EnableQuarantineView, QuarantineCleanup
from tests.fixtures import ProtectionCase
from tests.support import Role, off_loop_database


class QuarantineTests(ProtectionCase):
    async def test_quarantine_requires_threshold_and_uses_verified_actor(self):
        self.service.update(100, antinuke="quarantine", threshold=2)
        with patch.object(
            self.service.quarantine, "apply", AsyncMock(return_value="contained")
        ) as apply:
            await self.service.audit(self.entry(1))
            apply.assert_not_awaited()
            await self.service.audit(self.entry(2, action=discord.AuditLogAction.ban))
            self.assertEqual(apply.call_args.args[1], 4)
            self.assertIn("audit entry 2", apply.call_args.args[2])

    async def test_owner_limits_reach_exempt_members_and_other_rules_do_not(self):
        self.service.update(100, antinuke="quarantine", protected_members=[4])
        apply = self.service.quarantine.apply
        with patch.object(self.service, "exempt", return_value=True):
            with self.assertRaises(commands.CheckFailure):
                await apply(self.guild, 4, "Scam link", automatic="scam links")
            self.service.update(100, protected_members=[])
            self.assertIn("exempt", await apply(self.guild, 4, "Scam link", automatic="scam links"))
            self.assertIsNone(self.service.quarantine.active(100, 4))
            self.service.update(100, protected_members=[4])
            await apply(self.guild, 4, "Reached the limit", automatic="fake permissions", owner_rule=True)
        self.assertEqual(self.service.quarantine.active(100, 4)["status"], "active")

    async def test_member_saved_during_a_new_quarantine_is_kept(self):
        from database import configuration

        self.service.update(100, antinuke="quarantine")
        manager, real, waiting = self.service.quarantine, configuration.update_record, [True]

        def save_with_a_release_first(path, key, transform):
            if waiting and Path(path).name == "quarantine_state.json":
                waiting.clear()
                real(path, key, lambda saved: dict(saved or {}, members={"77": {"status": "releasing"}}))
            return real(path, key, transform)

        with patch.object(configuration, "update_record", save_with_a_release_first):
            await manager.apply(self.guild, 4, "Verified audit burst")
        self.assertEqual(manager.active(100, 77), {"status": "releasing"})
        self.assertEqual(manager.active(100, 4)["status"], "active")

    async def test_quarantine_never_uses_the_database_on_the_event_loop(self):
        self.service.update(100, antinuke="quarantine")
        with off_loop_database():
            await self.service.quarantine.apply(self.guild, 4, "Verified audit burst")
            await self.service.quarantine.configure_staff(self.guild, [self.guild.mod.id])
            await self.service.quarantine.release(self.ctx, 4)
            await self.service.set_threshold(100, 5, 15)
        self.assertEqual(self.service.config(100)["staff_roles"], [self.guild.mod.id])

    async def test_threshold_form_cannot_overwrite_a_newer_setting(self):
        self.service.update(100, threshold=7)
        with self.assertRaisesRegex(UsageError, "changed while the form was open"):
            await self.service.set_threshold(100, 5, 15, reviewed=(3, 10, "off"))
        self.assertEqual(self.service.config(100)["threshold"], 7)

    async def test_quarantine_preserves_roles_and_overwrites_then_releases(self):
        member = self.guild.members[4]
        self.channel.overwrites[member] = discord.PermissionOverwrite(
            send_messages=True, attach_files=False
        )
        self.service.update(100, antinuke="quarantine", staff_roles=[self.guild.mod.id])
        result = await self.service.quarantine.apply(
            self.guild, 4, "Verified audit burst"
        )
        self.assertIn("Quarantined", result)
        record = self.service.quarantine.active(100, 4)
        self.assertEqual(record["roles"], [self.guild.mod.id])
        self.assertEqual(record["status"], "active")
        self.assertFalse(self.channel.overwrites_for(member).view_channel)
        self.assertFalse(self.channel.overwrites_for(member).send_messages)
        room = self.guild.get_channel(record["room_id"])
        self.assertTrue(room.overwrites_for(member).view_channel)
        self.assertFalse(room.overwrites_for(self.guild.default_role).view_channel)
        self.assertTrue(room.overwrites_for(self.guild.mod).view_channel)
        self.assertNotIn(self.guild.mod, member.roles)
        # Reload saved state to exercise recovery across process restarts.
        from security.quarantine_features import QuarantineManager

        manager = QuarantineManager(self.bot, self.root, self.service)
        result = await manager.release(self.ctx, 4)
        self.assertIn("released", result)
        self.assertIn(self.guild.mod, member.roles)
        restored = self.channel.overwrites_for(member)
        self.assertIsNone(restored.view_channel)
        self.assertTrue(restored.send_messages)
        self.assertFalse(restored.attach_files)
        self.assertFalse(room.overwrites_for(member).view_channel)
        self.assertIsNone(manager.active(100, 4))

    async def test_quarantine_notice_is_short_and_hides_audit_ids(self):
        member = self.guild.members[4]
        self.service.update(100, antinuke="quarantine")
        await self.service.quarantine.apply(
            self.guild, 4, "1 qualifying audit actions in 30 seconds; latest: channel/category deletion, "
            "target 1581089988202733718, audit entry 1581091937765564566."
        )
        embed = member.send.await_args.kwargs["embed"]
        room = self.guild.get_channel(self.service.quarantine.active(100, 4)["room_id"])
        self.assertIn("Anti-nuke stopped a channel/category deletion.", embed.description)
        self.assertIn(room.mention, embed.description)
        self.assertNotIn("1581089988202733718", embed.description)
        self.assertEqual(embed.fields, [])
        # Staff keep the full reason in the record.
        self.assertIn("audit entry", self.service.quarantine.active(100, 4)["reason"])

    async def test_quarantine_refuses_unmanageable_or_uncontainable_members(self):
        self.service.update(100, antinuke="quarantine")
        member = self.guild.members[4]
        for roles in (
            [self.guild.default_role, self.guild.botrole],
            [self.guild.default_role, Role(44, 2, admin=True, managed=True)],
        ):
            member.roles = roles
            with self.assertRaises(commands.CheckFailure):
                await self.service.quarantine.apply(self.guild, 4, "test")
        member.roles = [self.guild.default_role, self.guild.mod]
        self.guild.default_role.permissions.manage_roles = True
        with self.assertRaises(commands.CheckFailure):
            await self.service.quarantine.apply(self.guild, 4, "test")
        member.edit.assert_not_awaited()
        self.guild.create_category.assert_not_awaited()

    async def test_quarantine_disk_failure_prevents_role_removal(self):
        self.service.update(100, antinuke="quarantine")
        with patch.object(self.service.quarantine.state, "mutate", side_effect=OSError()):
            with self.assertRaises(OSError):
                await self.service.quarantine.apply(self.guild, 4, "test")
        self.guild.members[4].edit.assert_not_awaited()

    async def test_quarantine_refuses_success_when_repair_is_unconfirmed(self):
        self.service.update(100, antinuke="quarantine")
        self.channel.set_permissions = AsyncMock()
        self.guild.fetch_channels = AsyncMock(
            side_effect=lambda: list(self.guild.channels)
        )
        with self.assertRaisesRegex(RuntimeError, "did not confirm"):
            await self.service.quarantine.apply(self.guild, 4, "test")
        self.assertEqual(self.guild.fetch_channels.await_count, 2)
        self.guild.create_text_channel.assert_not_awaited()
        self.assertEqual(self.service.quarantine.active(100, 4)["status"], "partial")

    def test_member_reasons_read_plainly(self):
        from security.quarantine_features import member_reason

        self.assertEqual(member_reason("Administrator 1204: spamming invites"), "spamming invites")
        self.assertEqual(member_reason("Administrator 1204: "), "A staff member placed you here.")
        self.assertEqual(member_reason("Added a bot (ID 7) while the integration guard is on."),
                         "You added a bot without approval.")
        self.assertEqual(member_reason("Actualic honeypot message 55 [Actualic:honeypot]"),
                         "You posted in a channel that catches spam accounts.")
        self.assertEqual(member_reason("Image scan: nsfw (92%) in channel 4"),
                         "An image you posted was flagged by image scanning.")

    async def test_partial_quarantine_is_saved_and_releasable(self):
        self.service.update(100, antinuke="quarantine")
        original = self.channel.set_permissions.side_effect
        self.channel.set_permissions.side_effect = discord.Forbidden(
            NS(status=403, reason="denied"), "denied"
        )
        with self.assertRaises(discord.Forbidden):
            await self.service.quarantine.apply(self.guild, 4, "test")
        self.assertEqual(self.service.quarantine.active(100, 4)["status"], "partial")
        self.channel.set_permissions.side_effect = original
        await self.service.quarantine.release(self.ctx, 4)
        self.assertIn(self.guild.mod, self.guild.members[4].roles)

    async def test_new_channel_is_restricted_and_restored(self):
        self.service.update(100, antinuke="quarantine")
        await self.service.quarantine.apply(self.guild, 4, "test")
        channel = self.guild.channel("new-channel")
        await self.service.quarantine.restrict_channel(channel)
        self.assertFalse(channel.overwrites_for(self.guild.members[4]).view_channel)
        await self.service.quarantine.release(self.ctx, 4)
        self.assertIsNone(channel.overwrites_for(self.guild.members[4]).view_channel)

    async def test_two_quarantines_keep_both_snapshots_and_remove_roles_promptly(self):
        self.service.update(100, antinuke="quarantine")
        original = self.channel.set_permissions.side_effect
        barrier = asyncio.Event()

        async def delayed(*args, **kwargs):
            await barrier.wait()
            await original(*args, **kwargs)

        self.channel.set_permissions.side_effect = delayed
        first = asyncio.create_task(
            self.service.quarantine.apply(self.guild, 4, "burst one")
        )
        second = asyncio.create_task(
            self.service.quarantine.apply(self.guild, 5, "burst two")
        )
        try:
            async with asyncio.timeout(3):
                while not all(
                    self.guild.members[uid].edit.await_count for uid in (4, 5)
                ):
                    await asyncio.sleep(0.005)
            self.assertEqual(self.guild.members[4].edit.await_count, 1)
            self.assertEqual(self.guild.members[5].edit.await_count, 1)
        finally:
            barrier.set()
            await asyncio.gather(first, second)
        self.assertEqual(set(self.service.quarantine.records(100)), {"4", "5"})
        self.assertTrue(
            all(
                r["status"] == "active"
                for r in self.service.quarantine.records(100).values()
            )
        )

    async def test_enable_quarantine_requires_confirmation_and_fresh_settings(self):
        self.ctx.author = self.guild.members[self.guild.owner_id]
        view = EnableQuarantineView(self.ctx, self.service)
        interaction = NS(
            user=self.ctx.author,
            response=NS(edit_message=AsyncMock(), send_message=AsyncMock()),
            followup=NS(send=AsyncMock()),
        )
        self.service.update(100, threshold=1)
        await view.confirm.callback(interaction)
        self.assertEqual(self.service.config(100)["antinuke"], "off")
        view = EnableQuarantineView(self.ctx, self.service)
        await view.confirm.callback(interaction)
        self.assertEqual(self.service.config(100)["antinuke"], "quarantine")

    async def test_role_cache_must_include_all_fetched_member_role_ids(self):
        self.service.update(100, antinuke="quarantine")
        self.guild.members[4]._roles = {10, 123456789}
        with self.assertRaises(commands.CheckFailure):
            await self.service.quarantine.apply(self.guild, 4, "test")
        self.guild.members[4].edit.assert_not_awaited()

    async def test_disabled_quarantine_does_not_mutate_members(self):
        result = await self.service.quarantine.apply(self.guild, 4, "stale request")
        self.assertIn("disabled", result)
        self.guild.members[4].edit.assert_not_awaited()


class ReviewRoomTests(ProtectionCase):
    async def test_staff_access_updates_existing_and_released_review_rooms(self):
        self.service.update(100, antinuke="quarantine", staff_roles=[self.guild.mod.id])
        await self.service.quarantine.apply(self.guild, 4, "test")
        room_id = self.service.quarantine.active(100, 4)["room_id"]
        await self.service.quarantine.release(self.ctx, 4)
        await self.service.quarantine.configure_staff(self.guild, [])
        room = self.guild.get_channel(room_id)
        self.assertIsNone(room.overwrites_for(self.guild.mod).view_channel)
        self.assertFalse(room.overwrites_for(self.guild.members[4]).view_channel)
        self.assertEqual(self.service.config(100)["staff_roles"], [])
        await self.service.quarantine.apply(self.guild, 5, "test again")
        self.assertEqual(self.service.quarantine.active(100, 5)["status"], "active")

    async def test_failed_staff_change_is_retryable_and_blocks_new_containment(self):
        self.service.update(100, antinuke="quarantine", staff_roles=[self.guild.mod.id])
        await self.service.quarantine.apply(self.guild, 4, "test")
        room = self.guild.get_channel(self.service.quarantine.active(100, 4)["room_id"])
        original = room.edit.side_effect
        room.edit.side_effect = discord.Forbidden(
            NS(status=403, reason="denied"), "denied"
        )
        with self.assertRaises(discord.Forbidden):
            await self.service.quarantine.configure_staff(self.guild, [])
        with self.assertRaises(commands.CheckFailure):
            await self.service.quarantine.apply(self.guild, 5, "test")
        room.edit.side_effect = original
        await self.service.quarantine.configure_staff(self.guild, [])
        self.assertNotIn("staff_pending", self.service.quarantine.state.data["100"])


class QuarantineRecordTests(unittest.IsolatedAsyncioTestCase):
    async def test_quarantine_retention_preserves_all_unfinished_and_legacy_records(
        self,
    ):
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            root = Path(tmp)
            manager = QuarantineManager(None, root, None)
            now = datetime.now(timezone.utc)
            old = (now - timedelta(days=100)).isoformat()
            manager.state.put(
                1,
                {
                    "members": {"7": {"status": "release_partial", "released_at": old}},
                    "released": {
                        "old": {"status": "released", "released_at": old},
                        "new": {"status": "released", "released_at": now.isoformat()},
                        "legacy": {"reason": "old format"},
                        "bad": {"status": "released", "released_at": None},
                    },
                },
            )
            await manager.prune_releases(1, days=90)
            data = load_json(root / "quarantine_state.json")["1"]
            self.assertEqual(set(data["released"]), {"new", "legacy", "bad"})
            self.assertIn("7", data["members"])
            await manager.prune_releases(2, days=0)
            self.assertEqual(manager.retention_days(2), 0)


class OldRoomTests(ProtectionCase):
    def interaction(self):
        return NS(user=self.guild.members[1], guild=self.guild, response=AsyncMock(),
                  edit_original_response=AsyncMock(), followup=AsyncMock())

    def rooms(self, count=3):
        rooms = [self.guild.channel(f"q-{n}") for n in range(count)]
        for room in rooms:
            room.created_at = discord.utils.utcnow()
        manager = self.service.quarantine
        manager.state.mutate(100, lambda _: {
            "room_ids": [room.id for room in rooms], "category_ids": [],
            "members": {"4": {"room_id": rooms[0].id, "status": "active"}}})
        return manager, rooms

    async def test_rooms_in_use_are_never_listed_or_deleted(self):
        manager, rooms = self.rooms()
        self.assertEqual(manager.old_rooms(self.guild), rooms[1:])
        self.assertFalse(await manager.delete_room(self.guild, rooms[0], self.ctx.author))
        rooms[0].delete.assert_not_awaited()

    async def test_deleting_needs_a_second_press_and_forgets_the_room(self):
        manager, rooms = self.rooms()
        self.service.recovery = NS(own_deletion=AsyncMock())
        view = QuarantineCleanup(self.ctx, manager)
        click = self.interaction()
        await view.everything.callback(click)
        await view.delete.callback(click)
        rooms[1].delete.assert_not_awaited()
        self.assertIn("can't be undone", view.embed().description)
        original = manager.delete_room

        async def back_in_use(guild, room, actor):
            manager.state.mutate(100, lambda data: dict(data, members={"5": {"room_id": rooms[2].id}}))
            return await original(guild, room, actor)

        with patch.object(manager, "delete_room", back_in_use):
            await view.delete.callback(click)
        rooms[1].delete.assert_awaited_once()
        rooms[2].delete.assert_not_awaited()
        self.assertIn("1 skipped", view.note)
        self.service.recovery.own_deletion.assert_awaited_once_with(self.guild, rooms[1].id)
        self.assertNotIn(rooms[1].id, manager.state.data["100"]["room_ids"])

    async def test_archiving_keeps_the_channel_staff_only_in_one_category(self):
        manager, rooms = self.rooms()
        for room in rooms[1:]:
            self.assertTrue(await manager.archive_room(self.guild, room, self.ctx.author))
            self.assertIs(room.overwrites[self.guild.default_role].view_channel, False)
        self.guild.create_category.assert_awaited_once()
        self.assertEqual(rooms[1].category_id, rooms[2].category_id)
        self.assertTrue(manager.is_archived(rooms[1]))
        self.assertIn(rooms[1].category_id, manager.state.data["100"]["category_ids"])
