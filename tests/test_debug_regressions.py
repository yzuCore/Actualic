import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch
import aiohttp
import discord
from discord.ext import commands
import bot as botmod
from lastfm.lastfm_client import LastFmClient, LastFmError
from tests.test_actualic import context


class DebugRegressionTests(unittest.IsolatedAsyncioTestCase):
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
        for discord_code, expected, text in (
            (10013, "ACT-006", "Copy the user’s ID again or use a mention"),
            (10003, "ACT-008", "That Discord item is no longer available"),
        ):
            with self.subTest(discord_code=discord_code):
                ctx.send.reset_mock()
                error = discord.NotFound(NS(status=404, reason="Not Found"), {"code": discord_code})
                await botmod.ban_error(ctx, commands.CommandInvokeError(error))
                reply = ctx.send.await_args.args[0]
                self.assertIn(expected, reply)
                self.assertIn(text, reply)

    async def test_unknown_user_id_in_slash_response_stays_private(self):
        from core.command_input import send_slash_error

        send = AsyncMock()
        interaction = NS(response=NS(is_done=lambda: False, send_message=send))
        await send_slash_error(
            interaction, discord.NotFound(NS(status=404, reason="Not Found"), {"code": 10013})
        )
        self.assertTrue(send.await_args.kwargs["ephemeral"])
        self.assertIn("ACT-006", send.await_args.kwargs["content"])
        self.assertIn("Copy the user’s ID", send.await_args.kwargs["content"])

    async def test_cooldown_has_retry_guidance(self):
        ctx = context()
        ctx.command = botmod.fm
        await botmod.on_command_error(
            ctx,
            commands.CommandOnCooldown(
                commands.Cooldown(1, 5), 3.5, commands.BucketType.user
            ),
        )
        self.assertIn("Try again in 4 seconds.", ctx.send.call_args.args[0])
        ctx.send.reset_mock()
        await botmod.on_command_error(
            ctx,
            commands.CommandOnCooldown(
                commands.Cooldown(1, 5), 0.2, commands.BucketType.user
            ),
        )
        self.assertIn("Try again in 1 second.", ctx.send.call_args.args[0])

    def test_poll_allows_two_creations_per_ten_seconds(self):
        poll = botmod.bot.get_command("poll")
        self.assertEqual((poll.cooldown.rate, poll.cooldown.per), (2, 10))

    async def test_concurrency_has_busy_guidance(self):
        ctx = context()
        ctx.command = botmod.newyear
        await botmod.on_command_error(
            ctx, commands.MaxConcurrencyReached(1, commands.BucketType.channel)
        )
        self.assertIn("running", ctx.send.call_args.args[0].lower())

    async def test_unban_requires_guild(self):
        with self.assertRaises(commands.NoPrivateMessage):
            await botmod.guild_context(NS(guild=None, command=botmod.unban))

    async def test_unban_fetches_exact_user_without_first_page_limit(self):
        ctx = context()
        user = NS(id=5000)
        ctx.guild.fetch_ban = AsyncMock(return_value=NS(user=user))
        ctx.guild.unban = AsyncMock()
        ctx.guild.bans = Mock(
            side_effect=AssertionError("Must not scan a limited ban page")
        )
        await botmod.unban.callback(ctx, 5000)
        ctx.guild.fetch_ban.assert_awaited_once()
        self.assertEqual(ctx.guild.fetch_ban.call_args.args[0].id, 5000)
        ctx.guild.unban.assert_awaited_once_with(user)

    async def test_unban_missing_user_is_not_an_unexpected_failure(self):
        ctx = context()
        ctx.guild.unban = AsyncMock()
        ctx.guild.fetch_ban = AsyncMock(
            side_effect=discord.NotFound(
                NS(status=404, reason="Not Found"),
                {"code": 10026, "message": "Unknown Ban"},
            )
        )
        await botmod.unban.callback(ctx, 5000)
        self.assertIn("not banned", ctx.send.call_args.kwargs["embed"].description)
        ctx.guild.unban.assert_not_awaited()

    async def test_slash_sync_failure_does_not_prevent_startup(self):
        client = botmod.ActualicBot(command_prefix="?", intents=discord.Intents.none())
        client.update_announcer = None
        with patch.object(
            client.tree,
            "sync",
            AsyncMock(
                side_effect=discord.HTTPException(
                    NS(status=503, reason="Unavailable"), "fixture"
                )
            ),
        ):
            async with client:
                await client.setup_hook()

    async def test_user_info_handles_missing_join_date(self):
        ctx = context()
        ctx.message = NS(created_at=datetime.now(timezone.utc))
        member = NS(
            id=4,
            name="member",
            discriminator="0",
            roles=[],
            top_role=NS(mention="@role"),
            avatar=None,
            default_avatar=ctx.author.default_avatar,
            joined_at=None,
            created_at=ctx.message.created_at,
            activity=None,
            guild_permissions=[],
            status="offline",
        )
        ctx.guild.default_role = object()
        for command in (botmod.ui, botmod.userinfo):
            await command.callback(ctx, member)
            embed = ctx.send.call_args.kwargs["embed"]
            fields = {f.name: f.value for f in embed.fields}
            self.assertEqual(fields["Joined Server"], "Unknown")
            self.assertEqual(fields["Username"], "member")
            if "Status" in fields:
                self.assertEqual(
                    fields["Status"],
                    (
                        "⚫ Offline / Invisible"
                        if botmod.bot.intents.presences
                        else "Unavailable"
                    ),
                )

    async def test_now_playing_tolerates_nullable_metadata(self):
        payload = {
            "recenttracks": {
                "track": {
                    "name": "Song",
                    "artist": None,
                    "album": None,
                    "image": None,
                    "@attr": {"nowplaying": "true"},
                }
            }
        }
        with patch.object(botmod, "lastfm_request", AsyncMock(return_value=payload)):
            track = await botmod.currentfm("tester")
        self.assertEqual(track["artist"], "Unknown Artist")
        self.assertEqual(track["album"], "Unknown Album")

    async def test_now_playing_accepts_string_artist(self):
        payload = {
            "recenttracks": {
                "track": {
                    "name": "Song",
                    "artist": "Artist",
                    "album": "Album",
                    "@attr": {"nowplaying": "true"},
                }
            }
        }
        with patch.object(botmod, "lastfm_request", AsyncMock(return_value=payload)):
            track = await botmod.currentfm("tester")
        self.assertEqual(track["artist"], "Artist")

    async def test_null_recent_tracks_are_empty(self):
        self.assertEqual(botmod.recent_tracks({"recenttracks": None}), [])

    async def test_null_now_playing_attribute_is_not_playing(self):
        payload = {"recenttracks": {"track": {"name": "Song", "@attr": None}}}
        with patch.object(botmod, "lastfm_request", AsyncMock(return_value=payload)):
            self.assertIsNone(await botmod.currentfm("tester"))

    async def test_outofsync_requests_fresh_data_and_can_show_last_played(self):
        payload = {"recenttracks": {"track": [{"name": "Song", "artist": "Artist"}]}}
        with patch.object(
            botmod, "lastfm_request", AsyncMock(return_value=payload)
        ) as request:
            track = await botmod.currentfm("tester", include_recent=True, fresh=True)
        self.assertEqual(track["song"], "Song")
        self.assertFalse(track["now_playing"])
        self.assertTrue(request.call_args.kwargs["_fresh"])
        with patch.object(botmod, "send_fm", AsyncMock()) as send:
            ctx = context()
            await botmod.outofsync.callback(ctx)
        send.assert_awaited_once_with(ctx, fresh=True)
        self.assertEqual(botmod.fm.cooldown.rate, 3)

    async def test_null_track_info_returns_unavailable(self):
        with patch.object(
            botmod, "lastfm_request", AsyncMock(return_value={"track": None})
        ):
            self.assertEqual(
                await botmod.get_scrobbles("tester", "artist", "song"), "Unavailable"
            )


