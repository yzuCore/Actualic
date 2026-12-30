import asyncio
from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

from core.command_ui import UsageError
from moderation.nickname import NicknameTarget, install_nickname, nickname_value
from security.panic import PanicService, hide_plan, install_panic, lock_plan


class EmergencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.bot = SimpleNamespace(user=SimpleNamespace(id=55))
        self.guild = SimpleNamespace(id=1, fetch_member=AsyncMock())
        self.slowmode = 0
        self.preview = [{"kind": "slow", "channel": 2, "before": 0, "after": 30}]

        async def read(guild, job):
            return self.slowmode, SimpleNamespace(
                permissions_for=lambda role: SimpleNamespace(view_channel=True)
            )

        async def write(guild, job, resource, value, reason):
            self.slowmode = value

        self.guild.default_role = object()
        self.service = self.make_service()
        self.service.read_job.side_effect = read
        self.service.write_job.side_effect = write

    def make_service(self):
        service = PanicService(self.bot, self.root)
        service.authorise = AsyncMock()
        service.plan = AsyncMock(return_value=(self.preview, 0))
        service.read_job = AsyncMock()
        service.write_job = AsyncMock()
        service.audit = AsyncMock()
        return service

    async def activate(self):
        return await self.service.activate(
            self.guild, 10, self.service.config(1), 3, self.preview
        )

    async def test_stale_preview_and_revoked_admin_cannot_activate(self):
        with self.assertRaises(UsageError):
            await self.service.activate(self.guild, 10, self.service.config(1), 3, [])
        denied = self.make_service()
        denied.authorise = PanicService.authorise.__get__(denied)
        self.guild.fetch_member.return_value = SimpleNamespace(
            guild_permissions=discord.Permissions.none()
        )
        with self.assertRaises(UsageError):
            await denied.activate(self.guild, 10, denied.config(1), 3, self.preview)
        denied.write_job.assert_not_awaited()

    async def test_journals_before_write_and_restores_after_reload(self):
        write = self.service.write_job.side_effect

        async def confirm_journal(*args):
            self.assertEqual(self.service.record(1)["active"]["jobs"][0]["state"], "uncertain")
            await write(*args)

        self.service.write_job.side_effect = confirm_journal
        self.assertIn("Active", await self.activate())
        restarted = self.make_service()
        restarted.state.invalidate()
        restarted.read_job.side_effect = self.service.read_job.side_effect
        restarted.write_job.side_effect = write
        self.assertIn("Panic is off", await restarted.restore(self.guild, token=restarted.record(1)["active"]["token"]))
        self.assertEqual(self.slowmode, 0)
        self.assertEqual(self.service.record(2), {})

    async def test_restoration_keeps_newer_values_and_retries_failed_write(self):
        await self.activate()
        self.slowmode = 60
        self.assertIn("1 newer", await self.service.restore(self.guild, 10))
        self.assertEqual(self.slowmode, 60)
        self.slowmode = 0
        await self.activate()
        write = self.service.write_job.side_effect
        self.service.write_job.side_effect = OSError()
        self.assertIn("1 changes to retry", await self.service.restore(self.guild, 10))
        self.assertEqual(self.service.record(1)["active"]["phase"], "partial")
        self.service.write_job.side_effect = write
        await self.service.restore(self.guild, 10)
        self.assertEqual(self.slowmode, 0)

    async def test_lock_restoration_keeps_other_overwrite_fields(self):
        overwrite = discord.PermissionOverwrite(send_messages=False, attach_files=False)
        channel = SimpleNamespace(
            overwrites_for=lambda _: overwrite, set_permissions=AsyncMock()
        )
        job = {"kind": "lock", "existed": False}
        await PanicService.write_job(self.service, self.guild, job, channel, None, "test")
        actual = channel.set_permissions.await_args.kwargs["overwrite"]
        self.assertIsNone(actual.send_messages)
        self.assertIs(actual.attach_files, False)

    def test_lock_plan_skips_explicit_nonstaff_allow(self):
        everyone = discord.Object(id=1)
        staff = discord.Object(id=2)
        channel = SimpleNamespace(
            id=3,
            overwrites_for=lambda _: discord.PermissionOverwrite(),
            overwrites={staff: discord.PermissionOverwrite(send_messages=True)},
        )
        self.assertIsNone(lock_plan(channel, everyone, set()))
        self.assertFalse(lock_plan(channel, everyone, {staff.id})["after"])


class FakeRole:
    def __init__(self, number, admin=False):
        self.id, self.permissions = number, discord.Permissions(administrator=admin)


class FakeChannel:
    category_id = None

    def __init__(self, number, guild, access):
        self.id, self.guild, self.access = number, guild, access
        self.edit = AsyncMock(side_effect=self.save)

    async def save(self, *, overwrites, reason):
        self.access = overwrites

    @property
    def overwrites(self):
        return {target: discord.PermissionOverwrite.from_pair(*access.pair()) for target, access in self.access.items()}

    def permissions_for(self, target):
        return SimpleNamespace(view_channel=True)


