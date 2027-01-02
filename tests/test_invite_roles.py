import asyncio
import time
import unittest
from collections import OrderedDict
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import discord
from discord.ext import commands

from security import invite_roles
from security.invite_roles import InviteRoles, watch
from security.protection_commands import add_invite_roles, invite_role_fixes, invites_there
from security.security_features import Protection
from tests.fixtures import ProtectionCase


def refused(status=403):
    return discord.HTTPException(NS(status=status, reason="no"), "no")


class InviteRoleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = {"invite_roles": "timeout", "invite_roles_seconds": 600}
        self.maker = NS(id=11, guild_permissions=NS(administrator=False))
        self.channel = NS(id=5)
        self.guild = NS(id=1, owner_id=99, get_member=lambda uid: self.maker, get_channel=lambda cid: self.channel)
        self.service = Mock(config=lambda guild: self.cfg, bounded=Protection.bounded, alert=AsyncMock())
        self.service.exemption_ids.return_value = set()
        self.service.deleted = OrderedDict()
        self.bot = Mock(user=NS(id=7), get_guild=lambda gid: self.guild, delete_invite=AsyncMock())
        self.guard = InviteRoles(self.bot, self.service)
        punished = patch.object(invite_roles, "punish", AsyncMock(return_value="Timed out"))
        self.punish = punished.start()
        self.addCleanup(punished.stop)

    def invite(self, code="abc"):
        return {"guild_id": "1", "channel_id": "5", "code": code, "inviter": {"id": "11"}, "role_ids": ["70"]}

    def joiner(self, *roles, uid=20):
        return NS(id=uid, guild=self.guild, mention=f"<@{uid}>", roles=[NS(id=role) for role in (1, *roles)],
                  remove_roles=AsyncMock())

    async def test_the_invite_is_deleted_and_its_maker_punished(self):
        await self.guard.created(self.invite())
        self.assertEqual(self.bot.delete_invite.await_args.args, ("abc",))
        self.assertEqual(self.punish.await_args.args[2:4], (11, "timeout"))
        self.assertEqual(self.punish.await_args.kwargs["seconds"], 600)
        self.assertIn("The invite was deleted", self.service.alert.await_args.args[2])

    def message(self, text, guild=None, author=11):
        return NS(id=300, guild=guild or self.guild, content=text, author=NS(id=author), delete=AsyncMock())

    async def test_messages_linking_to_a_refused_invite_are_deleted(self):
        await self.guard.created(self.invite())
        self.guard.flagged.clear()
        for text in ("join https://discord.gg/abc now", "discord.com/invite/abc", "https://discord.gg/abc?event=1"):
            message = self.message(text, author=12)
            await self.guard.posted(message)
            message.delete.assert_awaited_once()
            self.assertIn(300, self.service.deleted)

    async def test_other_messages_and_other_servers_are_left_alone(self):
        await self.guard.created(self.invite())
        ours = "https://discord.gg/abc"
        for message in (self.message("https://discord.gg/abcd"), self.message("abc"), self.message(ours, NS(id=2)),
                        self.message(ours, author=7)):
            await self.guard.posted(message)
            message.delete.assert_not_awaited()
        self.cfg = {"invite_roles": "off"}
        message = self.message(ours)
        await self.guard.posted(message)
        message.delete.assert_not_awaited()

    async def test_nothing_happens_while_it_is_off(self):
        self.cfg = {}
        await self.guard.created(self.invite())
        self.bot.delete_invite.assert_not_awaited()
        self.punish.assert_not_awaited()
        self.service.alert.assert_not_awaited()

    async def test_administrators_are_not_skipped(self):
        self.maker.guild_permissions.administrator = True
        self.cfg = {"invite_roles": "quarantine"}
        await self.guard.created(self.invite())
        self.bot.delete_invite.assert_awaited_once()
        self.assertEqual(self.punish.await_args.args[2:4], (11, "quarantine"))
        self.assertTrue(self.punish.await_args.kwargs["owner_rule"])

    async def test_staff_hear_that_an_administrator_cant_be_timed_out(self):
        self.maker.guild_permissions.administrator = True
        await self.guard.created(self.invite())
        self.bot.delete_invite.assert_awaited_once()
        self.punish.assert_not_awaited()
        self.assertIn("doesn't allow that for administrators", self.service.alert.await_args.args[2])

    async def test_members_the_owner_exempted_can_make_them(self):
        self.service.exemption_ids.side_effect = lambda guild, kind: {11} if kind == "users" else set()
        await self.guard.created(self.invite("def"))
        self.bot.delete_invite.assert_not_awaited()
        self.service.alert.assert_not_awaited()
        await self.guard.joined(self.joiner(70))
        self.punish.assert_not_awaited()

    async def test_alert_mode_only_tells_staff(self):
        self.cfg = {"invite_roles": "alert"}
        await self.guard.created(self.invite())
        self.bot.delete_invite.assert_not_awaited()
        self.service.alert.assert_awaited_once()
        await self.guard.joined(self.joiner(70))
        self.assertEqual(self.punish.await_count, 1)
        self.assertEqual(self.punish.await_args.args[3], "alert")

    async def test_whoever_joined_with_the_role_loses_it_and_is_quarantined(self):
        await self.guard.created(self.invite())
        self.punish.reset_mock()
        member, ordinary = self.joiner(70), self.joiner(uid=21)
        await self.guard.joined(ordinary)
        self.punish.assert_not_awaited()
        self.punish.side_effect = lambda *args, **options: member.remove_roles.assert_awaited_once() or "Quarantined"
        await self.guard.joined(member)
        self.assertEqual([role.id for role in member.remove_roles.await_args.args], [70])
        self.assertEqual(self.punish.await_args.args[2:4], (20, "quarantine"))

    async def test_the_same_role_is_fine_once_the_invite_is_long_gone(self):
        await self.guard.created(self.invite())
        self.punish.reset_mock()
        with patch.object(invite_roles.time, "monotonic",
                          return_value=invite_roles.time.monotonic() + invite_roles.GRACE + 1):
            await self.guard.joined(self.joiner(70))
        self.punish.assert_not_awaited()
        self.assertEqual(self.guard.flagged, OrderedDict())

    async def test_an_invite_that_cant_be_deleted_stays_watched(self):
        self.bot.delete_invite.side_effect = refused()
        await self.guard.created(self.invite())
        self.assertIn("couldn't be deleted", self.service.alert.await_args.args[2])
        self.assertIsNone(self.guard.flagged["abc"].until)
        self.guard.gone("abc")
        self.assertIsNotNone(self.guard.flagged["abc"].until)

    async def test_someone_who_joins_while_the_invite_is_being_deleted_is_caught(self):
        deleting, finished = asyncio.Event(), asyncio.Event()

        async def slow(code, reason):
            deleting.set()
            await finished.wait()

        self.bot.delete_invite = slow
        made = asyncio.create_task(self.guard.created(self.invite()))
        await deleting.wait()
        member = self.joiner(70)
        await self.guard.joined(member)
        member.remove_roles.assert_awaited_once()
        finished.set()
        await made

    async def test_an_exempt_role_is_not_enough_to_be_trusted(self):
        self.service.exemption_ids.side_effect = lambda guild, kind: {11} if kind == "roles" else set()
        await self.guard.created(self.invite())
        self.bot.delete_invite.assert_awaited_once()
        self.punish.assert_awaited_once()

    async def test_a_dropped_connection_still_punishes_and_warns_staff(self):
        for error in (aiohttp.ClientConnectionError(), TimeoutError(), OSError()):
            self.bot.delete_invite.side_effect = error
            self.punish.reset_mock()
            await self.guard.created(self.invite())
            self.punish.assert_awaited_once()
            self.assertIn("couldn't be deleted", self.service.alert.await_args.args[2])

    async def test_hidden_characters_and_forwards_dont_get_a_link_through(self):
        await self.guard.created(self.invite())
        forward = self.message("")
        forward.message_snapshots = [NS(content="https://discord.gg/abc")]
        for message in (self.message("discord\u200b.gg/abc"), self.message("discord . gg / abc"), forward):
            await self.guard.posted(message)
            message.delete.assert_awaited_once()


class CatchUpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = {"invite_roles": "ban", "invite_roles_since": 1_800_000_000}
        self.guild = NS(id=1, owner_id=99, get_member=lambda uid: None, get_channel=lambda cid: None)
        self.service = Mock(config=lambda guild: self.cfg, bounded=Protection.bounded, alert=AsyncMock())
        self.service.exemption_ids.return_value = {12}
        self.listed = AsyncMock(return_value=[])
        self.bot = Mock(user=NS(id=7), guilds=[self.guild], get_guild=lambda gid: self.guild,
                        delete_invite=AsyncMock(), http=NS(invites_from=self.listed))
        self.guard = InviteRoles(self.bot, self.service)
        punished = patch.object(invite_roles, "punish", AsyncMock())
        self.punish = punished.start()
        self.addCleanup(punished.stop)

    @staticmethod
    def invite(code, made, inviter="11", **extra):
        when = datetime.fromtimestamp(made, timezone.utc).isoformat()
        return {"code": code, "created_at": when, "inviter": {"id": inviter}, "channel": {"id": "5"},
                "roles": [{"id": "70"}], **extra}

    async def test_only_new_role_invites_from_untrusted_people_are_deleted(self):
        self.listed.return_value = [
            self.invite("old", 1_799_999_999), self.invite("trusted", 1_800_000_009, "12"),
            self.invite("owner", 1_800_000_009, "99"), self.invite("plain", 1_800_000_009, roles=[]),
            self.invite("bad", 1_800_000_009, uses=2)]
        await self.guard.catch_up()
        self.assertEqual([call.args for call in self.bot.delete_invite.await_args_list], [("bad",)])
        self.punish.assert_not_awaited()
        text = self.service.alert.await_args.args[2]
        self.assertIn("nobody was punished", text)
        self.assertIn("used 2 times", text)

    async def test_nothing_is_listed_unless_the_owner_asked_for_deleting(self):
        for cfg in ({}, {"invite_roles": "off", "invite_roles_since": 1}, {"invite_roles": "ban"},
                    {"invite_roles": "alert", "invite_roles_since": 1}):
            self.cfg = cfg
            await self.guard.catch_up()
        self.listed.assert_not_awaited()

    async def test_a_refused_list_changes_nothing_and_is_reported(self):
        self.listed.side_effect = refused()
        await self.guard.catch_up()
        self.bot.delete_invite.assert_not_awaited()
        self.assertIsNone(await self.guard.existing(self.guild))
        self.assertIn("wouldn't list", invites_there(None))

    async def test_the_list_never_shows_a_working_link(self):
        self.listed.return_value = [self.invite(f"secret{number}", 1) for number in range(7)]
        text = invites_there(await self.guard.existing(self.guild))
        self.assertNotIn("secret", text)
        self.assertIn("<@&70> · made by <@11> in <#5>", text)
        self.assertIn("and 2 more", text)


