"""Adding and removing member roles safely."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from core.command_ui import BriefUsageError, UsageError
from moderation.member_roles import check_roles, install
from tests.fixtures import shown
from tests.support import Guild, Role


class MemberRoleTests(unittest.IsolatedAsyncioTestCase):
    async def test_administrator_role_requires_owner_and_bot_hierarchy(self):
        guild = Guild()
        owner, moderator, target = (
            guild.members[guild.owner_id], guild.members[1], guild.members[4]
        )
        chosen = Role(73, 1, admin=True)
        chosen.is_default = lambda: False
        with self.assertRaisesRegex(BriefUsageError, "server owner"):
            check_roles(guild, moderator, target, guild.me, chosen)
        check_roles(guild, owner, target, guild.me, chosen)
        chosen.position = guild.me.top_role.position
        with self.assertRaisesRegex(BriefUsageError, "Actualic’s highest role"):
            check_roles(guild, owner, target, guild.me, chosen)

    def test_owner_can_manage_own_role_below_actualic(self):
        guild = Guild()
        owner, moderator = guild.members[guild.owner_id], guild.members[1]
        chosen = Role(74, 1)
        chosen.is_default = lambda: False
        owner.top_role.position = guild.me.top_role.position + 1
        check_roles(guild, owner, owner, guild.me, chosen)
        with self.assertRaises(BriefUsageError):
            check_roles(guild, moderator, moderator, guild.me, chosen)
        chosen.position = guild.me.top_role.position + 1
        with self.assertRaisesRegex(BriefUsageError, "Actualic’s highest role"):
            check_roles(guild, owner, owner, guild.me, chosen)

    async def test_role_shorthand_confirms_then_rechecks_before_remove(self):
        guild = Guild()
        target = guild.members[4]
        target.remove_roles = AsyncMock()
        chosen = Role(72, 1, name="Events")
        chosen.is_default = lambda: False
        guild.roles.append(chosen)
        target.roles.append(chosen)
        guild.fetch_roles = AsyncMock(return_value=guild.roles)
        with tempfile.TemporaryDirectory() as directory:
            async with commands.Bot(command_prefix="?", intents=discord.Intents.none()) as bot:
                bot._connection.user = guild.me
                bot.feature_state = NS(data={})
                install(bot, Path(directory))
                command = bot.get_command("role")
                ctx = NS(guild=guild, author=guild.members[1], bot=bot, send=AsyncMock(return_value=NS(edit=AsyncMock())),
                         command=command, clean_prefix="?")
                await command.callback(ctx, target, chosen)
                target.remove_roles.assert_not_awaited()
                view = ctx.send.call_args.kwargs["view"]
                interaction = NS(guild_id=guild.id, user=ctx.author, response=AsyncMock(), followup=AsyncMock())
                with patch("moderation.member_roles.require_moderation_scope", side_effect=UsageError("Revoked")):
                    await view.remove.callback(interaction)
                target.remove_roles.assert_not_awaited()
                self.assertIn("Revoked", shown(interaction.followup.send))

    async def test_role_rechecks_hierarchy_after_journal_before_discord_mutation(self):
        guild = Guild()
        target = guild.members[4]
        target.add_roles = AsyncMock()
        role = Role(72, 1, name="Events")
        role.is_default = lambda: False
        guild.roles.append(role)
        guild.fetch_roles = AsyncMock(return_value=guild.roles)
        with tempfile.TemporaryDirectory() as directory:
            async with commands.Bot(command_prefix="?", intents=discord.Intents.none()) as bot:
                bot._connection.user = guild.me
                install(bot, Path(directory))
                ctx = NS(guild=guild, author=guild.members[1], bot=bot, send=AsyncMock())
                with patch("moderation.member_roles.prepare_intent", return_value=Path(directory) / "x.intent"), \
                     patch("moderation.member_roles.require_moderation_scope", side_effect=[None, UsageError("Revoked")]), \
                     patch("moderation.member_roles.abandon_intent") as abandon:
                    with self.assertRaisesRegex(UsageError, "Revoked"):
                        await bot.get_command("role add").callback(ctx, target, role)
                    abandon.assert_called_once()
                    target.add_roles.assert_not_awaited()
                role.permissions.manage_roles = True
                with self.assertRaisesRegex(BriefUsageError, "powerful permissions"):
                    check_roles(guild, ctx.author, target, guild.me, role)
