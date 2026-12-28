import asyncio
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from community.auto_role import role_problem
from community.personas import Personas
from community.roles import restricted_roles
from core.command_input import OwnerSettingsRequired, owner_settings_only
from core.command_ui import BriefUsageError, UsageError
from database.storage import _connection
from moderation import fake_permissions as fp
from moderation.authorization import has_access, owner_or_shared, recheck_removal, require_moderation_scope, staff_permissions
from moderation.commands import ban, mw, purge, unban
from moderation.member_roles import check_roles, install as install_role
from tests.fixtures import CommunityCase
from tests.support import Role

LIMITS = [(name, action.limit) for name, action in fp.ACTIONS.items()]


class FakePermissionCase(CommunityCase):
    def setUp(self):
        super().setUp()
        self.owner, self.admin = self.guild.members[99], self.guild.members[1]
        self.staff, self.other = self.guild.members[4], self.guild.members[5]
        self.trainee = Role(20, 20)
        self.guild.roles.append(self.trainee)
        self.staff.roles.append(self.trainee)
        self.cog = fp.FakePermissions(self.bot, self.root)
        self.bot.fake_permissions = self.cog

    def give(self, target, *actions):
        asyncio.run(self.cog.set_grant(self.guild, target, frozenset(actions)))

    def ctx(self, command, *given, author=None, message=1):
        return NS(guild=self.guild, author=author or self.staff, bot=self.bot, command=command, clean_prefix="?",
                  args=[None, *given], kwargs={}, permissions=discord.Permissions.none(), message=NS(id=message), send=AsyncMock())


class AccessTests(FakePermissionCase):
    def test_access_is_only_for_the_chosen_action_and_people(self):
        self.give(self.trainee, "ban")
        self.assertTrue(has_access(self.bot, self.guild, self.staff, "ban_members", "ban"))
        self.assertFalse(has_access(self.bot, self.guild, self.staff, "kick_members", "kick"))
        self.assertFalse(has_access(self.bot, self.guild, self.other, "ban_members", "ban"))
        self.assertFalse(self.staff.guild_permissions.ban_members)
        self.assertFalse(has_access(NS(), self.guild, self.staff, "ban_members", "ban"))

    def test_command_check_accepts_real_or_given_access(self):
        check = staff_permissions("ban", ban_members=True).predicate
        real = self.ctx(ban, author=self.other)
        real.permissions = discord.Permissions(ban_members=True)
        self.assertTrue(asyncio.run(check(real)))
        real.permissions = discord.Permissions.none()
        with self.assertRaises(commands.MissingPermissions):
            asyncio.run(check(real))
        self.give(self.other, "ban")
        self.assertTrue(asyncio.run(check(real)))

    def test_access_survives_a_restart_and_can_be_erased(self):
        self.give(self.trainee, "ban", "kick")
        self.give(self.other, "warn")
        asyncio.run(self.cog.set_limit(self.guild.id, "ban", fp.Limit(3, 20, 9)))
        fp.save_stop(self.root, self.guild.id, 4, "ban")
        with _connection(self.root) as db:
            fp.forget_member(db, 4)
            fp.forget_member(db, 5)
        grants, limits, stops = fp.load(self.root)
        self.assertEqual(grants, {(100, "role", 20): {"ban", "kick"}})
        self.assertEqual(limits, {(100, "ban"): (3, 20, 9)})
        self.assertEqual(stops, {(100, 4)}, "Erasing a profile must not undo a stop.")
        fp.forget_guild(self.root, self.guild.id)
        self.assertEqual(fp.load(self.root), ({}, {}, set()))

    def test_restricted_staff_commands_accept_given_access(self):
        self.bot.staff_ops = NS(config=lambda guild: {"delegation": {"enabled": True, "restrict_moderation": True}})
        ctx = self.ctx(ban)
        with self.assertRaises(UsageError):
            require_moderation_scope(ctx, "ban", self.staff)
        self.give(self.trainee, "ban")
        require_moderation_scope(ctx, "ban", self.staff)
        with self.assertRaises(UsageError):
            require_moderation_scope(ctx, "kick", self.staff)

    def test_removal_is_rechecked_and_approving_needs_the_real_permission(self):
        self.give(self.staff, "ban")
        self.other.roles = [self.guild.default_role]
        asyncio.run(recheck_removal(self.ctx(ban), self.other, "ban"))
        with self.assertRaises(UsageError):
            asyncio.run(recheck_removal(self.ctx(ban), self.other, "ban", approving=True))
        self.cog.stops.add((self.guild.id, self.staff.id))
        with self.assertRaises(UsageError):
            asyncio.run(recheck_removal(self.ctx(ban), self.other, "ban"))

    def test_given_access_still_respects_role_order(self):
        self.give(self.staff, "ban")
        with self.assertRaises(UsageError):
            asyncio.run(recheck_removal(self.ctx(ban), self.admin, "ban"))


