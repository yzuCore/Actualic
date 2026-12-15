"""Uwulock: who can be locked, what gets replaced, and what's left alone."""
from time import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord

from core.command_ui import UsageError
from database.storage import _connection
from moderation.uwulock import WEBHOOK, UwuLock, forget_guild, forget_member, load, save, why_not
from tests.fixtures import CommunityCase


def missing():
    return discord.NotFound(NS(status=404, reason="Not Found"), "gone")


class UwuLockTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.bot._connection.user = NS(id=999)
        self.cog = UwuLock(self.bot, self.root)
        self.cog.filter_wait = 0
        self.hook = NS(name=WEBHOOK, token="t", user=NS(id=999), guild_id=self.guild.id, send=AsyncMock(),
                       delete=AsyncMock())
        self.channel = Mock(spec=discord.TextChannel)
        self.channel.id = 50
        self.channel.permissions_for.return_value = discord.Permissions.all()
        self.channel.webhooks = AsyncMock(return_value=[])
        self.channel.create_webhook = AsyncMock(return_value=self.hook)
        self.cog.locked[self.guild.id, 7] = time() + 60

    def message(self, content="really lovely", **changes):
        author = NS(id=7, bot=False, display_name="Mocha", display_avatar=NS(url="https://cdn.example/a.png"))
        values = dict(guild=self.guild, author=author, channel=self.channel, content=content, webhook_id=None,
                      attachments=[], stickers=[], poll=None, type=discord.MessageType.default, delete=AsyncMock())
        return NS(**{**values, **changes})

    async def test_message_is_replaced_without_pings(self):
        message = self.message("hello @everyone")
        await self.cog.on_message(message)
        message.delete.assert_awaited_once()
        call = self.hook.send.await_args
        self.assertEqual(call.args[0], "hewwo @evewyone")
        self.assertEqual(call.kwargs["username"], "Mocha")
        self.assertEqual(call.kwargs["allowed_mentions"].to_dict(), discord.AllowedMentions.none().to_dict())
        await self.cog.on_message(self.message())
        self.channel.create_webhook.assert_awaited_once()

    async def test_pictures_commands_and_other_members_are_left_alone(self):
        other = NS(id=8, bot=False, display_name="Sam")
        for message in (self.message(attachments=[object()]), self.message(stickers=[object()]),
                        self.message("?help"), self.message(author=other), self.message("  ")):
            await self.cog.on_message(message)
            message.delete.assert_not_awaited()
        self.hook.send.assert_not_awaited()

    async def test_message_a_filter_removed_is_not_brought_back(self):
        message = self.message(delete=AsyncMock(side_effect=missing()))
        await self.cog.on_message(message)
        self.hook.send.assert_not_awaited()

    async def test_original_is_kept_when_no_webhook_can_be_made(self):
        self.channel.create_webhook.side_effect = missing()
        message = self.message()
        await self.cog.on_message(message)
        message.delete.assert_not_awaited()

    async def test_finished_or_switched_off_locks_do_nothing(self):
        self.svc.change(self.guild.id, uwulock=False)
        message = self.message()
        await self.cog.on_message(message)
        self.svc.change(self.guild.id, uwulock=True)
        self.cog.locked[self.guild.id, 7] = time() - 1
        await self.cog.on_message(message)
        message.delete.assert_not_awaited()

    async def test_release_removes_the_webhook(self):
        await self.cog.on_message(self.message())
        self.assertTrue(await self.cog.release(self.guild.id, 7))
        self.hook.delete.assert_awaited_once()
        self.assertFalse(self.cog.active(self.guild.id, 7))

    def test_rank_rules_protect_higher_staff(self):
        guild = NS(owner_id=1)
        person = lambda number, rank, bot=False: NS(id=number, top_role=rank, bot=bot)
        staff = person(2, 5)
        self.assertIsNone(why_not(guild, staff, person(3, 4)))
        self.assertIsNone(why_not(guild, person(1, 0), person(3, 9)))
        for target in (person(3, 5), person(3, 6), person(1, 1), person(4, 1, bot=True)):
            self.assertTrue(why_not(guild, staff, target))

    async def test_command_refuses_before_saving_anything(self):
        target = NS(id=3, top_role=1, bot=False, mention="<@3>", name="sam")
        ctx = NS(guild=NS(id=self.guild.id, owner_id=1, me=object()), author=NS(id=2, top_role=5), clean_prefix="?",
                 channel=self.channel, send=AsyncMock())
        for duration in ("2d", "5s", "soon"):
            with self.assertRaises(UsageError):
                await UwuLock.uwulock.callback(self.cog, ctx, target, duration)
        self.channel.permissions_for.return_value = discord.Permissions.none()
        with self.assertRaises(UsageError):
            await UwuLock.uwulock.callback(self.cog, ctx, target, "10m")
        self.assertEqual(load(self.root, 0), {})
        self.channel.permissions_for.return_value = discord.Permissions.all()
        await UwuLock.uwulock.callback(self.cog, ctx, target, "10m")
        self.assertIn((self.guild.id, 3), load(self.root, int(time())))

    def test_locks_survive_a_restart_and_can_be_forgotten(self):
        save(self.root, 1, 7, 200, 2)
        save(self.root, 1, 8, 50, 2)
        save(self.root, 2, 7, 200, 2)
        self.assertEqual(load(self.root, 100), {(1, 7): 200, (2, 7): 200})
        forget_guild(self.root, 2)
        with _connection(self.root) as db:
            forget_member(db, 7)
        self.assertEqual(load(self.root, 100), {})
