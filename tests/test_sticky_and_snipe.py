import asyncio
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

import bot
import bot as botmod
from community.privacy import can_snipe
from moderation import sticky as sticky_module
from tests.fixtures import CommunityCase, TempFolderCase, context


class StickyMoveTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.sticky = sticky_module.install(self.bot)
        self.bot._connection.user = NS(id=1, bot=True)
        self.posted = self.bot.extra_events["on_message"][-1]
        self.calls = []
        self.channel = Mock(spec=discord.TextChannel, id=50, last_message_id=20)
        self.channel.guild = NS(id=self.guild.id, me=None)
        self.channel.permissions_for.return_value = NS(view_channel=True, send_messages=True)
        self.channel.send = AsyncMock(side_effect=self.sent)
        self.channel.get_partial_message = lambda number: NS(
            delete=AsyncMock(side_effect=lambda: self.calls.append(("delete", number))))
        self.sticky.records[50] = {"message": "Rules", "message_id": 10, "guild_id": self.guild.id}
        for name, value in (("QUIET", 0.02), ("LONGEST", 0.2)):
            patcher = patch.object(sticky_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def sent(self, *args, **kwargs):
        self.calls.append(("send", kwargs["silent"]))
        self.channel.last_message_id = 100 + len(self.calls)
        return NS(id=self.channel.last_message_id)

    async def say(self, number, author=None, content="hi"):
        self.channel.last_message_id = number
        await self.posted(NS(id=number, channel=self.channel, author=author or NS(id=5, bot=False), content=content))

    async def settled(self):
        while self.sticky.tasks:
            await asyncio.gather(*self.sticky.tasks)
            await asyncio.sleep(0)

    async def test_a_burst_moves_it_once_and_posts_before_deleting(self):
        for number in (20, 21, 22):
            await self.say(number)
        await self.settled()
        self.assertEqual(self.calls, [("send", True), ("delete", 10)])
        self.assertEqual(self.sticky.records[50]["message_id"], 101)
        self.assertIn(10, self.sticky.removed)

    async def test_its_own_new_copy_never_moves_it_again(self):
        await self.say(20)
        await self.settled()
        await self.posted(NS(id=101, channel=self.channel, author=self.bot.user, content="Rules"))
        self.assertFalse(self.sticky.tasks)
        self.sticky.records[50]["message_id"] = 10
        await self.posted(NS(id=101, channel=self.channel, author=self.bot.user, content="Rules"))
        self.sticky.records[50]["message_id"] = 101
        await self.settled()
        self.assertEqual(len(self.calls), 2)

    async def test_other_bots_are_ignored_but_actualics_replies_count(self):
        await self.say(20, NS(id=2, bot=True))
        self.assertFalse(self.sticky.tasks)
        await self.say(21, self.bot.user, "guise:AAAA")
        self.assertFalse(self.sticky.tasks)
        await self.say(21, self.bot.user)
        await self.settled()
        self.assertEqual(self.calls[0], ("send", True))

    async def test_a_busy_channel_still_moves_it(self):
        with patch.object(sticky_module, "LONGEST", 0.05):
            for number in range(20, 40):
                await self.say(number)
                await asyncio.sleep(0.01)
            self.assertIn(("send", True), self.calls)
            await self.settled()

    async def test_a_failed_save_or_send_keeps_the_old_copy(self):
        await self.say(20)
        with patch.object(self.sticky, "save", AsyncMock(side_effect=OSError)), self.assertLogs("moderation.sticky"):
            await self.settled()
        self.assertEqual(self.calls, [("send", True), ("delete", 101)])
        self.assertEqual(self.sticky.records[50]["message_id"], 10)

    async def test_a_purge_that_takes_the_sticky_puts_it_back(self):
        purged = self.bot.extra_events["on_raw_bulk_message_delete"][-1]
        self.bot.get_channel = lambda number: self.channel if number == 50 else None
        await purged(NS(channel_id=50, message_ids={7, 8}))
        self.assertEqual(self.calls, [])
        await purged(NS(channel_id=50, message_ids={9, 10}))
        self.assertEqual(self.calls, [("send", True)])
        self.assertEqual(self.sticky.records[50]["message_id"], 101)

    async def test_a_refused_repost_after_a_purge_is_only_logged(self):
        purged = self.bot.extra_events["on_raw_bulk_message_delete"][-1]
        self.bot.get_channel = lambda number: self.channel
        self.channel.send.side_effect = discord.Forbidden(NS(status=403, reason="no"), "no")
        with self.assertLogs("moderation.sticky", "WARNING"):
            await purged(NS(channel_id=50, message_ids={10}))

    async def test_nothing_happens_without_permission_or_after_it_is_cleared(self):
        self.channel.permissions_for.return_value.send_messages = False
        await self.say(20)
        await self.settled()
        self.channel.permissions_for.return_value.send_messages = True
        await self.say(21)
        await self.sticky.clear(self.channel)
        await self.settled()
        self.assertEqual(self.calls, [("delete", 10)])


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
            await botmod.bot.snipes.start(2)
        self.assertEqual(saved, {1: {"snipe_access": "mods"}})