class SharedPersonaTests(FakePermissionCase):
    def setUp(self):
        super().setUp()
        self.personas = Personas(self.bot, self.root)

    def allowed(self, member):
        try:
            self.personas.require_access(self.guild, member.id)
        except OwnerSettingsRequired:
            return False
        return True

    def test_owner_can_share_the_persona_command_by_name(self):
        self.assertTrue(self.allowed(self.guild.members[self.guild.owner_id]))
        self.assertFalse(self.allowed(self.staff))
        self.assertFalse(self.allowed(self.admin), "Administrators need to be given it too.")
        self.give(self.staff, "persona")
        self.assertTrue(self.allowed(self.staff))
        self.assertFalse(self.allowed(self.other))
        self.assertFalse(has_access(self.bot, self.guild, self.staff, "ban_members", "ban"))
        self.assertEqual(fp.load(self.root)[0], {(100, "member", 4): {"persona"}})
        self.personas.recheck(self.guild, self.staff.id)
        self.give(self.staff)
        self.assertFalse(self.allowed(self.staff))
        with self.assertRaises(UsageError):
            self.personas.recheck(self.guild, self.staff.id)

    def test_sharing_persona_opens_no_other_owner_command(self):
        self.give(self.staff, "persona", "ban")
        personas = self.personas
        for command, expected in ((personas.persona, True), (personas.seasonal, True), (self.cog.fakepermissions, False), (self.cog.give, False)):
            self.assertEqual(owner_or_shared(self.bot, self.guild, self.staff, command), expected, command.name)
        self.assertFalse(owner_or_shared(self.bot, self.guild, self.other, personas.persona))
        self.assertFalse(owner_or_shared(self.bot, None, self.staff, personas.persona))
        self.cog.stops.add((self.guild.id, self.staff.id))
        self.assertFalse(owner_or_shared(self.bot, self.guild, self.staff, personas.persona), "A stop ends all access.")

    def test_all_means_moderation_only_but_removes_everything(self):
        self.assertNotIn("persona", fp.parse_actions(["all"]))
        self.assertEqual(fp.parse_actions(["persona"]), {"persona"})
        ctx = self.ctx(self.cog.remove, author=self.guild.members[self.guild.owner_id])
        for words in ((), ("all",)):
            self.give(self.staff, "persona", "ban")
            asyncio.run(self.cog.remove.callback(self.cog, ctx, self.staff, *words))
            self.assertEqual(self.cog.grants, {})
        with self.assertRaisesRegex(UsageError, "limits"):
            asyncio.run(self.cog.limit_command.callback(self.cog, ctx, "persona", 5, "15s"))

    def test_shared_persona_shows_in_the_owner_panel(self):
        self.give(self.staff, "persona")
        ctx = self.ctx(self.cog.fakepermissions, author=self.guild.members[self.guild.owner_id])
        self.assertIn("look here", self.cog.overview(ctx).fields[0].value)
        self.assertEqual(self.cog.real_permissions(self.guild), [])


