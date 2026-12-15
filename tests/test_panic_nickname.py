"""The emergency lockdown and nickname commands."""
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
from security.panic import PanicService, install_panic, lock_plan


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
