import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from community.music import Voice, search_player_type
from core.command_input import ServiceError
from core.command_ui import UsageError
from tests.fixtures import CommunityCase


class VoiceTests(CommunityCase):
    async def test_voice_join_requests_deaf_only(self):
        guild = NS(change_voice_state=AsyncMock())
        voice = Voice(NS(), NS(guild=guild))
        voice.connected.set()
        await voice.connect(timeout=1, reconnect=True)
        guild.change_voice_state.assert_awaited_once_with(
            channel=voice.channel, self_deaf=True, self_mute=False
        )

    async def test_voice_release_keeps_local_disconnect_when_lavalink_is_unavailable(self):
        try:
            from lavalink.errors import ClientError
        except ImportError:
            self.skipTest("Optional Lavalink client not installed")
        guild = self.guild
        destroy = AsyncMock(side_effect=ClientError("node unavailable"))
        vc = Voice(NS(audio=NS(player_manager=NS(destroy=destroy))), guild.channel())
        guild.voice_client = vc
        vc.cleanup = Mock()
        with self.assertLogs("community.music", level="WARNING"):
            await vc.release()
        vc.cleanup.assert_called_once_with()
        destroy.assert_awaited_once_with(guild.id)

    async def test_real_lavalink_client_voice_handoff(self):
        try:
            import lavalink
        except ImportError:
            self.skipTest("Optional Lavalink client not installed")
        guild = self.guild
        channel = guild.channel()
        node = Mock()
        node.update_player = AsyncMock()
        player = search_player_type(lavalink)(guild.id, node)
        audio = object.__new__(lavalink.Client)
        audio._user_id = guild.me.id
        audio.player_manager = Mock()
        audio.player_manager.get.return_value = player
        vc = Voice(NS(audio=audio), channel)
        await vc.on_voice_state_update(
            dict(
                guild_id=str(guild.id),
                user_id=str(guild.me.id),
                session_id="fixture",
                channel_id=str(channel.id),
            )
        )
        await vc.on_voice_server_update(
            dict(guild_id=str(guild.id), endpoint=None, token="fixture")
        )
        self.assertFalse(vc.connected.is_set())
        await vc.on_voice_server_update(
            dict(guild_id=str(guild.id), endpoint="voice.invalid", token="fixture")
        )
        self.assertTrue(vc.connected.is_set())
        node.update_player.assert_awaited_once()
        self.assertEqual(
            node.update_player.await_args.kwargs["voice_state"]["channelId"],
            str(channel.id),
        )
        other = guild.channel()
        state = dict(guild_id=str(guild.id), user_id=str(guild.me.id), session_id="fixture",
                     channel_id=str(other.id))
        await vc.on_voice_state_update(state)
        self.assertEqual(node.update_player.await_count, 2)
        self.assertEqual(node.update_player.await_args.kwargs["voice_state"]["channelId"], str(other.id))
        await vc.on_voice_state_update(state)
        self.assertEqual(node.update_player.await_count, 2)

    async def test_discord_voice_leave_releases_the_protocol_after_forwarding_fails(self):
        try:
            from lavalink.errors import ClientError
        except ImportError:
            self.skipTest("Optional Lavalink client not installed")
        guild = self.guild
        audio = NS(voice_update_handler=AsyncMock(side_effect=ClientError("node unavailable")),
                   player_manager=NS(destroy=AsyncMock()))
        vc = Voice(NS(audio=audio), guild.channel())
        guild.voice_client = vc
        vc.cleanup = Mock()
        vc.connected.set()
        with self.assertLogs("community.music", level="WARNING"):
            await vc.on_voice_state_update({"channel_id": None})
        self.assertFalse(vc.connected.is_set())
        vc.cleanup.assert_called_once_with()
        audio.player_manager.destroy.assert_awaited_once_with(guild.id)

    def joining(self, **audio):
        guild = self.guild
        guild.change_voice_state = AsyncMock()
        guild.me.voice = None
        client = NS(audio=NS(**{"voice_update_handler": AsyncMock(), "player_manager": NS(destroy=AsyncMock()), **audio}))
        vc = guild.voice_client = Voice(client, guild.channel())
        vc.cleanup = lambda: setattr(guild, "voice_client", None)
        return vc

    async def test_the_end_of_an_earlier_call_does_not_break_a_new_join(self):
        vc = self.joining()
        join = asyncio.create_task(vc.connect(timeout=5, reconnect=False))
        await asyncio.sleep(0)
        await vc.on_voice_state_update({"channel_id": None})
        await vc.on_voice_state_update({"channel_id": str(vc.channel.id)})
        await vc.on_voice_server_update({"endpoint": "voice.invalid"})
        await asyncio.wait_for(join, 1)
        self.assertIs(self.guild.voice_client, vc)

    async def test_a_join_that_is_cut_short_fails_at_once(self):
        vc = self.joining()
        join = asyncio.create_task(vc.connect(timeout=60, reconnect=False))
        await asyncio.sleep(0)
        await vc.on_voice_state_update({"channel_id": str(vc.channel.id)})
        await vc.on_voice_state_update({"channel_id": None})
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(join), 1)
        self.assertTrue(join.done())
        self.assertIsNone(self.guild.voice_client)

    async def test_a_join_the_music_server_refuses_fails_at_once(self):
        vc = self.joining(voice_update_handler=AsyncMock(side_effect=RuntimeError("not ready")))
        join = asyncio.create_task(vc.connect(timeout=60, reconnect=False))
        await asyncio.sleep(0)
        with self.assertRaises(RuntimeError):
            await vc.on_voice_server_update({"endpoint": "voice.invalid"})
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(join), 1)
        self.assertTrue(join.done())

    async def test_joining_first_leaves_a_call_the_bot_lost_track_of(self):
        vc = self.joining()
        self.guild.me.voice = NS(channel=vc.channel)
        vc.connected.set()
        await vc.connect(timeout=1, reconnect=False)
        self.assertEqual([call.kwargs["channel"] for call in self.guild.change_voice_state.await_args_list],
                         [None, vc.channel])


