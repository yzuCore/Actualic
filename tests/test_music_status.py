import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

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