class HiddenChannelTests(unittest.IsolatedAsyncioTestCase):
    EVERYONE, STAFF, ADMIN, MEMBERS = FakeRole(1), FakeRole(2), FakeRole(3, admin=True), FakeRole(4)

    def setUp(self):
        roles = [self.EVERYONE, self.STAFF, self.ADMIN, self.MEMBERS]
        self.guild = SimpleNamespace(id=1, owner_id=99, roles=roles, default_role=self.EVERYONE,
                                     get_role=lambda number: next((r for r in roles if r.id == number), None))
        self.live = {}
        self.guild.fetch_channels = AsyncMock(side_effect=lambda: list(self.live.values()))
        self.service = PanicService(SimpleNamespace(user=None), Path("unused"))
        self.service.authorise = AsyncMock()

    def channel(self, number, **views):
        self.live[number] = FakeChannel(number, self.guild, {
            getattr(self, name): discord.PermissionOverwrite(view_channel=view, attach_files=False)
            for name, view in views.items()})
        return self.live[number]

    async def views(self, jobs, back=False):
        went, newer = await self.service.change_views(self.guild, jobs, "test", 10, back=back)
        return went, newer, {n: {r.id: o.view_channel for r, o in c.access.items()} for n, c in self.live.items()}

    async def test_hides_every_channel_from_members_but_not_staff(self):
        self.channel(10)
        self.channel(11, EVERYONE=False, MEMBERS=True, ADMIN=True)
        private = self.channel(12, EVERYONE=False, STAFF=True)
        self.assertIsNone(hide_plan(private, {2}))
        before = {n: c.overwrites for n, c in self.live.items()}
        jobs = [job for c in self.live.values() if (job := hide_plan(c, {2}))]
        went, _, seen = await self.views(jobs)
        self.assertEqual(went, {10: "done", 11: "done"})
        self.assertEqual(seen, {10: {1: False, 2: True}, 11: {1: False, 4: False, 3: True, 2: True}, 12: {1: False, 2: True}})
        await self.views(jobs, back=True)
        self.assertEqual({n: c.overwrites for n, c in self.live.items()}, before)

    async def test_a_whole_lockdown_says_why_and_puts_everything_back(self):
        for number in (10, 11, 12):
            self.channel(number)
        before = {n: c.overwrites for n, c in self.live.items()}
        notice = SimpleNamespace(edit=AsyncMock())
        room = SimpleNamespace(id=50, guild=self.guild, send=AsyncMock(return_value=SimpleNamespace(id=51)),
                               get_partial_message=lambda number: notice)
        self.guild.create_text_channel = AsyncMock(return_value=room)
        self.guild.fetch_channel = AsyncMock(return_value=room)
        with tempfile.TemporaryDirectory() as folder:
            service = self.service = PanicService(SimpleNamespace(protection=SimpleNamespace(
                config=lambda _: {"staff_roles": [2], "alert_channel": 12, "raid_mode": "alerts"})), Path(folder))
            service.authorise, service.audit = AsyncMock(), AsyncMock()
            cfg = service.config(1)
            jobs, _ = await service.plan(self.guild, cfg, 10)
            self.assertEqual([job["channel"] for job in jobs], [10, 11])
            self.assertNotIn("Still visible", await service.activate(self.guild, 10, cfg, 10, jobs, "A *raid*"))
            self.assertFalse(self.live[10].access[self.EVERYONE].view_channel)
            access = self.guild.create_text_channel.await_args.kwargs["overwrites"][self.EVERYONE]
            self.assertEqual((access.view_channel, access.send_messages), (True, False))
            fields = [field.value for field in room.send.await_args.kwargs["embed"].fields]
            self.assertEqual(fields, [r"A \*raid\*", "<@10>"])
            self.assertIn("Panic is off", await service.restore(self.guild, 10))
            self.assertIsNone(service.record(1).get("active"))
        self.assertEqual({n: c.overwrites for n, c in self.live.items()}, before)
        notice.edit.assert_awaited_once()

    async def test_keeps_what_staff_changed_during_the_lockdown(self):
        channel = self.channel(10, EVERYONE=None, MEMBERS=True)
        jobs = [hide_plan(channel, set())]
        await self.views(jobs)
        channel.access[self.MEMBERS].view_channel = None
        _, newer, seen = await self.views(jobs, back=True)
        self.assertEqual((newer, seen), (1, {10: {1: None, 4: None}}))

    async def test_one_refused_channel_does_not_stop_the_others(self):
        jobs = [hide_plan(self.channel(number), set()) for number in range(10, 35)]
        response = SimpleNamespace(status=400, reason="Bad Request")
        self.live[12].edit = AsyncMock(side_effect=discord.HTTPException(response, {"code": 350001, "message": "no"}))
        self.live[13].edit = AsyncMock(side_effect=TimeoutError())
        del self.live[14]
        went, _, seen = await self.views(jobs)
        self.assertEqual((went[12], went[13], went[14]), ("refused", "unsure", "done"))
        self.assertEqual(sum(view == {1: False} for view in seen.values()), 22)

    async def test_stops_when_whoever_started_it_loses_administrator(self):
        jobs = [hide_plan(self.channel(number), set()) for number in range(10, 35)]
        self.service.authorise.side_effect = [None, UsageError("no")]
        went, _, _ = await self.views(jobs)
        self.assertEqual(len(went), 10)