class RoleTests(FakePermissionCase):
    def test_roles_with_access_cannot_be_handed_out(self):
        plain = Role(30, 5)
        self.guild.roles.append(plain)
        self.give(self.trainee, "role")
        self.other.roles = [self.guild.default_role]
        check_roles(self.guild, self.staff, self.other, self.guild.me, plain, bot=self.bot)
        self.give(plain, "ban")
        with self.assertRaisesRegex(BriefUsageError, "fake permissions"):
            check_roles(self.guild, self.staff, self.other, self.guild.me, plain, bot=self.bot)
        self.assertIn("fake permissions", role_problem(self.guild, None, plain, access=self.cog))
        self.bot.protection = NS(exemption_ids=lambda *_: set(), config=lambda gid: {"staff_roles": []},
                                 quarantine=NS(state=NS(data={})))
        self.assertIn(plain.id, restricted_roles(self.guild, self.svc))

    def test_unsuitable_targets_are_refused(self):
        managed = Role(40, 5, managed=True)
        for target in (self.guild.default_role, managed, self.owner, self.guild.me):
            with self.assertRaises(UsageError):
                self.give(target, "ban")

    def test_access_ends_when_a_member_leaves_or_a_role_is_deleted(self):
        self.give(self.other, "ban")
        self.give(self.trainee, "ban")
        self.trainee.guild = self.guild
        asyncio.run(self.cog.on_member_remove(self.other))
        asyncio.run(self.cog.on_guild_role_delete(self.trainee))
        self.assertEqual(self.cog.grants, {})
        self.assertEqual(fp.load(self.root)[0], {})


