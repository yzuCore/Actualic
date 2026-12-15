"""Alerts when a channel permission gives someone too much power."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from core.command_ui import UsageError
from security.security_features import Protection
from security.protection_commands import install_protection
from security.protection_rules import overwrite_grants
from tests.support import Guild


def overwrite(n, guild, action="overwrite_update", *, actor=4, before=None, after=None, subject=None):
    return NS(id=n, action=getattr(discord.AuditLogAction, action), guild=guild, user_id=actor,
              target=NS(id=700 + n, name="general"), extra=subject or NS(id=4242),
              created_at=discord.utils.utcnow(), before=before or NS(), after=after or NS())


class OverwriteGrantTests(unittest.TestCase):
    def test_only_newly_allowed_sensitive_permissions_count(self):
        guild = Guild()
        entry = overwrite(1, guild, before=NS(allow=discord.Permissions(manage_webhooks=True)),
                          after=NS(allow=discord.Permissions(manage_webhooks=True, mention_everyone=True,
                                                             manage_roles=True, send_messages=True)))
        self.assertEqual(overwrite_grants(entry), ["manage permissions", "mention everyone"])
        created = overwrite(2, guild, "overwrite_create", after=NS(allow=discord.Permissions(manage_channels=True)))
        self.assertEqual(overwrite_grants(created), ["manage channels"])
        harmless = overwrite(3, guild, after=NS(allow=discord.Permissions(send_messages=True, view_channel=True)))
        self.assertEqual(overwrite_grants(harmless), [])
        removed = overwrite(4, guild, "overwrite_delete", before=NS(allow=discord.Permissions(manage_channels=True)))
        self.assertEqual(overwrite_grants(removed), [])


class OverwriteAlertTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.guild = Guild()
        self.channel = self.guild.channel(overwrites={
            self.guild.default_role: discord.PermissionOverwrite(view_channel=False),
        })
        self.channel.send.return_value = NS(edit=AsyncMock())
        ops = NS(protection_incident=AsyncMock(return_value=("saved", 1)), incident=AsyncMock())
        self.service = Protection(NS(user=self.guild.me, staff_ops=ops), Path(temp.name), lambda: {})
        self.service.update(self.guild.id, alert_channel=self.channel.id)
        self.grant = dict(after=NS(allow=discord.Permissions(manage_webhooks=True)))

    async def test_permission_alerts_are_off_until_turned_on(self):
        await self.service.audit(overwrite(1, self.guild, **self.grant))
        self.channel.send.assert_not_awaited()

    async def test_alert_names_who_where_and_what(self):
        self.service.update(self.guild.id, alert_overwrites=True)
        await self.service.audit(overwrite(1, self.guild, **self.grant))
        embed = self.channel.send.await_args.kwargs["embed"]
        self.assertIn("Channel permissions granted", embed.title)
        self.assertIn("<@4242>", embed.description)
        self.assertIn("**manage webhooks**", embed.description)
        self.assertIn("<#701>", embed.description)

    async def test_repeat_grants_on_the_same_overwrite_are_not_repeated(self):
        self.service.update(self.guild.id, alert_overwrites=True)
        await self.service.audit(overwrite(1, self.guild, **self.grant))
        first = overwrite(2, self.guild, **self.grant)
        first.target = NS(id=701, name="general")
        await self.service.audit(first)
        self.assertEqual(self.channel.send.await_count, 1)

    async def test_exempt_members_and_harmless_changes_stay_quiet(self):
        self.service.update(self.guild.id, alert_overwrites=True, exempt_users=[4])
        await self.service.audit(overwrite(1, self.guild, **self.grant))
        self.service.update(self.guild.id, exempt_users=[])
        await self.service.audit(overwrite(2, self.guild, after=NS(allow=discord.Permissions(send_messages=True))))
        self.channel.send.assert_not_awaited()


class WatchCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(self.temp.cleanup)
        self.bot = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        self.addAsyncCleanup(self.bot.close)
        self.service = install_protection(self.bot, Path(self.temp.name), lambda: {})
        self.guild = Guild()
        self.alerts = self.guild.channel(overwrites={
            self.guild.default_role: discord.PermissionOverwrite(view_channel=False),
        })
        self.ctx = NS(guild=self.guild, author=self.guild.members[self.guild.owner_id], channel=self.alerts,
                      bot=self.bot, clean_prefix="?", send=AsyncMock())
        self.watch = self.bot.get_command("protection watch").callback

    async def test_status_lists_every_watcher_off(self):
        await self.watch(self.ctx)
        embed = self.ctx.send.await_args.kwargs["embed"]
        names = [f.name for f in embed.fields]
        self.assertEqual(len(names), 4)
        self.assertTrue(all(name.endswith("· Off") for name in names))
        self.assertIn("Channel permission grants · Off", names)

    async def test_turning_on_needs_an_alert_channel_then_shows_the_new_state(self):
        with self.assertRaises(UsageError):
            await self.watch(self.ctx, "overwrites", "on")
        self.assertFalse(self.service.config(self.guild.id).get("alert_overwrites"))
        self.service.update(self.guild.id, alert_channel=self.alerts.id)
        await self.watch(self.ctx, "overwrites", "on")
        self.assertTrue(self.service.config(self.guild.id)["alert_overwrites"])
        embed = self.ctx.send.await_args.kwargs["embed"]
        self.assertIn("Channel permission grants alerts on", embed.title)
        self.assertIn("Channel permission grants · On", [f.name for f in embed.fields])
        with self.assertRaisesRegex(UsageError, "escalation|overwrites"):
            await self.watch(self.ctx, "everything", "on")


if __name__ == "__main__":
    unittest.main()
