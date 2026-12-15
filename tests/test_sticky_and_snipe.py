"""Sticky messages and the snipe cache."""
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

import bot
import bot as botmod
from tests.fixtures import TempFolderCase, context


class StickyAndSnipeTests(TempFolderCase):
    async def test_sticky_uses_id_and_ignores_identical_content(self):
        channel = NS(id=200, send=AsyncMock(return_value=NS(id=12)))
        msg = NS(id=10, channel=channel, author=NS(bot=True))
        sticky = {"message": "text", "message_id": 11, "guild_id": 100}
        with (
            patch.dict(botmod.sticky_service.records, {200: sticky}, clear=True),
            patch.object(botmod.sticky_service, "save", new_callable=AsyncMock) as save,
        ):
            await botmod.on_message_delete(msg)
            channel.send.assert_not_awaited()
            msg.id = 11
            await botmod.on_message_delete(msg)
            save.assert_awaited_once_with(
                100, 200, {"message": "text", "message_id": 12}
            )

    async def test_disabled_snipe_does_not_cache(self):
        ctx = context()
        msg = NS(
            id=2,
            channel=ctx.channel,
            author=NS(bot=False),
            guild=ctx.guild,
            content="private",
        )
        with (
            patch.dict(botmod.snipe_disabled, {"100": True}, clear=True),
            patch.dict(botmod.sniped_messages, {}, clear=True),
        ):
            await botmod.on_message_delete(msg)
            self.assertEqual(botmod.sniped_messages, {})

    async def test_expired_snipe_is_removed(self):
        ctx = context()
        with patch.dict(
            botmod.sniped_messages,
            {200: {"time": botmod.discord.utils.utcnow() - timedelta(hours=2)}},
            clear=True,
        ):
            await botmod.snipe.callback(ctx)
            self.assertNotIn(200, botmod.sniped_messages)

    async def test_old_snipes_are_removed_without_waiting_for_another_deletion(self):
        now = discord.utils.utcnow()
        with patch.dict(
            bot.sniped_messages,
            {1: {"time": now - timedelta(hours=2)}, 2: {"time": now}},
            clear=True,
        ):
            with patch.object(bot, "snipe_blocked", return_value=False):
                await bot.expire_snipes.coro()
            self.assertEqual(set(bot.sniped_messages), {2})
