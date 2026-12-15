"""Who may be punished, and which protected members are refused."""
import unittest
from types import SimpleNamespace as NS

import discord

from core.command_ui import UsageError
from moderation.authorization import check_protected_member, check_timeout_target


class AuthorizationTests(unittest.IsolatedAsyncioTestCase):
    def test_protected_member_policy_does_not_grant_permissions(self):
        protection = NS(config=lambda _: {"protected_members": [9]})
        ctx = NS(bot=NS(protection=protection), guild=NS(id=3, owner_id=1), author=NS(id=2))
        with self.assertRaises(UsageError):
            check_protected_member(ctx, 9)
        check_protected_member(ctx, 10)
        ctx.author = NS(id=1)
        check_protected_member(ctx, 9)

    def test_timeout_accepts_bot_targets_without_administrator(self):
        check_timeout_target(NS(bot=True, guild_permissions=discord.Permissions.none()))
        with self.assertRaisesRegex(UsageError, "Administrator"):
            check_timeout_target(
                NS(bot=True, guild_permissions=discord.Permissions(administrator=True))
            )
