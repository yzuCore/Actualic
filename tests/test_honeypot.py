"""The honeypot channel that catches spam accounts."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

import bot as actualic
from security.honeypot_features import Honeypot, WARNING
from tests.fixtures import context
from tests.support import off_loop_database


class HoneypotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bot = Mock()
        self.bot.protection.exempt.return_value = False
        self.bot.protection.alert = AsyncMock()
        self.trap = Honeypot(self.bot, self.root)
        self.ctx = context()
        self.member = NS(
            id=11,
            bot=False,
            top_role=1,
            joined_at=None,
            guild_permissions=NS(administrator=False),
        )
        self.guild = self.ctx.guild
        self.guild.me.guild_permissions.manage_channels = True
        self.warning = NS(
            author=self.guild.me, content=WARNING, id=21, edit=AsyncMock()
        )
        self.channel = Mock(id=12)
        self.channel.edit = AsyncMock()
        self.channel.topic = WARNING
        self.channel.name = "honeypot"
        self.channel.fetch_message = AsyncMock(return_value=self.warning)
        self.channel.send = AsyncMock(return_value=self.warning)
        self.guild.text_channels = []
        self.guild.create_text_channel = AsyncMock(return_value=self.channel)
        self.guild.get_channel = lambda channel_id: (
            self.channel if channel_id == 12 else None
        )
        self.guild.fetch_member = AsyncMock(return_value=self.member)
        self.guild.ban = AsyncMock()
        self.guild.unban = AsyncMock()
        self.guild.fetch_ban = AsyncMock(
            return_value=NS(reason="Actualic honeypot message 22")
        )
        self.msg = NS(
            guild=self.guild,
            author=self.member,
            channel=self.channel,
            webhook_id=None,
            is_system=lambda: False,
            id=22,
        )

    async def test_setup_idempotent_and_off(self):
        await self.trap.configure(self.ctx, "setup")
        await self.trap.configure(self.ctx, "setup")
        self.guild.create_text_channel.assert_awaited_once()
        self.channel.send.assert_awaited_once_with(WARNING)
        await self.trap.configure(self.ctx, "off")
        self.assertFalse(await self.trap.handle(self.msg))
        self.guild.ban.assert_not_awaited()

    async def test_existing_unrelated_channel_is_never_armed(self):
        self.guild.text_channels = [self.channel]
        await self.trap.configure(self.ctx, "setup")
        self.assertFalse(self.trap.settings.data)
        self.guild.create_text_channel.assert_not_awaited()

    async def test_honeypot_softban_bans_then_unbans(self):
        await self.trap.configure(self.ctx, "setup")
        self.assertTrue(await self.trap.handle(self.msg))
        self.guild.ban.assert_awaited_once_with(
            self.member,
            reason="Actualic honeypot message 22",
            delete_message_seconds=300,
        )
        self.guild.unban.assert_awaited_once()
        self.assertFalse(self.trap.pending.data)

    async def test_honeypot_never_uses_the_database_on_the_event_loop(self):
        with off_loop_database():
            await self.trap.configure(self.ctx, "setup")
            await self.trap.handle(self.msg)
            await self.trap.configure(self.ctx, "action", "kick")
            await self.trap.configure(self.ctx, "off")
        self.guild.ban.assert_awaited_once()
        self.assertFalse(self.trap.settings.data[str(self.guild.id)]["armed"])

    async def test_turning_the_honeypot_off_while_a_record_saves_stops_the_ban(self):
        await self.trap.configure(self.ctx, "setup")
        save = self.trap.pending.put

        def save_then_disarm(key, record):
            save(key, record)
            config = self.trap.settings.data[str(self.guild.id)]
            self.trap.settings.put(self.guild.id, {**config, "armed": False})

        self.trap.pending.put = save_then_disarm
        await self.trap.handle(self.msg)
        self.guild.ban.assert_not_awaited()
        self.assertFalse(self.trap.pending.data)

    async def test_exempt_member_missing_warning_and_other_channel(self):
        await self.trap.configure(self.ctx, "setup")
        self.bot.protection.exempt.return_value = True
        self.assertFalse(await self.trap.handle(self.msg))
        self.bot.protection.exempt.return_value = False
        self.warning.content = "changed"
        await self.trap.handle(self.msg)
        self.msg.channel = NS(id=999)
        self.assertFalse(await self.trap.handle(self.msg))
        self.guild.ban.assert_not_awaited()

    async def test_partial_failure_recovered_after_restart(self):
        await self.trap.configure(self.ctx, "setup")
        self.guild.unban.side_effect = discord.Forbidden(
            NS(status=403, reason="Forbidden"), "Forbidden"
        )
        await self.trap.handle(self.msg)
        self.assertTrue(self.trap.pending.data)
        await self.trap.handle(self.msg)
        self.guild.ban.assert_awaited_once()
        self.guild.unban.side_effect = None
        self.bot.get_guild.return_value = self.guild
        restarted = Honeypot(self.bot, self.root)
        await restarted.recover()
        self.assertFalse(restarted.pending.data)
        self.assertEqual(self.guild.unban.await_count, 2)

    async def test_separate_moderator_ban_preserved(self):
        await self.trap.configure(self.ctx, "setup")
        self.guild.fetch_ban.return_value = NS(reason="Separate ban")
        await self.trap.handle(self.msg)
        self.guild.unban.assert_not_awaited()

    async def test_manual_ban_checks_uncached_member_hierarchy(self):
        self.member.top_role = self.ctx.author.top_role
        with patch.object(
            actualic.bot, "fetch_user", AsyncMock(return_value=self.member)
        ):
            await actualic.ban.callback(self.ctx, str(self.member.id))
        self.guild.fetch_member.assert_awaited_once_with(self.member.id)
        self.guild.ban.assert_not_awaited()
        self.assertIn("too high", self.ctx.send.await_args.args[0])

    async def test_snipe_requires_history_for_both_spellings(self):
        for name in ("snipe", "s"):
            ctx = NS(permissions=discord.Permissions.none())
            with self.assertRaises(actualic.commands.MissingPermissions):
                actualic.bot.get_command(name).checks[-1](ctx)