class NicknameTests(unittest.IsolatedAsyncioTestCase):
    def test_nickname_is_trimmed_reset_and_length_checked(self):
        self.assertEqual(nickname_value(" new nickname "), "new nickname")
        self.assertIsNone(nickname_value("RESET"))
        for value in ("", "x" * 33, "name\nname"):
            with self.assertRaises(UsageError):
                nickname_value(value)

    async def test_alias_and_admin_subcommands_register(self):
        bot = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        async with bot, AsyncWorkspace() as root:
            install_nickname(bot, root)
            install_panic(bot, root)
            self.assertIs(bot.get_command("nick"), bot.get_command("nickname"))
            self.assertIsNotNone(bot.get_command("panic off"))
            self.assertIsNotNone(bot.get_command("panic status"))
            for name in ("panic", "panic off", "panic status"):
                ctx = SimpleNamespace(
                    guild=SimpleNamespace(id=1),
                    author=SimpleNamespace(guild_permissions=discord.Permissions.none()),
                )
                with self.assertRaises(commands.MissingPermissions):
                    for check in bot.get_command(name).checks:
                        await discord.utils.maybe_coroutine(check, ctx)

    async def test_self_nickname_uses_change_nickname_and_retains_bot_hierarchy(self):
        bot = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        async with bot, AsyncWorkspace() as root:
            install_nickname(bot, root)
            bot._connection.user = SimpleNamespace(id=3)
            member = SimpleNamespace(id=1, top_role=1, nick=None, mention="<@1>", edit=AsyncMock(),
                                     guild_permissions=discord.Permissions(change_nickname=True))
            service = SimpleNamespace(id=3, top_role=3, guild_permissions=discord.Permissions(manage_nicknames=True))
            guild = SimpleNamespace(id=4, owner_id=9, me=service,
                                    fetch_member=AsyncMock(side_effect={1:member,3:service}.get))
            ctx = SimpleNamespace(guild=guild, author=member, send=AsyncMock())
            self.assertIs(await NicknameTarget().convert(ctx, "me"), member)
            cmd = bot.get_command("nickname").callback
            with patch("moderation.nickname.require_moderation_scope") as scope, patch(
                "moderation.nickname.prepare_intent", return_value=root / "journal.intent"
            ), patch("moderation.nickname.confirm_intent", return_value=(1, None)):
                await cmd(ctx, member, value="new name")
                member.edit.assert_awaited_once()
                scope.assert_not_called()
                guild.owner_id = member.id
                with self.assertRaisesRegex(UsageError, "server owner"):
                    await cmd(ctx, member, value="another name")
                member.edit.assert_awaited_once()

    async def test_nickname_records_previous_and_new_and_rechecks_scope(self):
        bot = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        async with bot, AsyncWorkspace() as root:
            install_nickname(bot, root)
            bot._connection.user = SimpleNamespace(id=3)
            perms = discord.Permissions(manage_nicknames=True)
            actor = SimpleNamespace(id=1, top_role=10, guild_permissions=perms)
            target = SimpleNamespace(id=2, top_role=2, nick="before", mention="<@2>", edit=AsyncMock())
            service = SimpleNamespace(id=3, top_role=9, guild_permissions=perms)
            users = {1: actor, 2: target, 3: service}
            guild = SimpleNamespace(id=4, owner_id=9, me=service, fetch_member=AsyncMock(side_effect=users.get))
            ctx = SimpleNamespace(guild=guild, author=actor, send=AsyncMock())
            cmd = bot.get_command("nickname").callback
            with patch("moderation.nickname.require_moderation_scope", side_effect=[None, UsageError("revoked")]), patch(
                "moderation.nickname.prepare_intent", return_value=root / "journal.intent"
            ), patch("moderation.nickname.abandon_intent") as abandon:
                with self.assertRaisesRegex(UsageError, "revoked"):
                    await cmd(ctx, target, value="after")
                target.edit.assert_not_awaited()
                abandon.assert_called_once()
            with patch("moderation.nickname.require_moderation_scope"), patch(
                "moderation.nickname.prepare_intent", return_value=root / "journal.intent"
            ) as prepare, patch("moderation.nickname.confirm_intent", return_value=(4, None)) as confirm:
                await cmd(ctx, target, value="after")
                self.assertEqual(prepare.call_args.kwargs["reason"], "Nickname changed from 'before' to 'after'")
                self.assertEqual(target.edit.await_args.kwargs["nick"], "after")
                confirm.assert_called_once()


class AsyncWorkspace:
    async def __aenter__(self):
        self.workspace = tempfile.TemporaryDirectory()
        return Path(self.workspace.name)

    async def __aexit__(self, *args):
        self.workspace.cleanup()
