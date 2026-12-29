import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

import bot as actualic
from core.permissions import no_waiting


class OwnerWaitingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        @commands.command()
        @commands.cooldown(1, 60, commands.BucketType.user)
        async def slow(ctx):
            pass

        self.command = slow

    async def attempt(self, user):
        ctx = NS(command=self.command, bot=actualic.bot, author=NS(id=user), message=NS(
            author=NS(id=user), created_at=discord.utils.utcnow(), edited_at=None))
        self.assertTrue(await actualic.owner_never_waits(ctx))
        self.command._prepare_cooldowns(ctx)

    async def test_only_the_owner_can_repeat_a_command_at_once(self):
        with patch.object(actualic.bot, "is_owner", AsyncMock(side_effect=lambda user: user.id == 1)):
            for _ in range(5):
                await self.attempt(1)
            await self.attempt(2)
            with self.assertRaises(commands.CommandOnCooldown):
                await self.attempt(2)

    async def test_someone_else_keeps_waiting_after_the_owner_runs_it(self):
        with patch.object(actualic.bot, "is_owner", AsyncMock(side_effect=lambda user: user.id == 1)):
            await self.attempt(2)
            await self.attempt(1)
            with self.assertRaises(commands.CommandOnCooldown):
                await self.attempt(2)

    async def test_commands_without_a_cooldown_never_ask_who_the_owner_is(self):
        with patch.object(actualic.bot, "is_owner", AsyncMock()) as asked:
            await actualic.owner_never_waits(NS(command=NS(cooldown=None), bot=actualic.bot, author=NS(id=1)))
        asked.assert_not_awaited()

    async def test_waiting_still_applies_when_discord_does_not_answer(self):
        broken = NS(is_owner=AsyncMock(side_effect=discord.HTTPException(Mock(status=500), "x")))
        self.assertFalse(await no_waiting(broken, NS(id=1)))

    def test_the_check_runs_for_every_command(self):
        self.assertIn(actualic.owner_never_waits, actualic.bot._checks)


if __name__ == "__main__":
    unittest.main()
