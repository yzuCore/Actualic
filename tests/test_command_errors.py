"""What people see when a command goes wrong."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord import app_commands
from discord.ext import commands

import bot as botmod
from core.command_input import ServiceError, send_command_error, send_slash_error
from tests.fixtures import context, shown
from utilities import service_commands


class CommandErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_error_is_not_sent_twice(self):
        ctx = context()
        ctx.command = botmod.unban
        error = commands.BadArgument("fixture")
        await botmod.unban_error(ctx, error)
        await botmod.on_command_error(ctx, error)
        self.assertEqual(ctx.send.await_count, 1)

    async def test_unknown_user_id_has_specific_guidance(self):
        ctx = context()
        ctx.command = botmod.ban
        for discord_code, text in (
            (10013, "Copy the user’s ID again or use a mention"),
            (10003, "It was deleted, or Actualic can’t see it any more"),
        ):
            with self.subTest(discord_code=discord_code):
                ctx.send.reset_mock()
                error = discord.NotFound(NS(status=404, reason="Not Found"), {"code": discord_code})
                await botmod.ban_error(ctx, commands.CommandInvokeError(error))
                reply = shown(ctx.send)
                self.assertNotIn("ACT-", reply)
                self.assertIn(text, reply)

    async def test_unknown_user_id_in_slash_response_stays_private(self):
        from core.command_input import send_slash_error

        send = AsyncMock()
        interaction = NS(response=NS(is_done=lambda: False, send_message=send))
        await send_slash_error(
            interaction, discord.NotFound(NS(status=404, reason="Not Found"), {"code": 10013})
        )
        self.assertTrue(send.await_args.kwargs["ephemeral"])
        self.assertNotIn("ACT-", shown(send))
        self.assertIn("Copy the user’s ID", shown(send))

    async def test_cooldown_has_retry_guidance(self):
        ctx = context()
        ctx.command = botmod.bot.get_command("fm")
        await botmod.on_command_error(
            ctx,
            commands.CommandOnCooldown(
                commands.Cooldown(1, 5), 3.5, commands.BucketType.user
            ),
        )
        self.assertIn("Try again in 4 seconds.", shown(ctx.send))
        ctx.send.reset_mock()
        await botmod.on_command_error(
            ctx,
            commands.CommandOnCooldown(
                commands.Cooldown(1, 5), 0.2, commands.BucketType.user
            ),
        )
        self.assertIn("Try again in 1 second.", shown(ctx.send))

    async def test_concurrency_has_busy_guidance(self):
        ctx = context()
        ctx.command = service_commands.newyear
        await botmod.on_command_error(
            ctx, commands.MaxConcurrencyReached(1, commands.BucketType.channel)
        )
        self.assertIn("running", shown(ctx.send).lower())

    async def test_bot_permission_error_is_actionable(self):
        for handler in (
            botmod.ban_error,
            botmod.kick_error,
            botmod.mute_error,
            botmod.unmute_error,
            botmod.unban_error,
        ):
            ctx = context()
            await handler(ctx, commands.BotMissingPermissions(["ban_members"]))
            self.assertIn("Ban Members", ctx.send.call_args.kwargs["embed"].description)

    async def test_playback_service_error_has_no_usage_hint(self):
        ctx = NS(command=NS(name="play"), send=AsyncMock())
        await send_command_error(ctx, ServiceError("SoundCloud declined this recording."))
        result = shown(ctx.send)
        self.assertIn("ACT-MUSIC-01", result)
        self.assertNotIn("For example", result)

    async def test_unexpected_failures_log_the_command_name_only(self):
        ctx = NS(command=NS(name="fm", qualified_name="fm np"), message=NS(content="?fm np secret-input"),
                 send=AsyncMock())
        with self.assertLogs("core.command_input", "WARNING") as logged:
            await send_command_error(ctx, KeyError("secret-input"))
        from core.diagnostic_events import parse_event
        from management.monitor import SafeEvents

        record = logged.records[0]
        event = parse_event(record.getMessage())
        self.assertEqual((event["operation"], event["stage"], event["exception"], event["severity"], event["outcome"]),
                         ("fm", "execute", "KeyError", "ERROR", "unconfirmed"))
        self.assertNotIn("secret-input", SafeEvents().format(record))
        self.assertIn("ACT-LISTEN-03", shown(ctx.send))
        self.assertIn(event["reference"], shown(ctx.send))

    async def test_permission_replies_have_no_code_and_slash_ones_stay_private(self):
        ctx = NS(command=None, send=AsyncMock())
        await send_command_error(ctx, commands.BotMissingPermissions(["manage_roles"]))
        self.assertIn("Actualic can’t do that here without **Manage Roles**", shown(ctx.send))
        self.assertNotIn("ACT-", shown(ctx.send))
        response = NS(is_done=lambda: False, send_message=AsyncMock())
        await send_slash_error(NS(response=response), app_commands.MissingPermissions(["manage_roles"]))
        self.assertIn("You need **Manage Roles**", shown(response.send_message))
        self.assertNotIn("ACT-", shown(response.send_message))
        self.assertTrue(response.send_message.call_args.kwargs["ephemeral"])

    async def test_invoke_no_longer_waits_for_typing(self):
        from bot import ActualicBot
        ctx = NS(command=NS(name="fixture"), typing=AsyncMock())
        async with ActualicBot(command_prefix="?", intents=discord.Intents.none()) as bot:
            bot.feature_state = NS(maintenance_check=AsyncMock(return_value=True))
            with patch.object(commands.Bot, "invoke", new_callable=AsyncMock) as invoke:
                await bot.invoke(ctx)
                invoke.assert_awaited_once_with(ctx)
                ctx.typing.assert_not_awaited()
