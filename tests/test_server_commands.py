from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from core.command_ui import BriefUsageError, UsageError
from moderation import member_roles, server_commands as sc
from security.protection_rules import preset_changes
from tests.fixtures import ProtectionCase
from tests.support import Member, Role

STAFF = 1


class ServerCommandCase(ProtectionCase):
    def setUp(self):
        super().setUp()
        self.service.update(100, antinuke="quarantine", **preset_changes("medium"))
        self.robot = commands.Bot(command_prefix=".", intents=discord.Intents.none(), help_command=None)
        self.addAsyncCleanup(self.robot.close)
        member_roles.install(self.robot, self.root)
        sc.install(self.robot)
        self.bot.protection = self.service
        self.service.recovery = NS(always_restore=lambda *_: False)
        self.counted = []
        count = self.service.attribute

        async def attribute(guild, actor, label, target, name, reference, **more):
            self.counted.append((actor, label, name))
            return await count(guild, actor, label, target, name, reference, **more)

        self.service.attribute = attribute
        for role in self.guild.roles:
            self.can_edit(role)
        make = self.guild.channel

        def channel(*args, **kwargs):
            made = make(*args, **kwargs)
            edit = made.edit.side_effect

            async def renamed(*, name=None, **kwargs):
                await edit(**kwargs)
                made.name = name or made.name
                return made
            made.edit = AsyncMock(side_effect=renamed)
            return made
        self.guild.channel = channel

    def can_edit(self, role):
        async def edit(*, reason, **values):
            vars(role).update(values)
            return role
        role.edit = AsyncMock(side_effect=edit)
        role.delete = AsyncMock(side_effect=lambda **_: self.guild.roles.remove(role))

    def act_as(self, uid):
        self.ctx.author = self.guild.members[uid]

    async def run_command(self, called, *args, press=True, meanwhile=None, **kwargs):
        said = []

        async def send(embed=None, view=None, **_):
            said.append(f"{embed.title or ''} {embed.description}")
            if view is not None:
                if meanwhile:
                    meanwhile()
                await view.children[0 if press else 1].callback(NS(response=AsyncMock()))

            async def edit(embed=None, view=None):
                said.append(embed.description)
            return NS(edit=edit)

        command = self.robot.get_command(called)
        self.ctx.send, self.ctx.clean_prefix, self.ctx.command = send, ".", command
        self.ctx.message = NS(id=len(self.counted) + 7000)
        await command.callback(self.ctx, *args, **kwargs)
        return said


class DeletingTests(ServerCommandCase):
    async def test_every_deleted_channel_counts_until_anti_nuke_stops_it(self):
        channels = [self.guild.channel(f"room-{number}") for number in range(5)]
        said = await self.run_command("massdelete", *channels)
        self.assertIn("will quarantine you", said[0])
        self.assertEqual(self.counted, [(STAFF, sc.CHANNEL_GONE, f"room-{number}") for number in range(3)])
        self.assertEqual([channel.delete.await_count for channel in channels], [1, 1, 1, 0, 0])
        self.assertEqual(self.service.quarantine.active(100, STAFF)["status"], "active")
        self.assertIn("in quarantine", said[-1])

    async def test_the_owner_can_delete_them_all_without_being_counted(self):
        self.act_as(99)
        channels = [self.guild.channel(f"room-{number}") for number in range(5)]
        said = await self.run_command("massdelete", *channels)
        self.assertNotIn("nti-nuke", said[0])
        self.assertTrue(all(channel.delete.await_count == 1 for channel in channels))
        self.assertIsNone(self.service.quarantine.active(100, 99))

    async def test_pressing_cancel_changes_nothing_at_all(self):
        channel = self.guild.channel("keep")
        said = await self.run_command("massdelete", channel, press=False)
        channel.delete.assert_not_awaited()
        self.assertEqual((self.counted, said[-1]), ([], "Nothing was changed."))

    async def test_permission_is_checked_again_after_the_button(self):
        channel = self.guild.channel("keep")
        said = await self.run_command("massdelete", channel, meanwhile=lambda: setattr(
            self.guild.members[STAFF], "roles", [self.guild.default_role]))
        channel.delete.assert_not_awaited()
        self.assertIn("Nothing was changed", said[-1])

    async def test_a_category_goes_last_with_everything_in_it(self):
        self.act_as(99)
        category = self.guild.channel("Events", category=True)
        rooms = [self.guild.channel(name, parent=category) for name in ("one", "two")]
        category.channels = rooms
        order = []
        for place in (*rooms, category):
            place.delete = AsyncMock(side_effect=lambda place=place, **_: order.append(place.name))
        await self.run_command("category delete", category=category)
        self.assertEqual(order, ["one", "two", "Events"])
        with self.assertRaises(BriefUsageError):
            await self.run_command("massdelete", category)

    async def test_protected_and_quarantine_channels_are_refused(self):
        room, kept = self.guild.channel("quarantine-1"), self.guild.channel("kept")
        self.service.quarantine.state.mutate(100, lambda data: {**(data or {}), "room_ids": [room.id]})
        self.service.recovery.always_restore = lambda guild, channel: channel == kept.id
        for channel, words in ((room, "Quarantine uses"), (kept, "always come back")):
            with self.assertRaisesRegex(UsageError, words):
                await self.run_command("massdelete", channel)
            channel.delete.assert_not_awaited()


