import asyncio
import copy
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
import discord
from discord.ext import commands
from moderation.archive_features import ArchiveManager, ArchiveView
from security.security_features import Protection, EnableQuarantineView
from security.protection_common import compatible_private_overwrites, private_overwrites
import bot as botmod


class Role:
    def __init__(self, id, position=0, *, admin=False, managed=False, name=None):
        self.id, self.position, self.managed = id, position, managed
        self.name = name or f"Role {id}"
        self.permissions = discord.Permissions(administrator=admin)
        self.mention = f"<@&{id}>"

    def __lt__(self, other):
        return self.position < other.position

    def __ge__(self, other):
        return self.position >= other.position


class Member:
    def __init__(self, guild, id, roles):
        self.guild, self.id, self.roles = guild, id, roles
        self.name = self.display_name = f"Member {id}"
        self.mention = f"<@{id}>"
        self.bot = id == 3
        self.avatar = self.default_avatar = None
        self.send = AsyncMock()
        self.edit = AsyncMock(side_effect=self.change)

    @property
    def top_role(self):
        return max(self.roles, key=lambda r: r.position)

    @property
    def guild_permissions(self):
        value = 0
        for role in self.roles:
            value |= role.permissions.value
        return (
            discord.Permissions.all()
            if discord.Permissions(value).administrator
            else discord.Permissions(value)
        )

    async def change(self, *, roles, reason):
        self.roles = [self.guild.default_role] + list(roles)
        return self


class Guild:
    def __init__(self):
        self.id = 100
        self.owner_id = 99
        self.name = "Fixture"
        self.default_role = Role(100)
        self.mod = Role(10, 10)
        self.mod.permissions.manage_channels = True
        self.admin = Role(80, 80, admin=True)
        self.botrole = Role(90, 90, admin=True)
        self.roles = [self.default_role, self.mod, self.admin, self.botrole]
        self.members = {}
        for uid, role in [
            (1, self.admin),
            (3, self.botrole),
            (4, self.mod),
            (5, self.mod),
            (99, self.admin),
        ]:
            self.members[uid] = Member(self, uid, [self.default_role, role])
        self.me = self.members[3]
        self.channels = []
        self.categories = []
        self.nextid = 200
        self.fetch_member = AsyncMock(side_effect=lambda uid: self.members[uid])
        self.fetch_channel = AsyncMock(side_effect=lambda uid: self.get_channel(uid))
        self.create_category = AsyncMock(side_effect=self.category)
        self.create_text_channel = AsyncMock(side_effect=self.text)
        self.create_role = AsyncMock(side_effect=self.role)

    def get_member(self, uid):
        return self.members.get(uid)

    def get_role(self, rid):
        return next((r for r in self.roles if r.id == rid), None)

    def get_channel(self, cid):
        return next((c for c in self.channels if c.id == cid), None)

    async def category(self, name, *, overwrites, reason):
        return self.channel(name, overwrites=overwrites, category=True)

    async def text(self, name, *, category, overwrites, reason):
        return self.channel(name, parent=category, overwrites=overwrites)

    async def role(self, *, name, permissions, reason):
        role = Role(300 + len(self.roles), 1, name=name)
        role.permissions = permissions
        self.roles.append(role)
        return role

    def channel(self, name="general", *, parent=None, overwrites=None, category=False):
        c = Mock(spec=discord.CategoryChannel if category else discord.TextChannel)
        c.id = self.nextid
        self.nextid += 1
        c.guild = self
        c.name = name
        c.mention = f"<#{c.id}>"
        c.category = parent
        c.category_id = parent.id if parent else None
        c.position = len(self.channels)
        c.type = discord.ChannelType.category if category else discord.ChannelType.text
        c.overwrites = dict(overwrites or {})
        c.channels = []
        c.overwrites_for = lambda member: discord.PermissionOverwrite.from_pair(
            *c.overwrites.get(member, discord.PermissionOverwrite()).pair()
        )
        c.permissions_for = lambda member: (
            discord.Permissions.all()
            if member is not self.default_role
            and member.guild_permissions.administrator
            else discord.Permissions(
                view_channel=member is not self.default_role
                or c.overwrites_for(member).view_channel is True,
                send_messages=True,
                embed_links=True,
            )
        )

        async def permissions(member, *, overwrite, reason):
            if overwrite is None:
                c.overwrites.pop(member, None)
            else:
                c.overwrites[member] = copy.copy(overwrite)

        async def edit(**kwargs):
            if "category" in kwargs:
                if c.category and c in c.category.channels:
                    c.category.channels.remove(c)
                c.category = kwargs["category"]
                c.category_id = c.category.id if c.category else None
                if c.category:
                    c.category.channels.append(c)
            if "overwrites" in kwargs:
                c.overwrites = dict(kwargs["overwrites"])
            if "position" in kwargs:
                c.position = kwargs["position"]
            return c

        async def clone(**kwargs):
            return self.channel(
                kwargs.get("name", c.name),
                parent=kwargs.get("category", c.category),
                overwrites=c.overwrites,
            )

        c.set_permissions = AsyncMock(side_effect=permissions)
        c.edit = AsyncMock(side_effect=edit)
        c.clone = AsyncMock(side_effect=clone)
        c.delete = AsyncMock()
        c.send = AsyncMock()
        self.channels.append(c)
        if category:
            self.categories.append(c)
        if parent:
            parent.channels.append(c)
        return c


