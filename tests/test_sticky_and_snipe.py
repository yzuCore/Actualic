"""Sticky messages and the snipe cache."""
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

import bot
import bot as botmod
from community.privacy import can_snipe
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
            patch.dict(botmod.bot.snipes.disabled, {"100": True}, clear=True),
            patch.dict(botmod.bot.snipes.messages, {}, clear=True),
        ):
            await botmod.on_message_delete(msg)
            self.assertEqual(botmod.bot.snipes.messages, {})

    async def test_expired_snipe_is_removed(self):
        ctx = context()
        with patch.dict(
            botmod.bot.snipes.messages,
            {200: {"time": botmod.discord.utils.utcnow() - timedelta(hours=2)}},
            clear=True,
        ):
            await botmod.bot.get_command("snipe").callback(ctx)
            self.assertNotIn(200, botmod.bot.snipes.messages)

    async def test_old_snipes_are_removed_without_waiting_for_another_deletion(self):
        now = discord.utils.utcnow()
        with patch.dict(
            bot.bot.snipes.messages,
            {1: {"time": now - timedelta(hours=2)}, 2: {"time": now}},
            clear=True,
        ):
            with patch.object(bot.bot.snipes, "blocked", return_value=False):
                await bot.bot.snipes.sweep()
            self.assertEqual(set(bot.bot.snipes.messages), {2})

    async def test_only_allowed_members_can_snipe(self):
        def member(*roles, **permissions):
            return NS(guild_permissions=discord.Permissions(**permissions), roles=[NS(id=role) for role in roles])

        plain, staff, owner = member(5), member(manage_messages=True), member(administrator=True)
        self.assertEqual([can_snipe(m, None) for m in (plain, staff, owner)], [True, True, True])
        self.assertEqual([can_snipe(m, "mods") for m in (plain, staff, owner)], [False, True, True])
        self.assertEqual([can_snipe(m, [5]) for m in (plain, staff, owner)], [True, False, True])

    async def test_snipe_starts_with_moderators_only_but_keeps_existing_access(self):
        saved = {}
        community = NS(config=lambda gid: saved.get(gid, {}),
                       change=lambda gid, **kw: saved.setdefault(gid, {}).update(kw))
        with (
            patch.dict(botmod.bot.snipes.disabled, {"2": False}, clear=True),
            patch.object(botmod.bot, "community", community),
            patch.object(botmod.bot.snipes, "write_policy", new_callable=AsyncMock),
        ):
            await botmod.bot.snipes.start(1)
            await botmod.bot.snipes.start(2)  # Already on, so everyone keeps the access they had.
        self.assertEqual(saved, {1: {"snipe_access": "mods"}})