class PlaybackTests(CommunityCase):
    def test_music_module_imports_safe_helper(self):
        from community import music
        from core.command_ui import safe

        self.assertIs(music.safe, safe)

    async def test_music_idle_sweep_continues_after_one_session_fails(self):
        from community import music

        music.install(self.bot)
        self.bot.audio = Mock()
        self.bot.audio.player_manager.get.return_value = None
        broken = Mock(spec=Voice)
        type(broken).channel = property(Mock(side_effect=RuntimeError("stale")))
        healthy = Mock(spec=Voice)
        healthy.channel = Mock(spec=discord.VoiceChannel)
        healthy.channel.guild = self.guild
        healthy.channel.members = []
        healthy.inactive = None
        healthy.disconnect = AsyncMock()
        with (
            patch.object(type(self.bot), "voice_clients", new=[broken, healthy]),
            self.assertLogs("community.music", "ERROR"),
        ):
            await self.bot.music_sweep()
        healthy.disconnect.assert_awaited_once_with(force=True)

    def connected_player(self):
        from community import music

        music.install(self.bot)
        self.svc.change(self.guild.id, modules={"music": True})
        channel = Mock(spec=discord.VoiceChannel)
        channel.guild = self.guild
        channel.members = []
        vc = Mock(spec=Voice)
        vc.channel = channel
        vc.inactive = None
        vc.disconnect = AsyncMock()
        self.guild.voice_client = vc
        player = Mock()
        player.queue = []
        player.current = None
        player._next = None
        player.is_playing = False
        player.loop = 1
        player.play = AsyncMock()
        player.skip = AsyncMock()
        player.set_pause = AsyncMock()
        audio = self.bot.audio = Mock()
        audio.node_manager.available_nodes = [NS(session_id="fixture")]
        audio.get_tracks = AsyncMock(
            return_value=NS(
                tracks=[NS(source_name="soundcloud", title="Song", author="Artist")]
            )
        )
        audio.player_manager.create.return_value = player
        audio.player_manager.get.return_value = player
        command = self.bot.get_command("music").callback
        ctx = NS(
            guild=self.guild,
            channel=self.guild.channel(),
            author=NS(voice=NS(channel=channel), id=10),
            send=AsyncMock(),
        )
        self.guild.get_member = lambda uid: ctx.author if uid == ctx.author.id else None
        return command, ctx, player, audio, vc

    async def test_play_searches_once_and_queues_while_a_track_is_waiting(self):
        command, ctx, player, audio, _ = self.connected_player()
        await command(ctx, "play", query="artist song")
        self.assertEqual(
            [c.args[0] for c in audio.get_tracks.await_args_list],
            ["scsearch[0,50]:artist song"],
        )
        player.play.assert_awaited_once()
        player._next = object()
        await command(ctx, "play", query="song by artist")
        player.play.assert_awaited_once()

    async def test_queue_pause_resume_skip_and_loop_reach_the_player(self):
        command, ctx, player, _, _ = self.connected_player()
        for action in ("queue", "pause", "resume", "skip"):
            await command(ctx, action)
        player.skip.assert_awaited_once()
        self.assertEqual(player.set_pause.await_count, 2)
        await command(ctx, "loop", query="queue")
        player.set_loop.assert_called_with(2)

    async def test_loop_choice_ignores_capital_letters(self):
        command, ctx, player, _, _ = self.connected_player()
        await command(ctx, "loop", query="Track")
        player.set_loop.assert_called_with(1)

    async def test_idle_voice_channel_is_left(self):
        from unittest.mock import patch

        _, _, _, _, vc = self.connected_player()
        with (
            patch.object(type(self.bot), "voice_clients", new=[vc]),
            patch("community.music.time.monotonic", return_value=500),
        ):
            vc.inactive = 100
            await self.bot.music_sweep()
        vc.disconnect.assert_awaited_once()

    async def test_track_is_not_played_if_music_is_turned_off_while_choosing(self):
        command, ctx, player, audio, _ = self.connected_player()
        tracks = [
            NS(source_name="soundcloud", title="Song", author="Artist", uri="first"),
            NS(source_name="soundcloud", title="Song", author="Cover", uri="second"),
        ]
        audio.get_tracks.return_value = NS(tracks=tracks)

        async def disable_while_choosing(*args, **kwargs):
            self.svc.change(self.guild.id, modules={"music": False})
            picker = kwargs["view"]
            picker.track = tracks[0]
            picker.stop()
            return NS(edit=AsyncMock())

        ctx.send = disable_while_choosing
        with self.assertRaisesRegex(UsageError, "music was turned off"):
            await command(ctx, "play", query="song")
        player.play.assert_not_awaited()

    async def test_joining_waits_until_the_music_server_is_ready(self):
        command, ctx, _, audio, _ = self.connected_player()
        node = audio.node_manager.available_nodes[0]
        node.session_id = None
        join = asyncio.create_task(command(ctx, "join"))
        await asyncio.sleep(0.05)
        audio.player_manager.create.assert_not_called()
        node.session_id = "ready"
        await asyncio.wait_for(join, 2)
        audio.player_manager.create.assert_called_once()

    async def test_closing_a_voice_room_ends_its_call_and_no_other(self):
        _, _, _, _, vc = self.connected_player()
        closed = self.bot.extra_events["on_guild_channel_delete"][-1]
        await closed(self.guild.channel())
        vc.disconnect.assert_not_awaited()
        await closed(vc.channel)
        vc.disconnect.assert_awaited_once_with(force=True)

    async def test_disconnect_works_when_the_bot_lost_track_of_the_call(self):
        command, ctx, _, _, vc = self.connected_player()
        self.guild.voice_client = None
        self.guild.change_voice_state = AsyncMock()
        self.guild.me.voice = NS(channel=Mock(spec=discord.VoiceChannel))
        with self.assertRaises(UsageError):
            await command(ctx, "disconnect")
        self.guild.change_voice_state.assert_not_awaited()
        self.guild.me.voice.channel = vc.channel
        await command(ctx, "disconnect")
        self.guild.change_voice_state.assert_awaited_once_with(channel=None)

    async def test_a_failed_join_says_so(self):
        command, ctx, _, _, vc = self.connected_player()
        self.guild.voice_client = None
        vc.channel.connect = AsyncMock(side_effect=TimeoutError)
        with self.assertRaisesRegex(ServiceError, "in time"):
            await command(ctx, "join")

    async def test_someone_in_another_voice_channel_cannot_disconnect_the_bot(self):
        command, ctx, _, _, _ = self.connected_player()
        ctx.author.voice.channel = Mock(spec=discord.VoiceChannel)
        with self.assertRaises(UsageError):
            await command(ctx, "disconnect")
        self.guild.voice_client.disconnect.assert_not_awaited()

    async def test_music_commands_are_refused_while_the_music_module_is_off(self):
        command, ctx, _, _, vc = self.connected_player()
        self.svc.change(self.guild.id, modules={"music": False})
        with self.assertRaisesRegex(UsageError, "turned off in this server"):
            await command(ctx, "disconnect")
        vc.disconnect.assert_not_awaited()

    def test_queue_move_validates_before_mutating(self):
        from community.player_controls import move_queued_track
        from core.command_ui import UsageError

        queue = ["one", "two", "three"]
        with self.assertRaises(UsageError):
            move_queued_track(queue, "3 0")
        self.assertEqual(queue, ["one", "two", "three"])
        self.assertEqual(move_queued_track(queue, "3 1"), ("three", 1))
        self.assertEqual(queue, ["three", "one", "two"])


class PlaybackClockTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_recording_offers_picker_without_retrying_on_normal_completion(self):
        import lavalink
        from community.music import search_player_type

        player = search_player_type(lavalink)(100, NS(manager=NS(client=NS())))
        callback = Mock()
        player.store("offer_recording_retry", callback)
        track = NS(extra={})
        with patch.object(lavalink.DefaultPlayer, "handle_event", new_callable=AsyncMock):
            await player.handle_event(lavalink.events.TrackEndEvent(player, track, NS(value="finished")))
            callback.assert_not_called()
            await player.handle_event(lavalink.events.TrackEndEvent(player, track, NS(value="loadFailed")))
            callback.assert_called_once_with(player, track)

    async def test_lavalink_clock_reanchors_on_pause_resume_and_track_start(self):
        import lavalink
        from community.music import search_player_type

        node = NS(
            manager=NS(client=NS()),
            update_player=AsyncMock(
                side_effect=[
                    {"paused": True, "state": {"position": 17500, "time": 200}},
                    {"paused": False, "state": {"position": 17500, "time": 300}},
                ]
            ),
        )
        player = search_player_type(lavalink)(100, node)
        player.channel_id = 10
        player.current = NS(title="Song", duration=125500, is_stream=False)
        with patch("lavalink.player.monotonic", return_value=50), patch(
            "community.music.time.monotonic", return_value=50
        ):
            await player.set_pause(True)
            self.assertEqual(player.position, 17500)
            await player.set_pause(False)
            self.assertEqual(player.position, 17500)
        with patch("lavalink.player.monotonic", return_value=52):
            self.assertEqual(player.position, 19500)
        for loop in (0, 1, 2):
            player.loop = loop
            player._last_position = (
                0
            )
            with patch("lavalink.player.monotonic", return_value=90), patch(
                "community.music.time.monotonic", return_value=90
            ):
                await player.handle_event(
                    lavalink.events.TrackStartEvent(player, player.current)
                )
                self.assertEqual(player.position, 0)
