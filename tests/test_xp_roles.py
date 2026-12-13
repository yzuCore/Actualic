"""XP roles: the shared levels service behind levelreward, levelrewards,
levelbackfill and the dashboard's XP roles panel. Synthetic fixtures only."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from community import levels
from community.roles import role_problems, safe_role
from community.settings import Community
from core.command_ui import UsageError
from database.storage import _connection
from tests import test_community
from tests.test_protection import Guild, Role


class XpRoleTests(unittest.IsolatedAsyncioTestCase):
    # Reuse the levels fixture without collecting CommunityTests a second time.
    setUp = test_community.CommunityTests.setUp
    level_fixture = test_community.CommunityTests.level_fixture
    pending_rewards = test_community.CommunityTests.pending_rewards

    def fixture(self, *, xp=90):
        guild, user, role, message = self.level_fixture(xp=xp)
        self.bot.get_guild = lambda gid: guild if gid == guild.id else None
        guild.unavailable = False
        role.name = "Regular"
        for item in guild.roles:
            item.guild = guild
            item.is_default = lambda item=item: item is guild.default_role
        return guild, user, role, message, self.bot.level_rewards

    async def test_eligible_role_is_saved_and_reported_ready(self):
        guild, _, role, _, service = self.fixture()
        self.assertEqual(role_problems(guild, role, self.svc), [])
        message = await service.set(guild, guild.owner_id, 5, role)
        self.assertIn("level 5", message)
        self.assertEqual(self.svc.config(guild.id)["rewards"], {"1": role.id, "5": role.id})
        rows = await service.rows(guild, guild.owner_id)
        self.assertEqual([(r["level"], r["ready"], r["problems"]) for r in rows],
                         [(1, True, []), (5, True, [])])
        choices = {c["id"]: c for c in service.choices(guild)}
        self.assertTrue(choices[str(role.id)]["ready"])
        self.assertFalse(choices[str(guild.admin.id)]["ready"])

    async def test_unsafe_and_unassignable_roles_are_refused_with_fixes(self):
        guild, _, role, _, service = self.fixture()
        role.permissions = discord.Permissions(kick_members=True)
        with self.assertRaisesRegex(UsageError, "Turn off this role's permissions \\(Kick Members\\)"):
            await service.set(guild, guild.owner_id, 2, role)
        role.permissions = discord.Permissions.none()
        position = role.position
        role.position = guild.me.top_role.position + 1
        with self.assertRaisesRegex(UsageError, "drag Actualic's role above"):
            await service.set(guild, guild.owner_id, 2, role)
        role.position = position
        guild.me.guild_permissions.manage_roles = False
        with patch.object(type(guild.me), "guild_permissions", NS(manage_roles=False)):
            self.assertIn("Give Actualic the Manage Roles permission.", role_problems(guild, role, self.svc))
        self.assertNotIn("2", self.svc.config(guild.id)["rewards"])
        # A staff role is refused even though it has no permissions.
        staff = Role(70, 5, name="Helpers")
        staff.guild = guild
        self.bot.protection.config = lambda gid: dict(exempt_roles=[], staff_roles=[70])
        problems = role_problems(guild, staff, self.svc)
        self.assertTrue(problems and "staff" in problems[0])
        self.assertFalse(safe_role(guild, staff, self.svc))
        # Range and ownership are enforced by the same service.
        with self.assertRaisesRegex(UsageError, "level from 1"):
            await service.set(guild, guild.owner_id, 0, role)
        with self.assertRaises(levels.RewardAccessError):
            await service.set(guild, 5, 2, role)

    async def test_blocked_reward_succeeds_once_the_role_is_corrected(self):
        guild, user, role, message, _ = self.fixture()
        role.permissions = discord.Permissions(administrator=True)
        with patch("community.levels.time.time", return_value=200), self.assertLogs("community.levels", "WARNING"):
            await self.bot.award_xp(message)
        user.add_roles.assert_not_awaited()
        self.assertEqual(self.pending_rewards(), [(1, 200 + levels.REWARD_BACKOFF_SECONDS)])
        # The owner fixes the role in Discord: the role update releases the
        # backoff, so the next message grants it without an hour's wait.
        role.permissions = discord.Permissions.none()
        for listener in self.bot.extra_events["on_guild_role_update"]:
            await listener(role, role)
        self.assertEqual(self.pending_rewards(), [(1, None)])
        with patch("community.levels.time.time", return_value=300):
            await self.bot.award_xp(message)
        user.add_roles.assert_awaited_once_with(role, reason="Activity level 1")
        self.assertEqual(self.pending_rewards(), [])

    async def test_blocked_reward_follows_a_replacement_role(self):
        guild, user, role, message, service = self.fixture()
        role.permissions = discord.Permissions(administrator=True)
        with patch("community.levels.time.time", return_value=200), self.assertLogs("community.levels", "WARNING"):
            await self.bot.award_xp(message)
        replacement = Role(20, 5, name="Chatter")
        replacement.guild = guild
        guild.roles.append(replacement)
        await service.set(guild, guild.owner_id, 1, replacement)
        with patch("community.levels.time.time", return_value=300):
            await self.bot.award_xp(message)
        user.add_roles.assert_awaited_once_with(replacement, reason="Activity level 1")
        self.assertEqual(self.pending_rewards(), [])

    async def test_backfill_needs_a_matching_preview_and_grants_only_previewed_members(self):
        guild, user, role, _, service = self.fixture(xp=250)
        other = guild.members[1]
        other.add_roles = AsyncMock()
        with _connection(self.root) as db:
            db.execute("INSERT INTO activity VALUES (?,?,?,100)", (guild.id, other.id, 40))  # Level 0.
        with self.assertRaisesRegex(UsageError, "no XP role"):
            await service.preview(guild, guild.owner_id, 7)
        preview = await service.preview(guild, guild.owner_id, 1)
        self.assertEqual((preview["count"], preview["sample"]), (1, [user.display_name]))
        user.add_roles.assert_not_awaited()  # A preview changes nothing.
        self.assertEqual(self.pending_rewards(), [])
        with self.assertRaisesRegex(UsageError, "Preview the backfill again"):
            await service.confirm(guild, guild.owner_id, "wrong")
        with self.assertRaises(levels.RewardAccessError):
            await service.confirm(guild, 5, preview["token"])
        # A member who reaches the level after the preview is not included.
        with _connection(self.root) as db:
            db.execute("UPDATE activity SET xp=500 WHERE member=?", (other.id,))
        with patch.object(levels, "BACKFILL_DELAY", 0):
            result = await service.confirm(guild, guild.owner_id, preview["token"])
            self.assertEqual(result["queued"], 1)
            await service.workers[guild.id]
        user.add_roles.assert_awaited_once_with(role, reason="Activity level 1")
        other.add_roles.assert_not_awaited()
        self.assertEqual(self.pending_rewards(), [])
        with self.assertRaisesRegex(UsageError, "Preview the backfill again"):
            await service.confirm(guild, guild.owner_id, preview["token"])  # Single use.

    async def test_backfill_preview_is_cancelled_by_a_mapping_change(self):
        guild, _, role, _, service = self.fixture(xp=250)
        preview = await service.preview(guild, guild.owner_id, 1)
        await service.set(guild, guild.owner_id, 1, None)
        with self.assertRaisesRegex(UsageError, "Preview the backfill again"):
            await service.confirm(guild, guild.owner_id, preview["token"])

    async def test_dashboard_uses_the_same_service_and_checks(self):
        from aiohttp import web
        from dashboard.tools import dashboard_tools

        guild, _, role, _, _ = self.fixture()
        self.bot.is_ready = lambda: True
        self.bot.feature_state = NS(data={})

        def request(method, body=None):
            async def read():
                return body
            return NS(method=method, query={"page": "xproles"}, json=read)

        response = await dashboard_tools(self.bot, request("GET"), guild, guild.owner_id, None)
        payload = json.loads(response.text)
        self.assertEqual(payload["rewards"][0]["level"], 1)
        bad = Role(30, 5, admin=True, name="Mods")
        bad.guild = guild
        guild.roles.append(bad)
        with self.assertRaises(web.HTTPBadRequest) as refused:
            await dashboard_tools(self.bot, request("POST", {"op": "set", "level": 3, "role": "30"}),
                                  guild, guild.owner_id, None)
        self.assertIn("Turn off this role's permissions", refused.exception.text)
        with self.assertRaises(web.HTTPForbidden):
            await dashboard_tools(self.bot, request("GET"), guild, 5, None)
        response = await dashboard_tools(self.bot, request("POST", {"op": "set", "level": 3, "role": str(role.id)}),
                                         guild, guild.owner_id, None)
        self.assertIn("level 3", json.loads(response.text)["message"])
        response = await dashboard_tools(self.bot, request("POST", {"op": "remove", "level": 3}),
                                         guild, guild.owner_id, None)
        self.assertNotIn("3", self.svc.config(guild.id)["rewards"])
        with self.assertRaises(web.HTTPBadRequest):
            await dashboard_tools(self.bot, request("POST", {"op": "set", "level": "3", "role": str(role.id)}),
                                  guild, guild.owner_id, None)


class RoleCheckEquivalenceTests(unittest.TestCase):
    def test_safe_role_matches_the_previous_rules(self):
        guild = Guild()
        svc = Community(Path(tempfile.mkdtemp(dir=Path(__file__).parent.parent)))
        svc.bot = NS(protection=NS(
            config=lambda gid: dict(staff_roles=[]), exemption_ids=lambda *_: set(),
            quarantine=NS(state=NS(data={})),
        ))
        role = Role(40, 5)
        role.guild = guild
        self.assertTrue(safe_role(guild, role, svc))
        self.assertFalse(safe_role(guild, None, svc))
        role.managed = True
        self.assertFalse(safe_role(guild, role, svc))
        role.managed = False
        self.assertFalse(safe_role(guild, guild.default_role, svc) if hasattr(guild.default_role, "guild") else False)
        role.guild = NS(id=1)
        self.assertFalse(safe_role(guild, role, svc))


if __name__ == "__main__":
    unittest.main()
