import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord

from community import confessions as c
from core.command_ui import UsageError


class ConfessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.posted = NS(id=900, create_thread=AsyncMock())
        perms = NS(send_messages=True, embed_links=True, create_public_threads=True)
        self.channel = NS(id=20, category_id=None, send=AsyncMock(return_value=self.posted),
                          permissions_for=lambda _m: perms, get_partial_message=lambda _m: NS(delete=AsyncMock()))
        self.guild = NS(id=10, me=NS(), owner_id=99, get_channel=lambda cid: self.channel if cid == 20 else None)
        self.badwords = None
        self.bot = NS(get_cog=lambda name: self.badwords, add_view=MagicMock(), is_owner=AsyncMock(return_value=False))
        self.cog = c.Confessions(self.bot, root=Path(self.tmp.name))
        self.cog.store.put("guild:10", {"channel": 20})

    def interaction(self, uid=1):
        return NS(guild=self.guild, guild_id=10, user=NS(id=uid, mention=f"<@{uid}>"),
                  response=NS(send_message=AsyncMock(), defer=AsyncMock()), followup=NS(send=AsyncMock()))

    async def test_posts_numbered_anonymous_card_without_pings(self):
        first = self.interaction(1)
        await self.cog.submit(first, "I like pineapple on pizza @everyone")
        second = self.interaction(2)
        await self.cog.submit(second, "Me too")
        embeds = [call.kwargs["embed"] for call in self.channel.send.await_args_list]
        self.assertEqual([e.title for e in embeds], ["Confession #1", "Confession #2"])
        self.assertNotIn("<@1>", str(embeds[0].to_dict()))
        mentions = self.channel.send.await_args.kwargs["allowed_mentions"]
        self.assertFalse(mentions.everyone)
        self.assertIn("#2", second.followup.send.await_args.args[0])

    async def test_cooldown_and_off_switch(self):
        await self.cog.submit(self.interaction(1), "first")
        again = self.interaction(1)
        await self.cog.submit(again, "second")
        self.assertIn("again in", again.response.send_message.await_args.args[0])
        self.cog.store.put("guild:10", {"channel": None})
        off = self.interaction(3)
        await self.cog.submit(off, "hello")
        self.assertIn("off", off.response.send_message.await_args.args[0])

    async def test_the_bots_owner_can_confess_again_straight_away(self):
        self.bot.is_owner.side_effect = lambda user: user.id == 1
        for uid, posts in ((1, 1), (1, 2), (2, 3), (2, 3)):
            await self.cog.submit(self.interaction(uid), "hello")
            self.assertEqual(self.channel.send.await_count, posts)

    async def test_first_confession_works_on_a_freshly_started_machine(self):
        with unittest.mock.patch.object(c.time, "monotonic", return_value=12.0):
            first = self.interaction(1)
            await self.cog.submit(first, "hello")
            self.channel.send.assert_awaited_once()
            again = self.interaction(1)
            await self.cog.submit(again, "again")
            self.assertIn("again in", again.response.send_message.await_args.args[0])

    async def test_confession_with_a_blocked_word_is_not_posted(self):
        self.badwords = NS(config=lambda _g: {"enabled": True, "normal": {"words": ["banana"]}})
        attempt = self.interaction(1)
        await self.cog.submit(attempt, "BANANA time")
        self.assertIn("doesn't allow", attempt.response.send_message.await_args.args[0])
        self.channel.send.assert_not_awaited()

    async def test_block_by_number_never_reveals_and_unblock_works(self):
        await self.cog.submit(self.interaction(7), "secret")
        ctx = NS(guild=NS(id=10, owner_id=99, fetch_member=AsyncMock(return_value=NS(
            id=5, guild_permissions=NS(manage_guild=True)))), author=NS(id=5), send=AsyncMock())
        await c.Confessions.block.callback(self.cog, ctx, "#1", "7")
        reply = ctx.send.await_args.args[0]
        self.assertNotIn("7>", reply)
        self.assertTrue(c.blocked(self.cog.settings(10), 7))
        blocked = self.interaction(7)
        self.cog.recent.clear()
        await self.cog.submit(blocked, "again")
        self.assertIn("can't send", blocked.response.send_message.await_args.args[0])
        await c.Confessions.unblock.callback(self.cog, ctx, "1")
        self.assertFalse(c.blocked(self.cog.settings(10), 7))

    async def test_delete_only_claims_success_when_the_message_is_gone(self):
        ctx = NS(guild=NS(id=10, owner_id=99, get_channel=self.guild.get_channel, fetch_member=AsyncMock(return_value=NS(
            id=5, guild_permissions=NS(manage_guild=True)))), author=NS(id=5), send=AsyncMock())
        self.channel.mention = "<#20>"
        await self.cog.submit(self.interaction(7), "secret")
        reply = NS(status=403, reason="no")
        delete = AsyncMock(side_effect=discord.Forbidden(reply, "no"))
        self.channel.get_partial_message = lambda _m: NS(delete=delete)
        with self.assertRaisesRegex(UsageError, "wouldn't let"):
            await c.Confessions.delete.callback(self.cog, ctx, "1")
        self.assertFalse(self.cog.store.data["entry:10:1"].get("deleted"))
        ctx.send.assert_not_awaited()
        delete.side_effect = discord.NotFound(reply, "gone")
        await c.Confessions.delete.callback(self.cog, ctx, "1")
        self.assertTrue(self.cog.store.data["entry:10:1"]["deleted"])

    async def test_a_busy_database_does_not_stop_authors_being_forgotten_later(self):
        with unittest.mock.patch.object(self.cog, "forget_old_authors", side_effect=OSError), self.assertLogs(c.log, "WARNING"):
            await self.cog.expire_authors.coro(self.cog)

    async def test_staff_need_manage_server(self):
        ctx = NS(guild=NS(id=10, owner_id=99, fetch_member=AsyncMock(return_value=NS(
            id=5, guild_permissions=NS(manage_guild=False)))), author=NS(id=5), send=AsyncMock())
        from discord.ext import commands
        with self.assertRaises(commands.MissingPermissions):
            await c.Confessions.block.callback(self.cog, ctx, "1", "7")

    async def test_confession_author_is_forgotten_after_the_retention_period(self):
        await self.cog.submit(self.interaction(7), "old one")
        self.cog.forget_old_authors(now=time.time() + (c.AUTHOR_DAYS + 1) * 86400)
        self.assertIsNone(self.cog.store.data["entry:10:1"]["author"])
        ctx = NS(guild=NS(id=10, owner_id=5, fetch_member=AsyncMock(return_value=NS(
            id=5, guild_permissions=NS(manage_guild=False)))), author=NS(id=5), send=AsyncMock())
        with self.assertRaises(UsageError):
            await c.Confessions.block.callback(self.cog, ctx, "1", "forever")

    async def test_author_links_expire_on_a_timer_not_only_at_startup(self):
        self.assertEqual(self.cog.expire_authors.hours, 1)

    def test_profile_deletion_unlinks_authors(self):
        from community.privacy import erase_profile
        from database.storage import update_record

        from database.storage import _connection

        root = Path(self.tmp.name)
        with _connection(root) as db:
            db.execute("CREATE TABLE activity(guild INTEGER, member INTEGER, last INTEGER)")
        update_record(root / "confessions.json", "entry:10:1", lambda _: {"author": 7, "created": 1})
        update_record(root / "confessions.json", "entry:10:2", lambda _: {"author": 8, "created": 1})
        erase_profile(root, 7)
        with _connection(root) as db:
            rows = dict(db.execute("SELECT record_key, json_extract(value, '$.author') FROM state "
                                   "WHERE collection='confessions.json' AND record_key LIKE 'entry:%'"))
        self.assertEqual(rows, {"entry:10:1": None, "entry:10:2": 8})
