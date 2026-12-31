import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import discord

from community import music_status
from community.music_status import ChannelStatus, status_text


def song(title, artist="Artist"):
    return NS(source_name="soundcloud", title=title, author=artist)


def room(guild, number, *, manage=False, allowed=True, kind=discord.ChannelType.voice):
    rights = NS(set_voice_channel_status=allowed, manage_channels=manage)
    return NS(id=number, guild=guild, type=kind, edit=AsyncMock(), permissions_for=Mock(return_value=rights))


class StatusTextTests(unittest.TestCase):
    def test_shows_the_logo_song_and_artist_as_plain_text(self):
        with patch.dict("core.application_emojis._active", {"app_soundcloud": "<:sc:1>"}):
            self.assertEqual(status_text(song("Pop*star*", "OsamaSon")), "<:sc:1> Pop*star* · OsamaSon")
        self.assertEqual(status_text(song("SEMATARY - RED MIST", "Sematary")), "SEMATARY - RED MIST")
        self.assertEqual(status_text(song("Song", None)), "Song")
        self.assertLessEqual(len(status_text(song("a" * 900, "b" * 900))), 500)


class ChannelStatusTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        quick = patch.object(music_status, "SETTLE", 0)
        quick.start()
        self.addCleanup(quick.stop)
        self.guild = NS(id=1, me=object(), voice_client=None)
        self.channel = room(self.guild, 10)
        self.guild.voice_client = NS(channel=self.channel)
        self.player = NS(current=song("One"), _next=None)
        self.bot = NS(get_guild=lambda _: self.guild, audio=NS(player_manager=NS(get=lambda _: self.player)))
        self.status = ChannelStatus(self.bot)

    def sent(self, channel=None):
        return [call.kwargs["status"] for call in (channel or self.channel).edit.await_args_list]

    async def settle(self):
        self.status.refresh(1)
        await self.status.tasks[1]

    async def test_follows_each_song_then_clears_when_music_stops(self):
        await self.settle()
        await self.settle()
        self.player.current = song("Two")
        await self.settle()
        self.player.current = None
        await self.settle()
        await self.settle()
        self.assertEqual(self.sent(), ["One · Artist", "Two · Artist", None])

    async def test_quick_skips_only_send_the_last_song(self):
        for title in ("One", "Two", "Three"):
            self.player.current = song(title)
            self.status.refresh(1)
        await self.status.tasks[1]
        self.assertEqual(self.sent(), ["Three · Artist"])

    async def test_does_nothing_without_permission_or_in_a_stage(self):
        for channel in (room(self.guild, 11, allowed=False), room(self.guild, 12, kind=discord.ChannelType.stage_voice)):
            self.guild.voice_client = NS(channel=channel)
            await self.settle()
            await self.status.leaving(1)
            channel.edit.assert_not_awaited()

    async def test_a_status_someone_else_wrote_is_never_cleared(self):
        self.player.current = None
        await self.settle()
        await self.status.leaving(1)
        self.channel.edit.assert_not_awaited()

    async def test_moving_clears_the_old_channel_where_allowed(self):
        for manage, expected in ((True, ["One · Artist", None]), (False, ["One · Artist"])):
            old, new = room(self.guild, 20, manage=manage), room(self.guild, 21)
            self.guild.voice_client = NS(channel=old)
            await self.settle()
            self.guild.voice_client = NS(channel=new)
            await self.settle()
            self.assertEqual((self.sent(old), self.sent(new)), (expected, ["One · Artist"]))
            self.status.shown.clear()

    async def test_leaving_never_waits_long_and_a_refusal_is_harmless(self):
        await self.settle()

        async def slow(**_):
            await asyncio.sleep(30)

        self.channel.edit.side_effect = slow
        with patch.object(music_status, "LEAVING", 0.01):
            await self.status.leaving(1)
        self.channel.edit.side_effect = discord.Forbidden(Mock(status=403, reason="No"), "Missing Permissions")
        await self.settle()
        self.assertEqual(self.sent(), ["One · Artist", None, "One · Artist"])

    async def test_an_update_that_fails_is_sent_again_until_it_works(self):
        answer = NS(status=503, reason="Busy")
        for problem in (discord.DiscordServerError(answer, "Busy"), aiohttp.ServerDisconnectedError(), TimeoutError()):
            with self.subTest(problem=type(problem).__name__):
                self.status.shown.clear()
                self.channel.edit = AsyncMock(side_effect=[problem, problem, None])
                with patch.object(music_status, "AGAIN", (0, 0, 0)), self.assertLogs("community.music_status", "WARNING"):
                    await self.settle()
                self.assertEqual(self.sent(), ["One · Artist"] * 3)
                self.assertEqual(self.status.shown[1][1], "One · Artist")

    async def test_a_silent_rate_limit_wait_cannot_hold_an_old_song(self):
        sent = []

        async def edit(*, status, reason):
            if not sent:
                sent.append("held up")
                self.player.current = song("Two")
                await asyncio.sleep(30)
            sent.append(status)

        self.channel.edit = edit
        with patch.multiple(music_status, SENDING=0.01, AGAIN=(0,)), self.assertLogs(level="WARNING"):
            await self.settle()
        self.assertEqual(sent, ["held up", "Two · Artist"])

    async def test_a_new_song_does_not_wait_for_the_next_try(self):
        self.channel.edit.side_effect = [discord.DiscordServerError(NS(status=500, reason=""), ""), None]
        with patch.object(music_status, "AGAIN", (60,)), self.assertLogs(level="WARNING"):
            self.status.refresh(1)
            while not self.channel.edit.await_count:
                await asyncio.sleep(0)
            self.player.current = song("Two")
            self.status.refresh(1)
            async with asyncio.timeout(5):
                await self.status.tasks[1]
        self.assertEqual(self.sent(), ["One · Artist", "Two · Artist"])

    async def test_a_refused_title_clears_the_last_song_and_the_next_one_shows(self):
        await self.settle()
        self.channel.edit.side_effect = [discord.HTTPException(NS(status=400, reason=""), "Invalid"), None, None]
        self.player.current = song("Two")
        with self.assertLogs("community.music_status", "WARNING"):
            await self.settle()
        self.player.current = song("Three")
        await self.settle()
        self.assertEqual(self.sent(), ["One · Artist", "Two · Artist", None, "Three · Artist"])

    async def test_keeps_up_after_discord_starts_a_new_session(self):
        await self.settle()
        self.guild.voice_client, self.guild.get_channel = None, {10: self.channel}.get
        self.player.channel_id, self.player.current = "10", song("Two")
        await self.settle()
        self.assertEqual(self.sent(), ["One · Artist", "Two · Artist"])

    async def test_a_song_that_starts_as_the_last_update_ends_is_not_lost(self):
        await self.settle()
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        self.status.tasks[1] = done
        self.player.current = song("Two")
        self.status.refresh(1)
        self.status.finished(1, done)
        await self.status.tasks[1]
        self.assertEqual(self.sent()[-1], "Two · Artist")

    def test_the_saved_log_names_the_reason_and_nothing_else(self):
        import logging

        from management.monitor import SafeEvents

        def line(*args):
            record = logging.LogRecord("community.music_status", logging.WARNING, "", 1, music_status.REFUSED, args, None)
            return SafeEvents().format(record)

        self.assertTrue(line("Forbidden", 403).endswith("Voice channel status refused: Forbidden 403"))
        self.assertTrue(line("https://a.test/token", 403).endswith("(details withheld)"))

    async def test_leaving_clears_the_status_before_the_call_ends(self):
        from community.music_voice import Voice

        order = []
        self.channel.edit.side_effect = lambda **options: order.append(options["status"])
        self.guild.change_voice_state = AsyncMock(side_effect=lambda **_: order.append("left"))
        self.bot.music_status, self.bot.audio.player_manager.destroy = self.status, AsyncMock()
        voice = Voice(self.bot, self.channel)
        voice.cleanup = lambda: setattr(self.guild, "voice_client", None)
        self.guild.voice_client = voice
        await self.settle()
        await voice.disconnect(force=True)
        self.assertEqual(order, ["One · Artist", None, "left"])
        self.assertEqual((self.status.shown, self.status.tasks), ({}, {}))
