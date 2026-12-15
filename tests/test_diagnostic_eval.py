"""The owner's limited diagnostic queries."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands
from utilities.diagnostic_eval import install_diagnostics


class DiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
        self.addAsyncCleanup(self.bot.close)
        self.bot.is_owner = AsyncMock(return_value=True)
        self.bot.is_ready = Mock(return_value=True)
        install_diagnostics(self.bot)
        self.command = self.bot.get_command("eval")
        self.ctx = NS(
            guild=None,
            channel=Mock(spec=discord.DMChannel),
            author=NS(id=1),
            clean_prefix=".",
            send=AsyncMock(),
        )

    async def run_query(self, query):
        await self.command.callback(self.ctx, expression=query)
        return self.ctx.send.await_args.args[0]

    async def test_checks_owner_and_dm(self):
        check = self.command.checks[0]
        self.assertTrue(self.command.hidden)
        self.assertTrue(await check(self.ctx))
        self.bot.is_owner.return_value = False
        self.assertFalse(await check(self.ctx))
        self.bot.is_owner.return_value = True
        self.ctx.channel = Mock(spec=discord.GroupChannel)
        self.assertFalse(await check(self.ctx))
        self.ctx.channel = Mock(spec=discord.DMChannel)
        self.ctx.guild = object()
        self.assertFalse(await check(self.ctx))

    async def test_default_expiry_and_immediate_disable(self):
        self.assertIn("disabled", await self.run_query("gateway.ready"))
        with patch("utilities.diagnostic_eval.ACTIVATION_SECONDS", -1):
            await self.run_query("enable")
        self.assertIn("disabled", await self.run_query("gateway.ready"))
        self.assertIn("disabled", await self.run_query("off"))
        self.bot.is_ready.assert_not_called()

    async def test_rejects_code_and_rate_limits_but_can_disable(self):
        await self.run_query("enable")
        self.assertIn("True", await self.run_query("gateway.ready"))
        with self.assertLogs("actualic.diagnostics", level="WARNING") as audit:
            self.assertIn(
                "isn't one of the checks", await self.run_query("__import__('private_secret')")
            )
        self.assertNotIn("private_secret", str(audit.output))
        self.assertIn("Wait", await self.run_query("gateway.ready"))
        self.assertIn("disabled", await self.run_query("off"))
        self.bot.is_ready.assert_called_once()

    async def test_slow_diagnostic_query_reports_a_timeout(self):
        await self.run_query("enable")

        async def timeout(future, **kwargs):
            future.close()
            raise TimeoutError

        with patch("utilities.diagnostic_eval.asyncio.wait_for", side_effect=timeout):
            self.assertIn("timed out", await self.run_query("gateway.ready"))
