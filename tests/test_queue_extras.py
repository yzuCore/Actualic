import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
import lavalink

from community import music_controls as controls
from community.music_voice import search_player_type
from community.radio import queue_place, take_turns
from core.command_ui import UsageError
from tests import test_vote_skip


class MusicCase(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_vote_skip.VoteSkipCommandTests.asyncSetUp
    ctx = test_vote_skip.VoteSkipCommandTests.ctx


def song(user, name="", **extra):
    return NS(requester=user, title=name, extra=extra, source_name="soundcloud", duration=200000)


def queue_of(users, playing=None):
    return NS(queue=[song(user) for user in users], current=song(playing) if playing else None, _next=None)


def order(player):
    return [track.requester for track in player.queue]


class FairQueueTests(MusicCase):
    def test_songs_go_in_after_an_equal_turn(self):
        player = queue_of([1, 1, 1], playing=1)
        for _ in range(3):
            player.queue.insert(queue_place(player, 2, True), song(2))
        self.assertEqual(order(player), [2, 1, 2, 1, 2, 1])
        self.assertEqual(queue_place(player, 1, True), 6)
        self.assertIsNone(queue_place(player, 2, False))

    def test_the_radio_still_waits_behind_members(self):
        player = queue_of([1, 1], playing=1)
        player.queue.append(song(1, radio=NS()))
        self.assertEqual((queue_place(player, 1, True), queue_place(player, 2, True)), (2, 0))

    def test_an_existing_queue_keeps_each_persons_own_order(self):
        player = NS(queue=[song(1, "a"), song(1, "b"), song(2, "c"), song(3, "d")], current=None, _next=None)
        take_turns(player)
        self.assertEqual([track.title for track in player.queue], ["a", "c", "d", "b"])

    async def test_only_staff_turn_the_fair_queue_on(self):
        command = self.bot.get_command("fairqueue").callback
        with self.assertRaises(controls.commands.MissingPermissions):
            await command(self.ctx(1), "on")
        self.people[1].guild_permissions = discord.Permissions(manage_guild=True)
        self.player.queue = [song(1), song(1), song(2)]
        await command(self.ctx(1), "on")
        self.assertEqual(order(self.player), [1, 2, 1])
        self.assertIs(self.svc.config(self.guild.id)["music_fair_queue"], True)


class SleepTimerTests(MusicCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.sleep = self.bot.get_command("sleeptimer").callback
        self.player.volume, self.player.paused, self.player.set_volume = 80, False, AsyncMock()
        self.voice = self.guild.voice_client

    async def test_it_fades_out_and_then_leaves(self):
        with patch.object(controls.asyncio, "sleep", AsyncMock()):
            await self.sleep(self.ctx(1), length="30m")
            await self.bot.music_sleep_timers[self.guild.id][0]
        volumes = [call.args[0] for call in self.player.set_volume.await_args_list]
        self.assertEqual((volumes[-1], volumes == sorted(volumes, reverse=True)), (0, True))
        self.voice.disconnect.assert_awaited_once()

    async def test_off_stops_it_and_bad_times_are_refused(self):
        for typed in ("30s", "13h", "later"):
            with self.assertRaises(UsageError):
                await self.sleep(self.ctx(1), length=typed)
        await self.sleep(self.ctx(1), length="30")
        task = self.bot.music_sleep_timers[self.guild.id][0]
        await self.sleep(self.ctx(1), length="off")
        await asyncio.wait([task])
        self.assertTrue(task.cancelled())
        self.voice.disconnect.assert_not_awaited()

    async def test_it_leaves_a_newer_call_alone(self):
        with patch.object(controls.asyncio, "sleep", AsyncMock()):
            await self.sleep(self.ctx(1), length="30m")
            task = self.bot.music_sleep_timers[self.guild.id][0]
            self.guild.voice_client = Mock(spec=controls.Voice)
            await task
        self.voice.disconnect.assert_not_awaited()
        self.guild.voice_client.disconnect.assert_not_awaited()


class IntroTests(MusicCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.svc.change(self.guild.id, music_intros=True)
        self.bot.feature_state = NS(data={})
        self.intros, self.clip = self.bot.music_intros, song(0)
        self.intros.backend = AsyncMock(return_value=self.bot.audio)
        self.intros.saved = AsyncMock(return_value=["encoded", "Song", 65000])
        self.intros.sweep = Mock()
        self.bot.audio.decode_tracks = AsyncMock(return_value=[self.clip])
        self.bot.audio.player_manager.create.return_value = self.player
        self.player.current, self.player.play = None, AsyncMock()
        self.guild.afk_channel = None
        self.member = self.people[1]
        self.member.guild = self.guild

    async def join(self, before=None):
        with patch.object(controls.asyncio, "sleep", AsyncMock()):
            await self.intros.joined(self.member, NS(channel=before), NS(channel=self.channel))

    async def test_it_joins_plays_a_few_seconds_and_leaves(self):
        visit = Mock(spec=controls.Voice, channel=self.channel)

        async def connect(**_):
            self.guild.voice_client = visit
            return visit

        self.guild.voice_client, self.guild.me = None, NS(id=9, voice=None)
        self.channel.connect, self.channel.user_limit = connect, 0
        self.channel.permissions_for.return_value = NS(connect=True, speak=True, move_members=False)
        await self.join()
        self.assertEqual(self.player.play.await_args.kwargs, {"start_time": 65000, "end_time": 73000})
        visit.disconnect.assert_awaited_once()
        self.guild.voice_client = None
        await self.join()
        self.player.play.assert_awaited_once()

    async def test_it_never_interrupts_music_or_another_channel(self):
        self.player.current = self.track
        await self.join()
        self.player.current = None
        self.guild.voice_client.channel = Mock(spec=discord.VoiceChannel)
        await self.join()
        self.player.play.assert_not_awaited()

    async def test_it_stays_when_actualic_was_already_there(self):
        self.guild.voice_client.visiting = False
        await self.join()
        self.player.play.assert_awaited_once()
        self.guild.voice_client.disconnect.assert_not_awaited()

    async def test_nothing_plays_when_off_or_only_moving(self):
        await self.join(before=Mock())
        self.svc.change(self.guild.id, music_intros=None)
        await self.join()
        self.intros.saved.assert_not_awaited()

    async def test_looping_never_repeats_an_intro(self):
        player = object.__new__(search_player_type(lavalink))
        player.queue, player.current = [], song(0, intro=True)
        with patch.object(lavalink.DefaultPlayer, "play", AsyncMock()):
            await player.play()
        self.assertIsNone(player.current)

    def test_the_start_time_is_read_from_the_end(self):
        self.assertEqual(controls.intro_request("Meet at 8 by Someone at 1:05"), ("Meet at 8 by Someone", 65000))
        self.assertEqual(controls.intro_request("Meet at 8"), ("Meet at 8", 0))