class ProtectionTests(unittest.IsolatedAsyncioTestCase):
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

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.root = Path(self.temp.name)
        self.guild = Guild()
        self.channel = self.guild.channel(
            overwrites={
                self.guild.default_role: discord.PermissionOverwrite(view_channel=False)
            }
        )
        self.bot = NS(user=self.guild.me)
        self.service = Protection(self.bot, self.root, lambda: {})
        self.ctx = NS(
            guild=self.guild,
            author=self.guild.members[1],
            channel=self.channel,
            send=AsyncMock(),
            bot=self.bot,
        )
        self.service.update(self.guild.id, alert_channel=self.channel.id)
        self.service.started = discord.utils.utcnow() - timedelta(seconds=60)

    def tearDown(self):
        self.temp.cleanup()

    def entry(
        self, id, *, actor=4, age=0, action=discord.AuditLogAction.channel_delete
    ):
        return NS(
            id=id,
            guild=self.guild,
            user_id=actor,
            target=NS(id=500 + id),
            action=action,
            created_at=discord.utils.utcnow() - timedelta(seconds=age),
        )

    def message(self, id, *, actor=4, text="spam", mentions=0):
        return NS(
            id=id,
            guild=self.guild,
            author=self.guild.members[actor],
            webhook_id=None,
            channel=self.channel,
            content=text,
            mentions=[NS(id=1000 + i) for i in range(mentions)],
            role_mentions=[],
            mention_everyone=False,
            delete=AsyncMock(),
        )

    async def test_modes_default_off_even_with_legacy_enabled(self):
        service = Protection(
            self.bot, self.root / "absent", lambda: {"100": {"enabled": True}}
        )
        self.assertEqual(service.config(100)["antinuke"], "off")
        await service.audit(self.entry(1))
        self.channel.send.assert_not_awaited()
        self.assertFalse(await service.moderate(self.message(2, mentions=8)))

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

    def added_bot(self, *, admin=True, position=50):
        managed = Role(70, position, admin=admin, managed=True)

        async def edit(*, permissions, reason):
            managed.permissions = permissions

        managed.edit = AsyncMock(side_effect=edit)
        self.guild.roles.append(managed)
        bot = Member(self.guild, 7, [self.guild.default_role, managed])
        bot.bot = True
        self.guild.members[7] = bot
        return bot, managed

    def bot_entry(self, id, actor=4):
        return NS(id=id, guild=self.guild, user_id=actor, target=NS(id=7),
                  action=discord.AuditLogAction.bot_add, created_at=discord.utils.utcnow())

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

    async def test_raid_signal_and_alert_budget(self):
        self.service.update(100, automod="alerts")
        for uid in range(10, 20):
            self.guild.members[uid] = Member(self.guild, uid, [self.guild.default_role])
            await self.service.moderate(self.message(uid, actor=uid, mentions=8))
        embeds = [call.kwargs["embed"] for call in self.channel.send.call_args_list]
        self.assertEqual(sum(e.title == "Automoderation" for e in embeds), 5)
        self.assertEqual(sum(e.title == "Possible coordinated spam" for e in embeds), 1)

    async def test_archive_preserves_history_privacy_and_original_access_on_copy(self):
        self.channel.overwrites[self.guild.mod] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True
        )
        original = dict(self.channel.overwrites)
        manager = ArchiveManager(self.root)
        replacement, old_id = await manager.run(self.ctx)
        self.assertEqual(old_id, self.channel.id)
        self.assertEqual(replacement.name, self.channel.name)
        self.assertEqual(replacement.overwrites, original)
        self.assertTrue(
            compatible_private_overwrites(self.channel, private_overwrites(self.guild))
        )
        self.channel.delete.assert_not_awaited()
        self.assertEqual(
            manager.state.data["100"]["channels"][str(old_id)]["status"], "complete"
        )
        with self.assertRaises(commands.BadArgument):
            await manager.run(self.ctx)
        self.channel.clone.assert_awaited_once()

    async def test_archive_does_not_repurpose_public_category(self):
        public = self.guild.channel(
            "Archives",
            category=True,
            overwrites={
                self.guild.default_role: discord.PermissionOverwrite(view_channel=True)
            },
        )
        await ArchiveManager(self.root).run(self.ctx)
        public.edit.assert_not_awaited()
        self.assertTrue(public.overwrites_for(self.guild.default_role).view_channel)
        self.assertNotEqual(self.channel.category_id, public.id)

    async def test_archive_failure_keeps_both_channels_and_snapshot(self):
        manager = ArchiveManager(self.root)
        self.channel.edit.side_effect = discord.Forbidden(
            NS(status=403, reason="denied"), "denied"
        )
        with self.assertRaises(discord.Forbidden):
            await manager.run(self.ctx)
        record = manager.state.data["100"]["channels"][str(self.channel.id)]
        self.assertIsNotNone(record["new_id"])
        self.channel.delete.assert_not_awaited()
        self.assertEqual(record["status"], "replacement_created")

    async def test_archive_confirmation_cannot_be_replayed_or_used_by_someone_else(
        self,
    ):
        manager = NS(run=AsyncMock(return_value=(self.channel, 200)))
        view = ArchiveView(self.ctx, manager)
        i = NS(
            user=self.guild.members[5],
            response=NS(send_message=AsyncMock(), edit_message=AsyncMock()),
            followup=NS(send=AsyncMock()),
        )
        await view.confirm.callback(i)
        manager.run.assert_not_awaited()
        i.user = self.ctx.author
        await view.confirm.callback(i)
        await view.confirm.callback(i)
        manager.run.assert_awaited_once()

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

    async def test_release_http_failure_is_persisted_and_retried_after_restart(self):
        from core.command_ui import UsageError
        from security.quarantine_features import QuarantineManager

        self.service.update(100, antinuke="quarantine")
        second = self.guild.channel("second")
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
        with patch.object(self.service.quarantine.state, "put", side_effect=OSError()):
            with self.assertRaises(OSError):
                await self.service.quarantine.apply(self.guild, 4, "test")
        self.guild.members[4].edit.assert_not_awaited()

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

    async def test_new_commands_are_registered_with_admin_checks(self):
        for name in ("archivenuke", "protection", "automod", "antinuke", "quarantine"):
            command = botmod.bot.get_command(name)
            self.assertIsNotNone(command)
            self.assertGreaterEqual(len(command.checks), 2)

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

    async def test_role_cache_must_include_all_fetched_member_role_ids(self):
        self.service.update(100, antinuke="quarantine")
        self.guild.members[4]._roles = {10, 123456789}
        with self.assertRaises(commands.CheckFailure):
            await self.service.quarantine.apply(self.guild, 4, "test")
        self.guild.members[4].edit.assert_not_awaited()

    async def test_configuration_change_clears_old_burst_evidence(self):
        self.service.update(100, antinuke="alerts", threshold=3)
        await self.service.audit(self.entry(1))
        await self.service.audit(self.entry(2))
        self.service.update(100, threshold=2)
        await self.service.audit(self.entry(3))
        self.channel.send.assert_not_awaited()

    async def test_disabled_quarantine_does_not_mutate_members(self):
        result = await self.service.quarantine.apply(self.guild, 4, "stale request")
        self.assertIn("disabled", result)
        self.guild.members[4].edit.assert_not_awaited()

    async def test_cancelling_consumed_archive_does_not_report_false_cancellation(self):
        view = ArchiveView(
            self.ctx, NS(run=AsyncMock(return_value=(self.channel, 200)))
        )
        interaction = NS(
            user=self.ctx.author,
            response=NS(edit_message=AsyncMock(), send_message=AsyncMock()),
            followup=NS(send=AsyncMock()),
        )
        await view.confirm.callback(interaction)
        interaction.response.edit_message.reset_mock()
        await view.cancel.callback(interaction)
        interaction.response.edit_message.assert_not_awaited()
        self.assertIn(
            "already used", interaction.response.send_message.call_args.args[0]
        )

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
        self.assertEqual(calls, 2)
        self.assertTrue(
            all(
                channel.overwrites_for(member).view_channel is False
                for channel in channels
            )
        )
        await self.service.quarantine.release(self.ctx, member.id)
        self.assertTrue(loose.overwrites_for(member).view_channel)
        self.assertTrue(
            all(child.overwrites_for(member).view_channel is None for child in children)
        )
        print(
            f"Quarantine benchmark fixture: {len(channels)} -> {calls} writes, mock timing {baseline:.3f}s / {elapsed:.3f}s."
        )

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