class LastFmHttpRegressionTests(unittest.IsolatedAsyncioTestCase):
    def response(self, payload, status=400):
        response = AsyncMock()
        response.json.return_value = payload
        response.raise_for_status = Mock(
            side_effect=(
                aiohttp.ClientError("synthetic-secret-in-url")
                if status >= 400
                else None
            )
        )
        request = AsyncMock()
        request.__aenter__.return_value = response
        # LastFmClient keeps one pooled session, so ClientSession() returns it directly.
        session = AsyncMock()
        session.closed = False
        session.get = Mock(return_value=request)
        session.post = Mock(return_value=request)
        return session

    async def test_structured_http_errors_preserve_lastfm_error_codes(self):
        for code in (4, 8, 9, 10, 11, 13, 14, 15, 16, 26, 29):
            with (
                self.subTest(code=code),
                patch(
                    "lastfm.lastfm_client.aiohttp.ClientSession",
                    return_value=self.response(
                        {"error": code, "message": "synthetic-secret-in-body"}
                    ),
                ),
            ):
                with self.assertRaises(LastFmError) as caught:
                    await LastFmClient("fixture-key", "fixture-secret").request(
                        "auth.getSession", _signed=True, token="fixture-token"
                    )
                self.assertEqual(caught.exception.code, code)
                self.assertNotIn("synthetic-secret", str(caught.exception))
                if code == 13:
                    self.assertIn("same Last.fm application", str(caught.exception))

    async def test_requests_reuse_one_session_until_closed(self):
        # Regression: every Last.fm call opened a new connection pool and TLS session.
        first, second = self.response({"ok": 1}, 200), self.response({"ok": 2}, 200)
        with patch(
            "lastfm.lastfm_client.aiohttp.ClientSession", side_effect=[first, second]
        ) as factory:
            client = LastFmClient("fixture-key")
            await client.request("artist.getInfo", artist="A")
            await client.request("artist.getInfo", artist="B")
            self.assertEqual(factory.call_count, 1)
            self.assertEqual(first.get.call_count, 2)
            await client.close()
            first.close.assert_awaited_once()
            await client.request("artist.getInfo", artist="C")
            self.assertEqual(factory.call_count, 2)
            await client.close()
            second.close.assert_awaited_once()

    async def test_http_failure_without_api_error_is_sanitized(self):
        with patch(
            "lastfm.lastfm_client.aiohttp.ClientSession",
            return_value=self.response({"error_page": "unavailable"}),
        ):
            with self.assertRaises(LastFmError) as caught:
                await LastFmClient("fixture-key").request("artist.getInfo", artist="A")
        self.assertNotIn("synthetic-secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
