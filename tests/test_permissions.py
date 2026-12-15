"""One permission check for commands, buttons, forms and staff tools."""
import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord
from discord.ext import commands

from core.command_ui import RestrictedView, UsageError
from core.permissions import confirm_permission, has_permission
from moderation.authorization import has_access
from security.ops_policy import access
from security.protection_common import administrator

ROOT = Path(__file__).resolve().parent.parent
FEATURES = ("community", "core", "dashboard", "lastfm", "moderation", "security", "utilities")
DIAGNOSTICS = {"core/permissions.py", "security/permission_doctor.py"}  # These explain permissions to people.


def person(uid=4, **permissions):
    return NS(id=uid, guild=NS(id=100, owner_id=1), roles=[], guild_permissions=discord.Permissions(**permissions))


class PermissionTests(unittest.TestCase):
    def test_owner_staff_and_people_who_left_get_the_expected_answer(self):
        self.assertTrue(has_permission(person(uid=1), "administrator"))
        self.assertTrue(has_permission(person(manage_guild=True), "manage_guild"))
        self.assertFalse(has_permission(person(manage_guild=True), "administrator"))
        self.assertFalse(has_permission(None, "administrator"))
        self.assertFalse(has_permission(NS(id=4), "administrator"))  # A user in a DM has no server permissions.

    def test_every_helper_agrees_about_the_same_member(self):
        for member, expected in ((person(uid=1), True), (person(administrator=True), True), (person(), False)):
            guild = member.guild
            with self.subTest(member=member.id, expected=expected):
                self.assertIs(administrator(member), expected)
                self.assertIs(has_access(None, guild, member, "administrator", "ban"), expected)
                self.assertIs(access(guild, member, "scam", {}), expected)
                self.assertIs(asyncio.run(self.button(guild, member)), expected)

    async def button(self, guild, member):
        guild.get_member = lambda uid: member
        view = RestrictedView(NS(author=member, guild=guild), permission="administrator")
        return await view.interaction_check(NS(user=member, response=NS(send_message=AsyncMock())))

    def test_last_moment_check_uses_roles_discord_has_now(self):
        guild = NS(fetch_member=AsyncMock(return_value=person(manage_guild=True)))
        self.assertEqual(asyncio.run(confirm_permission(guild, 4, "manage_guild")).id, 4)
        guild.fetch_member.return_value = person()
        with self.assertRaises(commands.MissingPermissions) as caught:
            asyncio.run(confirm_permission(guild, 4, "manage_guild"))
        self.assertEqual(caught.exception.missing_permissions, ["manage_guild"])
        guild.fetch_member.side_effect = discord.NotFound(Mock(status=404, reason=""), "gone")
        with self.assertRaisesRegex(UsageError, "Ask someone else"):
            asyncio.run(confirm_permission(guild, 4, "manage_guild", UsageError("Ask someone else")))

    def test_features_use_the_shared_check_for_people(self):
        found = []
        for path in (path for folder in FEATURES for path in (ROOT / folder).rglob("*.py")):
            name = path.relative_to(ROOT).as_posix()
            if name in DIAGNOSTICS:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute)
                        and node.value.attr == "guild_permissions"
                        and ast.unparse(node.value.value).split(".")[-1] not in ("me", "bot_member")):
                    found.append(f"{name}:{node.lineno}")
        self.assertEqual(found, [], "Use has_permission or confirm_permission from core.permissions here.")