class RealQuarantineTests(ProtectionCase):
    async def test_an_administrator_really_loses_their_roles(self):
        self.service.update(100, invite_roles="quarantine")
        self.bot.protection, self.bot.delete_invite = self.service, AsyncMock()
        self.bot.get_guild = lambda guild_id: self.guild
        admin = self.guild.members[1]
        self.assertTrue(admin.guild_permissions.administrator)
        await InviteRoles(self.bot, self.service).created(
            {"guild_id": "100", "channel_id": str(self.channel.id), "code": "abc", "inviter": {"id": "1"}, "role_ids": ["80"]})
        self.assertFalse(admin.guild_permissions.administrator)
        self.assertEqual(self.service.quarantine.active(100, 1)["status"], "active")
        sent = [call.kwargs["view"].embed for call in self.channel.send.await_args_list
                if hasattr(call.kwargs.get("view"), "embed")]
        self.assertTrue(any("The invite was deleted" in str(embed.to_dict()) for embed in sent))


class SettingTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_owner_can_change_the_setting(self):
        added = {}
        group = NS(command=lambda **options: lambda function: added.setdefault("command", function))
        service = Mock(config=lambda guild: {}, change=AsyncMock())
        guard = Mock(existing=AsyncMock(return_value=[]))
        with patch("security.protection_commands.install_invite_roles", return_value=guard):
            add_invite_roles(Mock(), service, group)
        everything = Mock(administrator=True, manage_roles=True)
        guild = NS(id=1, owner_id=99, me=NS(guild_permissions=everything))
        ctx = NS(guild=guild, author=NS(id=11), clean_prefix=".", send=AsyncMock())
        for action in ("off", "quarantine"):
            with self.assertRaises(commands.CommandError):
                await added["command"](ctx, action)
        service.change.assert_not_awaited()
        await added["command"](ctx, "status")
        ctx.author.id = 99
        await added["command"](ctx, "quarantine")
        guild_id, saved = service.change.await_args.args
        self.assertEqual((guild_id, saved["invite_roles"]), (1, "quarantine"))
        self.assertAlmostEqual(saved["invite_roles_since"], time.time(), delta=5)

    async def test_status_says_what_stops_it_from_working(self):
        service = Mock()
        service.staff_channel.return_value = None
        ctx = NS(guild=NS(me=NS(guild_permissions=NS(administrator=False, manage_channels=False))), clean_prefix=".")
        for mode, needed in (("alert", "Manage Channels"), ("ban", "Administrator")):
            fixes = " ".join(invite_role_fixes(ctx, service, mode))
            self.assertIn(needed, fixes)
            self.assertIn(".protection alerts", fixes)
        ctx.guild.me.guild_permissions.administrator = True
        service.staff_channel.return_value = NS(id=5)
        self.assertEqual(invite_role_fixes(ctx, service, "ban"), [])


class WatchTests(unittest.TestCase):
    def test_only_invites_with_roles_are_passed_on(self):
        original = Mock()
        parsers = {"INVITE_CREATE": original}
        bot = Mock(_connection=NS(parsers=parsers))
        self.assertTrue(watch(bot))
        parsers["INVITE_CREATE"]({"guild_id": "1", "code": "a"})
        bot.dispatch.assert_not_called()
        data = {"guild_id": "1", "code": "b", "role_ids": ["70"]}
        parsers["INVITE_CREATE"](data)
        bot.dispatch.assert_called_once_with("invite_roles", data)
        self.assertEqual(original.call_count, 2)

    def test_the_installed_discord_library_still_has_the_event(self):
        client = discord.Client(intents=discord.Intents.default())
        self.assertIn("INVITE_CREATE", client._connection.parsers)
        self.assertTrue(watch(client))


if __name__ == "__main__":
    unittest.main()