class RoleCommandTests(ServerCommandCase):
    def role(self, number, position, **rights):
        role = Role(number, position, name=f"Team {number}")
        role.permissions = discord.Permissions(**rights)
        self.can_edit(role)
        self.guild.roles.append(role)
        return role

    async def test_deleting_and_stripping_roles_count_one_each(self):
        gone, weak = self.role(41, 4, ban_members=True), self.role(42, 5, manage_channels=True)
        await self.run_command("role strip", weak)
        await self.run_command("role delete", gone)
        self.assertEqual(weak.permissions.value, 0)
        self.assertNotIn(gone, self.guild.roles)
        self.assertEqual([label for _, label, _ in self.counted], [sc.ROLE_CHANGED, sc.ROLE_GONE])

    async def test_roles_above_either_of_them_and_managed_ones_are_refused(self):
        helper = Role(60, 60, name="Helper")
        helper.permissions = discord.Permissions(manage_roles=True)
        self.guild.members[6] = Member(self.guild, 6, [self.guild.default_role, helper])
        self.act_as(6)
        above, managed = self.role(41, 70), self.role(42, 5)
        managed.managed = True
        for name, role, words in (("role delete", above, "below your highest"), ("role delete", managed, "manages"),
                                  ("role strip", self.guild.botrole, "below your highest")):
            with self.assertRaisesRegex(UsageError, words):
                await self.run_command(name, role)
        self.assertEqual(self.counted, [])

    async def test_nobody_hands_out_a_permission_they_do_not_have(self):
        helper = Role(60, 60, name="Helper")
        helper.permissions = discord.Permissions(manage_roles=True)
        self.guild.members[6] = Member(self.guild, 6, [self.guild.default_role, helper])
        self.act_as(6)
        low = self.role(41, 4)
        with self.assertRaisesRegex(UsageError, "You don't have ban members"):
            await self.run_command("role perms", low, "allow", rights="ban members")
        self.act_as(STAFF)
        with self.assertRaisesRegex(UsageError, "Only the server owner"):
            await self.run_command("role perms", low, "allow", rights="administrator")
        self.assertEqual(low.permissions.value, 0)

    async def test_powerful_permissions_ask_first_and_count_as_a_grant(self):
        low = self.role(41, 4, send_messages=True)
        said = await self.run_command("role perms", low, "allow", rights="manage channels and kick")
        self.assertIn("more power", said[0])
        self.assertTrue(low.permissions.kick_members and low.permissions.manage_channels and low.permissions.send_messages)
        await self.run_command("role perms", low, "remove", rights="kick members")
        self.assertFalse(low.permissions.kick_members)
        self.assertEqual([label for _, label, _ in self.counted], [sc.GRANTED, sc.ROLE_CHANGED])

    async def test_new_roles_have_a_colour_and_no_permissions(self):
        self.guild.create_role = AsyncMock(return_value=NS(name="Event team"))
        await self.run_command("role create", name="#9d3ffd Event team")
        made = self.guild.create_role.await_args.kwargs
        self.assertEqual((made["name"], made["colour"].value, made["permissions"].value), ("Event team", 0x9d3ffd, 0))
        self.assertEqual(self.counted, [(STAFF, sc.ROLE_MADE, "Event team")])