class LimitTests(FakePermissionCase):
    def setUp(self):
        super().setUp()
        self.give(self.trainee, *fp.ACTIONS)
        self.stop = AsyncMock()

    def use(self, command, *given, at=1000.0, **changes):
        with patch.object(fp, "monotonic", return_value=at), patch.object(self.cog, "stop_member", self.stop):
            asyncio.run(self.cog.guard(self.ctx(command, *given, **changes)))

    def test_fifth_ban_in_fifteen_seconds_is_blocked(self):
        for n in range(4):
            self.use(ban, str(1000 + n), at=1000 + n)
        with self.assertRaisesRegex(UsageError, "limit"):
            self.use(ban, "2000", at=1010)
        self.stop.assert_awaited_once()
        self.assertFalse(self.cog.granted(self.guild, self.staff, "ban"))
        self.assertFalse(self.cog.granted(self.guild, self.staff, "kick"))

    def test_slower_bans_are_stopped_by_the_hourly_limit(self):
        for n in range(19):
            self.use(ban, str(1000 + n), at=1000 + n * 60)
        with self.assertRaises(UsageError):
            self.use(ban, "5000", at=1000 + 19 * 60)

    def test_trying_the_same_person_again_counts_once(self):
        for mention in ("<@1234>", "1234", "<@!1234>") * 4:
            self.use(ban, mention)
        self.stop.assert_not_awaited()

    def test_severe_warnings_count_as_bans_and_undoing_never_counts(self):
        for n in range(4):
            self.use(mw, NS(id=n + 500), "severe")
        for n in range(30):
            self.use(unban, str(n))
        with self.assertRaises(UsageError):
            self.use(ban, "900")

    def test_taking_several_roles_from_one_person_is_stopped(self):
        bot = commands.Bot(command_prefix="?", intents=discord.Intents.none(), help_command=None)
        install_role(bot, self.root)
        group = bot.get_command("role")
        for command in (group, group.get_command("remove"), group.get_command("add")):
            self.cog.stops.clear()
            self.cog.used.clear()
            for n in range(4):
                self.use(command, self.other, Role(50 + n, 2), message=n)
            with self.assertRaises(UsageError, msg=command.qualified_name):
                self.use(command, self.other, Role(60, 2), message=9)
            self.assertIn((100, 4), self.cog.stops)

    def test_repeated_warnings_to_one_person_all_count(self):
        for n in range(7):
            self.use(mw, NS(id=500), "low", message=n)
        with self.assertRaises(UsageError):
            self.use(mw, NS(id=500), "low", message=99)

    def test_every_purge_counts_towards_the_limit(self):
        for n in range(4):
            self.use(purge, 100, message=n)
        with self.assertRaises(UsageError):
            self.use(purge, 100, message=9)

    def test_only_people_the_owner_gave_access_have_a_limit(self):
        self.other.roles = [self.guild.default_role]
        for person in (self.owner, self.admin, self.other):
            for n in range(30):
                self.use(ban, str(n), author=person)
        self.stop.assert_not_awaited()
        self.give(self.admin, "ban")
        with self.assertRaises(UsageError):
            for n in range(5):
                self.use(ban, str(800 + n), author=self.admin)

    def log(self, action, *, actor=4, target=5, number=1, before=(), age=0, **after):
        entry = NS(id=number, guild=self.guild, user_id=actor, target=NS(id=target), action=action,
                   before=NS(roles=[NS(id=n) for n in before]), after=NS(**after),
                   created_at=discord.utils.utcnow() - timedelta(seconds=age))
        with patch.object(self.cog, "stop_member", self.stop):
            asyncio.run(self.cog.on_audit_log_entry_create(entry))

    def test_roles_removed_in_discord_itself_reach_the_limit(self):
        kind = discord.AuditLogAction.member_role_update
        for n in range(4):
            self.log(kind, number=n, before=(1, 2), roles=[NS(id=1)])
        self.stop.assert_not_awaited()
        self.log(kind, number=9, before=(1, 2), roles=[NS(id=1)])
        self.assertEqual(self.stop.await_args.args[1:], (self.staff, "role"))
        self.assertFalse(self.stop.await_args.kwargs["blocked"])
        self.assertIn((100, 4), self.cog.stops)
        self.log(kind, number=10, before=(1, 2, 3, 4, 5, 6), roles=[NS(id=1)])
        self.assertEqual(self.stop.await_count, 2, "Someone who was stopped but not quarantined is still watched.")

    def test_commands_and_discord_actions_share_one_limit(self):
        for n in range(2):
            self.use(ban, str(700 + n), at=1000)
        with patch.object(fp, "monotonic", return_value=1001):
            self.log(discord.AuditLogAction.ban, target=700, number=1)
            self.log(discord.AuditLogAction.ban, target=702, number=2)
            self.log(discord.AuditLogAction.ban, target=703, number=3)
            self.stop.assert_not_awaited()
            self.log(discord.AuditLogAction.ban, target=704, number=4)
        self.stop.assert_awaited_once()

    def test_old_entries_the_owner_and_other_people_are_not_counted(self):
        kind = discord.AuditLogAction.member_role_update
        self.other.roles = [self.guild.default_role]
        for extra in ({"age": 90}, {"actor": 99}, {"actor": 5}, {"actor": 12345}, {"actor": None}):
            self.log(kind, before=range(30, 50), roles=[], **extra)
        self.stop.assert_not_awaited()

    def test_panel_names_people_who_can_go_around_actualic(self):
        ctx = NS(guild=self.guild, clean_prefix="?")
        self.assertNotIn("Also have the real permission", [f.name for f in self.cog.overview(ctx).fields])
        self.trainee.permissions = discord.Permissions(manage_roles=True)
        found = {f.name: f.value for f in self.cog.overview(ctx).fields}
        self.assertIn("<@&20>", found["Also have the real permission"])

    def test_commands_sent_together_cannot_slip_past(self):
        async def together():
            return await asyncio.gather(*(self.cog.guard(self.ctx(purge, 100, message=700 + n)) for n in range(12)), return_exceptions=True)
        with patch.object(self.cog, "stop_member", self.stop):
            results = asyncio.run(together())
        self.assertEqual([result is None for result in results], [True] * 4 + [False] * 8)
        self.stop.assert_awaited_once()
        self.assertFalse(self.cog.granted(self.guild, self.staff, "ban"))

    def test_a_stopped_member_keeps_only_their_real_permissions(self):
        self.cog.stops.add((100, 4))
        ctx = self.ctx(ban, "700")
        with self.assertRaises(UsageError):
            asyncio.run(self.cog.guard(ctx))
        ctx.permissions = discord.Permissions(ban_members=True)
        asyncio.run(self.cog.guard(ctx))

    def test_reaching_a_limit_quarantines_and_tells_staff(self):
        self.bot.protection = NS(config=lambda gid: {"alert_channel": 7}, alert=AsyncMock())
        with patch("security.auto_actions.punish", AsyncMock(return_value="Quarantined")) as punish:
            asyncio.run(self.cog.stop_member(self.guild, self.staff, "ban"))
        self.assertEqual(punish.await_args.args[2:4], (4, "quarantine"))
        self.assertTrue(punish.await_args.kwargs["owner_rule"])
        self.assertIn("Quarantined", self.bot.protection.alert.await_args.args[2])
        self.assertEqual(fp.load(self.root)[2], {(100, 4)})

    def test_owner_is_messaged_without_an_alert_channel(self):
        self.bot.protection = NS(config=lambda gid: {}, alert=AsyncMock())
        with patch("security.auto_actions.punish", AsyncMock(return_value="Not applied: the member already left")):
            asyncio.run(self.cog.stop_member(self.guild, self.staff, "ban"))
        self.owner.send.assert_awaited_once()

    def test_owner_can_give_access_back(self):
        self.cog.stops.add((100, 4))
        self.assertTrue(asyncio.run(self.cog.restore(100, 4)))
        self.assertTrue(self.cog.granted(self.guild, self.staff, "ban"))

    def test_default_limits_are_valid(self):
        for name, limit in LIMITS:
            self.assertEqual(fp.make_limit(*limit), limit, name)
        for bad in ((1, 15, 20), (5, 2, 20), (5, None, 20), (10, 15, 5)):
            with self.assertRaises(UsageError):
                fp.make_limit(*bad)


