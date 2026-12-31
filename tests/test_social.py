import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from community import social as s
from core.command_ui import UsageError

YOUTUBE = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Example</title><author><name>Example Channel</name></author>
<entry><id>yt:video:B</id><title>Second</title><link rel="alternate" href="https://video.test/B"/></entry>
<entry><id>yt:video:A</id><title>First</title><link rel="alternate" href="https://video.test/A"/></entry>
</feed>"""


class ParsingTests(unittest.TestCase):
    def test_social_links_and_names_become_one_account_format(self):
        self.assertEqual(s.clean_account("youtube", "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv"),
                         "UCabcdefghijklmnopqrstuv")
        with self.assertRaises(UsageError):
            s.clean_account("youtube", "@SomeOne")
        self.assertEqual(s.clean_account("bluesky", "https://bsky.app/profile/Name.bsky.social"), "name.bsky.social")
        self.assertEqual(s.clean_account("reddit", "r/Aww"), "aww")
        self.assertEqual(s.clean_account("twitch", "https://twitch.tv/Streamer_1"), "streamer_1")
        for platform, bad in (("youtube", "nope"), ("bluesky", "nodot"), ("reddit", "r/a"), ("twitch", "x")):
            with self.assertRaises(UsageError):
                s.clean_account(platform, bad)
        self.assertEqual(s.platform_name("YT"), "youtube")
        with self.assertRaises(UsageError):
            s.platform_name("tiktok")

    def test_atom_feeds_parse_newest_first(self):
        name, items = s.parse_atom(YOUTUBE, youtube=True)
        self.assertEqual(name, "Example Channel")
        self.assertEqual([i[0] for i in items], ["yt:video:B", "yt:video:A"])


class PollingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.channel = NS(id=20, send=AsyncMock(), permissions_for=lambda _m: NS(send_messages=True))
        self.role = NS(id=30, mention="<@&30>")
        guild = NS(id=10, me=NS(), get_channel=lambda c: self.channel if c == 20 else None,
                   get_role=lambda r: self.role if r == 30 else None)
        self.cog = s.Social(NS(get_guild=lambda g: guild if g == 10 else None), root=Path(self.tmp.name))

    def record(self, **extra):
        record = {"guild": 10, "channel": 20, "platform": "youtube", "source": "UCx", "name": "Example",
                  "role": 30, "seen": ["yt:video:A"], "checked": 0, **extra}
        self.cog.store.put("10:youtube:ucx", record)
        return record

    async def test_only_new_items_are_posted_once_with_the_role_ping(self):
        record = self.record()
        self.cog.fetch = AsyncMock(return_value=("Example", [("yt:video:B", "Second", "https://video.test/B"),
                                                              ("yt:video:A", "First", "https://video.test/A")], "UCx"))
        await self.cog.check("10:youtube:ucx", record)
        self.assertEqual(self.channel.send.await_count, 1)
        text = self.channel.send.await_args.args[0]
        self.assertIn("<@&30>", text)
        self.assertIn("https://video.test/B", text)
        self.assertEqual(self.channel.send.await_args.kwargs["allowed_mentions"].roles, [self.role])
        await self.cog.check("10:youtube:ucx", self.cog.store.data["10:youtube:ucx"])
        self.assertEqual(self.channel.send.await_count, 1)

    async def test_posts_from_while_actualic_was_out_of_the_server_are_not_announced(self):
        key, self.cog.fetch = "10:youtube:ucx", AsyncMock(return_value=("Example", [("yt:video:B", "Second", "https://video.test/B")], "UCx"))
        self.record()
        here, self.cog.bot.get_guild = self.cog.bot.get_guild, lambda g: None
        await self.cog.poll.coro(self.cog)
        self.cog.fetch.assert_not_awaited()
        self.cog.bot.get_guild = here
        await self.cog.poll.coro(self.cog)
        self.cog.fetch.assert_awaited_once()
        self.channel.send.assert_not_awaited()
        self.assertIn("yt:video:B", self.cog.store.data[key]["seen"])
        self.assertFalse(self.cog.store.data[key]["away"])

    async def test_a_refused_post_is_retried_then_dropped(self):
        import discord
        self.record()
        self.cog.fetch = AsyncMock(return_value=("Example", [("yt:video:B", "Second", "https://video.test/B"),
                                                              ("yt:video:A", "First", "https://video.test/A")], "UCx"))
        self.channel.send.side_effect = discord.HTTPException(NS(status=500, reason="busy"), "busy")
        for _ in range(s.DELIVERY_TRIES + 2):
            await self.cog.check("10:youtube:ucx", self.cog.store.data["10:youtube:ucx"])
        self.assertEqual(self.channel.send.await_count, s.DELIVERY_TRIES + 1)
        self.assertIn("yt:video:B", self.cog.store.data["10:youtube:ucx"]["seen"])
        self.assertEqual(self.cog.store.data["10:youtube:ucx"]["undelivered"], 0)

    async def test_a_post_refused_once_is_sent_on_the_next_check(self):
        import discord
        record = self.record()
        self.cog.fetch = AsyncMock(return_value=("Example", [("yt:video:B", "Second", "https://video.test/B")], "UCx"))
        self.channel.send.side_effect = [discord.HTTPException(NS(status=500, reason="busy"), "busy"), None]
        await self.cog.check("10:youtube:ucx", record)
        self.assertNotIn("yt:video:B", self.cog.store.data["10:youtube:ucx"]["seen"])
        await self.cog.check("10:youtube:ucx", self.cog.store.data["10:youtube:ucx"])
        self.assertEqual(self.channel.send.await_count, 2)
        self.assertIn("yt:video:B", self.cog.store.data["10:youtube:ucx"]["seen"])
        await self.cog.check("10:youtube:ucx", self.cog.store.data["10:youtube:ucx"])
        self.assertEqual(self.channel.send.await_count, 2)

    async def test_post_text_is_escaped(self):
        record = self.record()
        self.cog.fetch = AsyncMock(return_value=("Ex*ample", [("yt:video:B", "[free](https://phish.test)", "https://video.test/B")], "UCx"))
        await self.cog.check("10:youtube:ucx", record)
        text = self.channel.send.await_args.args[0]
        self.assertIn("\\[free](", text)
        self.assertIn("Ex\\*ample", text)

    async def test_twitch_signs_in_again_after_a_401(self):
        calls = []

        async def lookup(account):
            calls.append(self.cog.twitch_token)
            if len(calls) == 1:
                raise s.SourceError("HTTP 401")
            return ("Streamer", [], account)

        self.cog.twitch_token = ("stale", 9e12)
        self.cog.twitch_lookup = lookup
        self.assertEqual((await self.cog.twitch("streamer"))[0], "Streamer")
        self.assertEqual(calls[1], (None, 0))

    async def test_failures_back_off_without_posting(self):
        record = self.record()
        self.cog.fetch = AsyncMock(side_effect=s.SourceError("HTTP 500"))
        await self.cog.check("10:youtube:ucx", record)
        self.assertEqual(self.cog.store.data["10:youtube:ucx"]["failures"], 1)
        self.channel.send.assert_not_awaited()

    async def test_a_burst_posts_at_most_five(self):
        record = self.record(seen=[])
        items = [(f"id{i}", f"t{i}", f"https://video.test/{i}") for i in range(12)]
        self.cog.fetch = AsyncMock(return_value=("Example", items, "UCx"))
        await self.cog.check("10:youtube:ucx", record)
        self.assertEqual(self.channel.send.await_count, 5)

    async def test_twitch_without_keys_is_a_clear_error(self):
        with patch.dict(os.environ, {"TWITCH_CLIENT_ID": "", "TWITCH_CLIENT_SECRET": ""}):
            with self.assertRaises(s.SourceError):
                await self.cog.twitch_auth()

    async def test_retired_reddit_feeds_are_listed_removable_and_not_checked(self):
        self.cog.store.put("10:reddit:aww", {"guild": 10, "channel": 20, "platform": "reddit", "source": "aww",
                                             "name": "r/aww", "seen": [], "checked": 0})
        self.cog.fetch = AsyncMock()
        await self.cog.poll.coro(self.cog)
        self.cog.fetch.assert_not_awaited()
        owner = NS(id=99, guild_permissions=NS(manage_guild=True))
        guild = NS(id=10, owner_id=99, fetch_member=AsyncMock(return_value=owner), get_role=lambda r: None)
        ctx = NS(guild=guild, author=owner, clean_prefix=".", send=AsyncMock())
        await s.Social.social.callback(self.cog, ctx)
        listed = ctx.send.await_args.kwargs["embed"].fields[0]
        self.assertIn("Reddit", listed.name)
        self.assertIn("social remove reddit aww", listed.value)
        with self.assertRaises(s.UsageError):
            await s.Social.add.callback(self.cog, ctx, "reddit", "aww", "#c")
        await s.Social.remove.callback(self.cog, ctx, "reddit", "r/aww")
        self.assertNotIn("10:reddit:aww", self.cog.store.data)

    async def test_adding_requires_manage_server(self):
        from discord.ext import commands
        ctx = NS(guild=NS(id=10, owner_id=99, fetch_member=AsyncMock(return_value=NS(
            id=5, guild_permissions=NS(manage_guild=False)))), author=NS(id=5))
        with self.assertRaises(commands.MissingPermissions):
            await s.Social.add.callback(self.cog, ctx, "youtube", "@x", "#c")
