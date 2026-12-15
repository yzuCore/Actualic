"""Ban, kick, mute, warn, unban, purge and nuke commands."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

import bot as botmod
from core.command_ui import UsageError
from moderation import commands as mod_commands
from tests.fixtures import context


class TargetCheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_cannot_act_on_yourself_the_owner_or_equal_and_higher_roles(self):
        ctx = context()
        for uid, role in [(1, 1), (99, 1), (3, 1), (4, 10), (4, 30)]:
            self.assertFalse(await botmod.check_target(ctx, NS(id=uid, top_role=role)))
        self.assertTrue(await botmod.check_target(ctx, NS(id=4, top_role=2)))

    async def test_owner_may_moderate_lower_bot_role(self):
        ctx = context()
        ctx.author.id = 99
        self.assertTrue(await botmod.check_target(ctx, NS(id=4, top_role=15)))
        self.assertFalse(await botmod.check_target(ctx, NS(id=4, top_role=20)))


class MuteAndWarnTests(unittest.IsolatedAsyncioTestCase):
    async def test_mute_invalid_durations_do_not_act(self):
        ctx = context()
        member = NS(id=4, top_role=2, timeout=AsyncMock())
        for duration in [
            None,
            "0s",
            "29d",
            "1hgarbage",
            "99999999999999999999999999999999999999999999999999d",
        ]:
            await botmod.mute.callback(ctx, member, duration)
        member.timeout.assert_not_awaited()

    async def test_mute_valid_duration_and_logging(self):
        ctx = context()
        member = NS(id=4, top_role=2, mention="<@4>", timeout=AsyncMock())
        with (
            patch.object(mod_commands, "confirm_intent", return_value=(1, None)) as add,
            patch.object(mod_commands, "prepare_intent", return_value=None) as prepare,
        ):
            await botmod.mute.callback(ctx, member, "1h30m")
            member.timeout.assert_awaited_once()
            self.assertEqual(prepare.call_args.kwargs["guild_id"], 100)

    async def test_warn_logs_correct_server(self):
        ctx = context()
        member = NS(id=4, top_role=2, mention="<@4>")
        with patch.object(mod_commands, "record_action", return_value=(1, None)) as record:
            await botmod.warn.callback(ctx, member)
        self.assertEqual(record.call_args.kwargs["guild_id"], 100)
        self.assertEqual(record.call_args.kwargs["counters"], ("warns",))

    async def test_mw_requires_timeout_permission(self):
        ctx = context()
        ctx.author.guild_permissions.moderate_members = False
        member = NS(id=4, top_role=2, timeout=AsyncMock())
        await botmod.mw.callback(ctx, member, "low")
        member.timeout.assert_not_awaited()


class UnbanTests(unittest.IsolatedAsyncioTestCase):
    async def test_unban_only_works_in_a_server(self):
        with self.assertRaises(commands.NoPrivateMessage):
            await botmod.guild_context(NS(guild=None, command=botmod.unban))

    async def test_unban_fetches_exact_user_without_first_page_limit(self):
        ctx = context()
        user = NS(id=5000)
        ctx.guild.fetch_ban = AsyncMock(return_value=NS(user=user))
        ctx.guild.unban = AsyncMock()
        ctx.guild.bans = Mock(
            side_effect=AssertionError("Must not scan a limited ban page")
        )
        await botmod.unban.callback(ctx, 5000)
        ctx.guild.fetch_ban.assert_awaited_once()
        self.assertEqual(ctx.guild.fetch_ban.call_args.args[0].id, 5000)
        ctx.guild.unban.assert_awaited_once_with(user)

    async def test_unban_missing_user_is_not_an_unexpected_failure(self):
        ctx = context()
        ctx.guild.unban = AsyncMock()
        ctx.guild.fetch_ban = AsyncMock(
            side_effect=discord.NotFound(
                NS(status=404, reason="Not Found"),
                {"code": 10026, "message": "Unknown Ban"},
            )
        )
        with self.assertRaisesRegex(UsageError, "isn't banned"):
            await botmod.unban.callback(ctx, 5000)
        ctx.guild.unban.assert_not_awaited()


class PurgeAndNukeTests(unittest.IsolatedAsyncioTestCase):
    async def test_purge_refuses_more_than_one_thousand_messages(self):
        ctx = context()
        ctx.channel.purge = AsyncMock()
        with self.assertRaises(botmod.UsageError):
            await botmod.purge.callback(ctx, 1001)
        ctx.channel.purge.assert_not_awaited()

    async def test_purge_counts_only_messages_before_invocation(self):
        ctx = context()
        ctx.message = object()
        ctx.channel.purge = AsyncMock(return_value=[object(), object()])
        await botmod.purge.callback(ctx, 2)
        ctx.channel.purge.assert_awaited_once_with(limit=2, before=ctx.message)
        self.assertIn("Deleted 2", ctx.send.await_args.kwargs["embed"].description)

    async def test_nuke_confirmation_consumed_before_action(self):
        ctx = context()
        ctx.author.display_name = "Owner"
        ctx.channel.mention = "<#200>"
        ctx.channel.clone = AsyncMock()
        ctx.channel.delete = AsyncMock()

        async def capture(**kwargs):
            view = kwargs.get("view")
            if view:
                self.assertIn("permanently delete its message history", kwargs["embed"].description)
                self.assertIn(ctx.channel.mention, kwargs["embed"].description)
                i = NS(
                    user=ctx.author,
                    response=NS(edit_message=AsyncMock(), send_message=AsyncMock()),
                    followup=NS(send=AsyncMock()),
                )
                with patch.object(botmod.discord, "TextChannel", type(ctx.channel)):
                    ctx.channel.permissions_for = lambda _: NS(manage_channels=True)
                    ctx.channel.position = 0
                    ctx.channel.name = "general"
                    clone = NS(edit=AsyncMock(), send=AsyncMock())
                    ctx.channel.clone.return_value = clone
                    await view.children[0].callback(i)
                    await view.children[0].callback(i)
            return NS(edit=AsyncMock())

        ctx.send = AsyncMock(side_effect=capture)
        await botmod.nuke.callback(ctx)
        ctx.channel.clone.assert_awaited_once()
        ctx.channel.delete.assert_awaited_once()
