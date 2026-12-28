from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from community import events, starboard
from community.settings import Community
from core.command_ui import UsageError
from tests.fixtures import CommunityCase


class StarboardTests(CommunityCase):
    def test_starboard_rejects_hidden_channels_and_private_overrides(self):
        channel = Mock(spec=discord.TextChannel)
        channel.guild = self.guild
        channel.is_nsfw.return_value = False
        channel.permissions_for.return_value = discord.Permissions(
            view_channel=True, read_message_history=True
        )
        channel.overwrites = {}
        self.assertTrue(starboard.public_source(channel))
        channel.overwrites = {
            123: discord.PermissionOverwrite(read_message_history=False)
        }
        self.assertFalse(starboard.public_source(channel))
        channel.overwrites = {}
        channel.permissions_for.return_value = discord.Permissions.none()
        self.assertFalse(starboard.public_source(channel))

    async def test_starboard_only_accepts_one_real_emoji(self):
        events.install(self.bot)
        channel = self.guild.channel()
        ctx = NS(guild=self.guild, send=AsyncMock())
        with self.assertRaisesRegex(UsageError, "one emoji"):
            await self.bot.get_command("starboard").callback(ctx, channel, "star", 3)
        await self.bot.get_command("starboard").callback(ctx, channel, "⭐", 3)
        self.assertEqual(self.svc.config(self.guild.id)["starboard"]["emoji"], "⭐")

    async def test_starboard_duplicate_events_send_once(self):
        events.install(self.bot)
        guild = self.guild
        source = guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda member: discord.Permissions.all()
        dest = guild.channel()
        dest.send = AsyncMock(return_value=NS(id=111))
        source.fetch_message = AsyncMock(
            return_value=NS(
                content="hello",
                author=NS(display_name="M"),
                attachments=[],
                jump_url="https://discord.com",
                reactions=[NS(emoji="⭐", count=3)],
            )
        )
        self.svc.change(
            guild.id,
            modules={"starboard": True},
            starboard=dict(channel=dest.id, count=3, emoji="⭐"),
        )
        self.bot.get_guild = lambda gid: guild
        callback = self.bot.extra_events["on_raw_reaction_add"][0]
        payload = NS(guild_id=guild.id, emoji="⭐", message_id=99, channel_id=source.id)
        await callback(payload)
        await callback(payload)
        dest.send.assert_awaited_once()
        self.assertEqual(
            Community(self.root).config(guild.id)["stars"]["99"]["post"], 111
        )

    async def test_clownboard_is_separate_from_the_starboard(self):
        events.install(self.bot)
        source, stars, clowns = self.guild.channel(), self.guild.channel(), self.guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda member: discord.Permissions.all()
        stars.send = AsyncMock(return_value=NS(id=111))
        clowns.send = AsyncMock(return_value=NS(id=222))
        source.fetch_message = AsyncMock(return_value=NS(
            content="a terrible take", author=NS(display_name="M"), attachments=[],
            jump_url="https://discord.com", reactions=[NS(emoji="🤡", count=3), NS(emoji="⭐", count=1)]))
        self.svc.change(
            self.guild.id, modules={"starboard": True, "clownboard": True},
            starboard=dict(channel=stars.id, count=3, emoji="⭐"),
            clownboard=dict(channel=clowns.id, count=3, emoji="🤡"))
        self.bot.get_guild = lambda gid: self.guild
        payload = NS(guild_id=self.guild.id, emoji="🤡", message_id=99, channel_id=source.id)
        for callback in self.bot.extra_events["on_raw_reaction_add"]:
            await callback(payload)
            await callback(payload)
        clowns.send.assert_awaited_once()
        stars.send.assert_not_awaited()
        config = Community(self.root).config(self.guild.id)
        self.assertEqual(config["clowns"]["99"]["post"], 222)
        self.assertNotIn("99", config.get("stars", {}))

    async def test_cancelled_starboard_send_is_not_republished_when_history_is_empty(
        self,
    ):
        import asyncio

        events.install(self.bot)
        guild = self.guild
        source = guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda _: discord.Permissions.all()
        dest = guild.channel()
        self.bot._connection._guilds[guild.id] = guild
        self.bot._connection.user = NS(id=999)
        guild.unavailable = False
        self.svc.change(
            guild.id,
            modules={"starboard": True},
            starboard={"channel": dest.id, "count": 1, "emoji": "⭐"},
        )
        source.fetch_message = AsyncMock(
            return_value=NS(
                reactions=[NS(emoji="⭐", count=2)],
                content="fixture",
                attachments=[],
                jump_url="https://example.invalid",
                author=NS(display_name="fixture"),
            )
        )
        dest.send = AsyncMock(side_effect=asyncio.CancelledError)
        packet = NS(guild_id=guild.id, channel_id=source.id, message_id=42, emoji="⭐")
        with patch("community.starboard.time", return_value=1000):
            with self.assertRaises(asyncio.CancelledError):
                await self.bot.extra_events["on_raw_reaction_add"][0](packet)
        self.assertTrue(self.svc.config(guild.id)["stars"]["42"]["dispatched"])

        async def history(**kwargs):
            self.assertEqual(kwargs["limit"], 100)
            if False:
                yield None

        dest.history = history
        with patch("community.starboard.time", return_value=2000):
            await self.bot.starboard_retries()
            await self.bot.extra_events["on_raw_reaction_add"][0](packet)
        self.assertTrue(self.svc.config(guild.id)["stars"]["42"]["needs_review"])
        dest.send.assert_awaited_once()

    async def test_starboard_rechecks_visibility_after_reservation(self):
        events.install(self.bot)
        source, dest = self.guild.channel(), self.guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda _: discord.Permissions.all()
        source.fetch_message.return_value = NS(
            content="hello",
            author=NS(display_name="member"),
            attachments=[],
            jump_url="https://discord.com",
            reactions=[NS(emoji="⭐", count=3)],
        )
        self.svc.change(
            self.guild.id,
            modules={"starboard": True},
            starboard={"channel": dest.id, "count": 3, "emoji": "⭐"},
        )
        self.bot.get_guild = lambda _: self.guild
        original = self.svc.change_entries

        async def reserve(*args, **kwargs):
            await original(*args, **kwargs)
            if kwargs.get("set_values"):
                source.permissions_for = lambda _: discord.Permissions.none()

        self.svc.change_entries = reserve
        await self.bot.extra_events["on_raw_reaction_add"][0](
            NS(guild_id=self.guild.id, channel_id=source.id, message_id=42, emoji="⭐")
        )
        dest.send.assert_not_awaited()
        self.assertFalse(self.svc.config(self.guild.id).get("stars"))

    async def test_starboard_retraction_continues_and_retries_failed_posts(self):
        events.install(self.bot)
        source, dest = self.guild.channel(), self.guild.channel()
        forbidden = discord.Forbidden(NS(status=403, reason="Forbidden"), "Denied")
        first, second = AsyncMock(side_effect=forbidden), AsyncMock()
        dest.get_partial_message.side_effect = lambda mid: NS(
            delete={90: first, 91: second}[mid]
        )
        source.is_nsfw.return_value = False
        source.permissions_for = lambda _: discord.Permissions.none()
        self.svc.change(
            self.guild.id,
            stars={
                "42": {"source": source.id, "dest": dest.id, "post": 90},
                "43": {"source": source.id, "dest": dest.id, "post": 91},
            },
        )
        first_event = self.bot.extra_events["on_guild_channel_update"][0]
        await first_event(None, source)
        second.assert_awaited_once()
        remaining = self.svc.config(self.guild.id)["stars"]
        self.assertEqual(set(remaining), {"42"})
        self.assertTrue(remaining["42"]["retract"])
        first.side_effect = None
        self.guild.unavailable = False
        self.bot._connection._guilds[self.guild.id] = self.guild
        await self.bot.starboard_retries()
        self.assertFalse(self.svc.config(self.guild.id)["stars"])

    async def test_starboard_resumes_bounded_retraction_after_reconnect(self):
        events.install(self.bot)
        guild = self.guild
        source, dest = guild.channel(), guild.channel()
        source.permissions_for = lambda _: discord.Permissions.none()
        self.bot._connection.user = NS(id=999)
        self.svc.change(
            guild.id,
            stars={
                "42": {"source": source.id, "dest": dest.id, "post": None, "since": 40},
            },
        )
        delete = AsyncMock()
        horizons = []

        async def history(*, limit, after, before, oldest_first):
            self.assertEqual(limit, 100)
            self.assertTrue(oldest_first)
            horizons.append(before.id)
            if after.id == 40:
                for mid in range(41, 141):
                    yield NS(id=mid, author=NS(id=111), embeds=[])
            else:
                self.assertEqual(after.id, 140)
                yield NS(
                    id=141,
                    author=NS(id=999),
                    delete=delete,
                    embeds=[
                        discord.Embed().set_footer(text="Actualic star · 42"),
                    ],
                )

        dest.history = history
        await self.bot.extra_events["on_guild_channel_update"][0](None, source)
        stored = Community(self.root).config(guild.id)["stars"]["42"]
        self.assertEqual(stored["scan_after"], 140)
        self.assertTrue(stored["retract"])
        guild.unavailable = False
        self.bot._connection._guilds[guild.id] = guild
        await self.bot.starboard_retries()
        delete.assert_awaited_once()
        self.assertFalse(self.svc.config(guild.id)["stars"])
        self.assertEqual(horizons, [horizons[0]] * 2)

    async def test_starboard_cleans_up_when_source_becomes_private(self):
        events.install(self.bot)
        guild = self.guild
        src = guild.channel()
        src.is_nsfw.return_value = False
        src.permissions_for = lambda role: discord.Permissions.none()
        src.overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False)
        }
        dest = guild.channel()
        post = NS(delete=AsyncMock())
        dest.get_partial_message.return_value = post
        self.svc.change(
            guild.id, stars={"42": dict(source=src.id, dest=dest.id, post=99)}
        )
        await self.bot.extra_events["on_guild_channel_update"][0](None, src)
        post.delete.assert_awaited_once()
        self.assertFalse(self.svc.config(guild.id)["stars"])

    async def test_starboard_recovers_interrupted_send_without_reposting(self):
        events.install(self.bot)
        source = self.guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda _: discord.Permissions.all()
        dest = self.guild.channel()
        mark = discord.Embed().set_footer(text="Actualic star · 42")
        self.bot._connection.user = NS(id=999)

        async def history(**kwargs):
            yield NS(id=81, author=NS(id=999), embeds=[mark])

        dest.history = history
        self.svc.change(
            self.guild.id,
            modules={"starboard": True},
            starboard={"channel": dest.id, "emoji": "⭐", "count": 2},
            stars={
                "42": {"source": source.id, "dest": dest.id, "post": None, "since": 40}
            },
        )
        self.bot.get_guild = lambda _: self.guild
        await self.bot.extra_events["on_raw_reaction_add"][0](
            NS(guild_id=self.guild.id, channel_id=source.id, message_id=42, emoji="⭐")
        )
        dest.send.assert_not_awaited()
        self.assertEqual(self.svc.config(self.guild.id)["stars"]["42"]["post"], 81)

    async def test_publication_worker_recovers_without_another_reaction(self):
        events.install(self.bot)
        guild = self.guild
        source, dest = guild.channel(), guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda _: discord.Permissions.all()
        self.bot._connection.user = NS(id=999)
        guild.unavailable = False
        self.bot._connection._guilds[guild.id] = guild
        self.svc.change(
            guild.id,
            stars={
                "42": {"source": source.id, "dest": dest.id, "post": None, "since": 40},
            },
        )

        async def history(**kwargs):
            self.assertEqual(kwargs["limit"], 100)
            yield NS(
                id=91,
                author=NS(id=999),
                embeds=[
                    discord.Embed().set_footer(text="Actualic star · 42"),
                ],
            )

        dest.history = history
        await self.bot.starboard_retries()
        self.assertEqual(self.svc.config(guild.id)["stars"]["42"]["post"], 91)
        dest.send.assert_not_awaited()