class ChangingTests(ServerCommandCase):
    async def test_renames_count_and_are_put_back_when_someone_is_quarantined(self):
        self.service.update(100, **preset_changes("harsh"))
        channel = self.guild.channel("general")
        said = await self.run_command("channel rename", channel, name="ruined")
        self.assertIn("will quarantine you", said[0])
        self.assertEqual(self.counted, [(STAFF, sc.RENAMED, "ruined")])
        self.assertEqual(self.service.quarantine.active(100, STAFF)["status"], "active")
        self.assertEqual(channel.name, "general")

    async def test_channel_permissions_change_only_what_was_named(self):
        channel = self.guild.channel("general", overwrites={
            self.guild.mod: discord.PermissionOverwrite(add_reactions=True, send_messages=True)})
        await self.run_command("channel perms", channel, self.guild.mod, "deny", rights="send messages, view channel")
        now = channel.overwrites_for(self.guild.mod)
        self.assertEqual((now.add_reactions, now.send_messages, now.view_channel), (True, False, False))
        await self.run_command("channel perms", channel, self.guild.mod, "reset", rights="send, view, react")
        self.assertTrue(channel.overwrites_for(self.guild.mod).is_empty())
        self.assertEqual([label for _, label, _ in self.counted], [sc.OVERWRITTEN] * 2)

    async def test_the_quarantine_role_and_people_in_it_cannot_be_let_out(self):
        channel = self.guild.channel("general")
        await self.service.quarantine.apply(self.guild, 4, "test")
        marker = self.guild.get_role(self.service.quarantine.state.data["100"]["role_id"])
        with self.assertRaisesRegex(UsageError, "Quarantine uses"):
            await self.run_command("channel perms", channel, marker, "allow", rights="view channel")
        with self.assertRaisesRegex(UsageError, "in quarantine"):
            await self.run_command("channel perms", channel, self.guild.members[4], "allow", rights="view channel")

    async def test_server_name_picture_and_new_categories_count(self):
        self.guild.edit = AsyncMock()
        self.guild.create_category = AsyncMock(side_effect=lambda name, *, overwrites=None, reason: self.guild.channel(
            name, overwrites=overwrites, category=True))
        await self.run_command("servername", name="Lantern   Bay")
        self.assertEqual(self.guild.edit.await_args.kwargs["name"], "Lantern Bay")
        with patch("utilities.linked_images.find", return_value=(object(), [])), \
                patch("utilities.linked_images.read", AsyncMock(return_value=b"raw")), \
                patch("community.persona_custom.fit", return_value=b"fitted"):
            await self.run_command("setservericon")
        self.assertEqual(self.guild.edit.await_args.kwargs["icon"], b"fitted")
        await self.run_command("category create", name="Events")
        self.assertEqual([label for _, label, _ in self.counted], [sc.IDENTITY, sc.IDENTITY, sc.CATEGORY_MADE])
        self.assertEqual(self.service.quarantine.active(100, STAFF)["status"], "active")

    async def test_a_change_discord_never_answers_still_counts(self):
        channel = self.guild.channel("slow")
        channel.delete = AsyncMock(side_effect=TimeoutError)
        said = await self.run_command("massdelete", channel)
        self.assertEqual(self.counted, [(STAFF, sc.CHANNEL_GONE, "slow")])
        self.assertIn("didn't answer", said[-1])

    async def test_a_refusal_from_discord_is_not_counted(self):
        channel = self.guild.channel("rules")
        channel.delete.side_effect = discord.HTTPException(NS(status=400, reason="no"), "Community channel")
        said = await self.run_command("massdelete", channel)
        self.assertEqual(self.counted, [])
        self.assertIn("Discord refused **rules**", said[-1])

    def test_permission_names_are_understood_the_way_people_write_them(self):
        value, names = sc.permission_names("Manage Messages, view & send_messages and timeout members")
        rights = discord.Permissions(value)
        self.assertTrue(rights.manage_messages and rights.view_channel and rights.send_messages and rights.moderate_members)
        self.assertEqual(len(names), 4)
        for text in ("fly", "", "and"):
            with self.assertRaises(BriefUsageError):
                sc.permission_names(text)
