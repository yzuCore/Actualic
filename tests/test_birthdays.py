"""Birthday dates and celebrations."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from community import birthdays as b
from core.command_ui import UsageError


class ParseTests(unittest.TestCase):
    def test_accepted_formats_keep_no_year(self):
        for text in ("14 March", "March 14", "14/03", "14-3", "mar 14"):
            self.assertEqual(b.parse_date(text), (3, 14), text)
        self.assertEqual(b.parse_date("29 feb"), (2, 29))
        for bad in ("31 April", "30 Feb", "13/13", "tomorrow", "14 March 2001"):
            with self.assertRaises(UsageError, msg=bad):
                b.parse_date(bad)

    def test_leap_day_is_celebrated_on_the_28th_in_other_years(self):
        leap = {"month": 2, "day": 29}
        self.assertTrue(b.is_today(leap, dt.date(2027, 2, 28)))
        self.assertFalse(b.is_today(leap, dt.date(2028, 2, 28)))
        self.assertTrue(b.is_today(leap, dt.date(2028, 2, 29)))


class CelebrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cog = b.Birthdays(NS(get_guild=lambda _g: None), root=Path(self.tmp.name))

    async def test_announces_todays_birthdays_and_rotates_the_role(self):
        today = dt.date(2026, 12, 11)
        role = self.role()
        alice = NS(id=1, bot=False, mention="<@1>", roles=[], add_roles=AsyncMock(), remove_roles=AsyncMock())
        yesterday = NS(id=2, bot=False, mention="<@2>", roles=[role], add_roles=AsyncMock(), remove_roles=AsyncMock())
        channel = NS(send=AsyncMock(), permissions_for=lambda _m: NS(send_messages=True))
        guild = self.guild([alice, yesterday], role, channel)
        self.cog.store.put("1", {"month": 12, "day": 11})
        self.cog.store.put("2", {"month": 12, "day": 10})
        self.cog.store.put("guild:10", {"channel": 20, "role": 30, "holders": [2]})
        await self.cog.celebrate(guild, self.cog.settings(10), today)
        yesterday.remove_roles.assert_awaited_once()
        alice.add_roles.assert_awaited_once()
        self.assertEqual(self.cog.settings(10)["holders"], [1])
        text = channel.send.await_args.args[0]
        self.assertIn("<@1>", text)
        self.assertNotIn("<@2>", text)
        self.assertEqual(channel.send.await_args.kwargs["allowed_mentions"].users, [alice])

    @staticmethod
    def role(**perms):
        role = MagicMock(id=30, position=2, managed=False, permissions=discord.Permissions(**perms))
        role.name = "Birthday"
        role.__lt__ = lambda self_, other: True
        return role

    @staticmethod
    def guild(members, role, channel=None):
        me = NS(guild_permissions=NS(manage_roles=True), top_role=NS(position=10))
        return NS(id=10, me=me, members=members, get_role=lambda _r: role, default_role=object(),
                  get_member={m.id: m for m in members}.get, get_channel=lambda _c: channel)

    async def test_role_that_became_powerful_is_not_given(self):
        role = self.role(ban_members=True)
        alice = NS(id=1, bot=False, mention="<@1>", roles=[], add_roles=AsyncMock(), remove_roles=AsyncMock())
        self.cog.store.put("1", {"month": 12, "day": 11})
        self.cog.store.put("guild:10", {"role": 30})
        await self.cog.celebrate(self.guild([alice], role), self.cog.settings(10), dt.date(2026, 12, 11))
        alice.add_roles.assert_not_awaited()

    async def test_role_the_member_already_had_is_not_taken_away_later(self):
        role = self.role()
        alice = NS(id=1, bot=False, mention="<@1>", roles=[role], add_roles=AsyncMock(), remove_roles=AsyncMock())
        self.cog.store.put("1", {"month": 12, "day": 11})
        self.cog.store.put("guild:10", {"role": 30})
        await self.cog.celebrate(self.guild([alice], role), self.cog.settings(10), dt.date(2026, 12, 11))
        alice.add_roles.assert_not_awaited()
        self.assertEqual(self.cog.settings(10)["holders"], [])

    async def test_setup_refuses_roles_with_moderation_permissions(self):
        from unittest.mock import patch

        role = self.role(kick_members=True)
        member = NS(id=5, top_role=NS(position=9), guild_permissions=NS(manage_guild=True))
        guild = self.guild([], role)
        guild.owner_id = 1
        guild.fetch_member = AsyncMock(return_value=member)
        ctx = NS(guild=guild, author=member, send=AsyncMock())
        with patch.object(b.RoleReference, "convert", AsyncMock(return_value=role)):
            with self.assertRaisesRegex(UsageError, "powerful"):
                await b.Birthdays.set_role.callback(self.cog, ctx, role="Birthday")
        ctx.send.assert_not_awaited()

    async def test_old_role_comes_off_after_the_role_is_turned_off(self):
        old = MagicMock(id=31)
        old.__lt__ = lambda self_, other: True
        holder = NS(id=2, bot=False, mention="<@2>", roles=[old], add_roles=AsyncMock(), remove_roles=AsyncMock())
        me = NS(guild_permissions=NS(manage_roles=True), top_role=object())
        guild = NS(id=10, me=me, members=[holder], get_role=lambda r: old if r == 31 else None,
                   get_member={2: holder}.get, get_channel=lambda _c: None)
        self.cog.store.put("guild:10", {"role": None, "holders": [2], "holder_role": 31})
        await self.cog.celebrate(guild, self.cog.settings(10), dt.date(2026, 12, 11))
        holder.remove_roles.assert_awaited_once_with(old, reason="Birthday is over")

    async def test_failed_role_removal_survives_restarting_the_cog(self):
        role = self.role()
        error = discord.HTTPException(NS(status=500, reason="temporary"), "temporary")
        holder = NS(id=2, bot=False, roles=[role], remove_roles=AsyncMock(side_effect=[error, None]))
        guild = self.guild([holder], role)
        self.cog.store.put("guild:10", {"holders": [2], "holder_role": 30})
        with patch.object(b, "time", return_value=1000):
            await self.cog.celebrate(guild, self.cog.settings(10), dt.date(2026, 12, 12))
        recovered = b.Birthdays(self.cog.bot, root=Path(self.tmp.name))
        pending = recovered.settings(10)["pending_removals"]
        self.assertEqual(pending["2:30"]["attempts"], 1)
        with patch.object(b, "time", return_value=1600):
            await recovered.remove_due_roles(guild, dict(pending))
        self.assertEqual(holder.remove_roles.await_count, 2)
        self.assertFalse(recovered.settings(10)["pending_removals"])

    async def test_failed_daily_run_is_not_marked_done(self):
        self.cog.bot.get_guild = lambda _: NS(id=10)
        self.cog.store.put("guild:10", {"channel": 20})
        with patch.object(self.cog, "celebrate", AsyncMock(side_effect=RuntimeError)), self.assertLogs(b.log):
            await self.cog.daily()
        self.assertNotIn("done", self.cog.settings(10))

    def test_profile_deletion_removes_the_birthday(self):
        import inspect
        from community import privacy

        self.assertIn("birthdays.json", inspect.getsource(privacy.erase_profile))
        self.assertIn("birthdays.json", inspect.getsource(privacy.profile_summary))