class OwnerTests(CommunityCase):
    async def test_only_the_owner_can_open_or_change_settings(self):
        cog = fp.FakePermissions(self.bot, self.root)
        self.assertTrue(owner_settings_only(cog.fakepermissions))
        ctx = NS(guild=self.guild, author=self.guild.members[1], send=AsyncMock(), clean_prefix="?", bot=self.bot)
        for command, args in ((cog.fakepermissions, ()), (cog.give, (self.guild.mod, "ban")), (cog.remove, (self.guild.mod,)),
                              (cog.limit_command, ("ban", 5, "15s")), (cog.restore_command, (self.guild.members[4],))):
            with self.assertRaises(OwnerSettingsRequired):
                await command.callback(cog, ctx, *args)
        ctx.send.assert_not_awaited()
        self.assertEqual(cog.grants, {})

    async def test_panel_gives_access_and_changes_limits(self):
        cog = fp.FakePermissions(self.bot, self.root)
        ctx = NS(guild=self.guild, author=self.guild.members[99], send=AsyncMock(), clean_prefix="?", bot=self.bot)
        await cog.fakepermissions.callback(cog, ctx)
        panel = ctx.send.await_args.kwargs["view"]

        def click(user, *values):
            return NS(user=self.guild.members[user], data={"values": list(values)}, guild_id=self.guild.id,
                      response=NS(edit_message=AsyncMock(), send_message=AsyncMock(), send_modal=AsyncMock()))
        self.assertFalse(await panel.interaction_check(click(1)))
        self.assertTrue(await panel.interaction_check(click(99)))
        await panel.chose_target(click(99, "10"))
        await panel.chose_access(click(99, "ban", "kick"))
        self.assertEqual(cog.grants, {(100, "role", 10): {"ban", "kick"}})
        choose = click(99, "ban")
        await panel.chose_limit(choose)
        modal = choose.response.send_modal.await_args.args[0]
        modal.count._value, modal.seconds._value, modal.hour._value = "3", "10s", "12"
        await modal.on_submit(click(99))
        self.assertEqual(cog.limit(100, "ban"), (3, 10, 12))
        await panel.chose_access(click(99))
        self.assertEqual(cog.grants, {})

    async def test_loading_connects_the_commands_and_the_limit_check(self):
        cog = fp.FakePermissions(self.bot, self.root)
        fp.save_grant(self.root, 100, "role", 10, {"ban"})
        await cog.cog_load()
        self.assertIs(self.bot.fake_permissions, cog)
        self.assertEqual(self.bot._before_invoke, cog.guard)
        self.assertTrue(cog.granted(self.guild, self.guild.members[4], "ban"))
        await cog.cog_unload()
        self.assertIsNone(self.bot.fake_permissions)
