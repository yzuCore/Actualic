import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from community.music_ui import music_card
from core import theme


class MusicCardTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_and_now_playing_have_bounded_fields(self):
        track = NS(
            source_name="soundcloud",
            title="A" * 400,
            author="B" * 200,
            duration=200000,
            stream=False,
            artwork_url="https://example.com/art",
        )
        player = NS(
            current=track,
            _next=None,
            queue=[track] * 100,
            paused=False,
            position=42000,
            fetch=lambda _: "Provider issue",
        )
        embed = music_card(player, "queue")
        self.assertLessEqual(len(embed.fields[0].value), 1024)
        self.assertIsNone(embed.footer.text)
        self.assertIn("Showing 8 of 100", embed.fields[0].name)
        self.assertIn("`01`", embed.fields[0].value)
        current = music_card(player, "nowplaying")
        self.assertTrue(any("0:42 / 3:20" in f.value for f in current.fields))

    async def test_track_transition_stream_and_unknown_duration_cards(self):
        from community.music_ui import clock

        self.assertEqual(clock(125999), "2:05")
        live = NS(
            source_name="soundcloud", title="Live", duration=2**63 - 1, is_stream=True
        )
        player = NS(
            current=live, _next=None, queue=[], paused=False, fetch=lambda _: None
        )
        self.assertEqual(
            music_card(player, "nowplaying").fields[0].value, "Live stream"
        )
        upcoming = NS(
            source_name="soundcloud", title="Next", duration=61000, is_stream=False
        )
        player._next = upcoming
        card = music_card(player, "nowplaying")
        self.assertIn("Next", card.description)
        self.assertEqual(card.fields[0].value, "1:01")
        player._next = None
        player.current = NS(source_name="soundcloud", title="Unknown", duration=None)
        self.assertEqual(
            music_card(player, "nowplaying").fields[0].value, "Unavailable"
        )

    async def test_live_card_refreshes_start_pause_resume_and_end(self):
        from community.music_ui import refresh_playback_card

        track = NS(
            source_name="soundcloud",
            title="Song",
            author="Artist",
            duration=80000,
            is_stream=False,
        )
        player = NS(
            current=None,
            _next=track,
            queue=[],
            paused=False,
            position=0,
            fetch=lambda _: None,
        )
        initial = music_card(player, "nowplaying")
        initial.colour = 0x123456
        self.assertEqual(initial.title, "Starting track")
        message = NS(embeds=[initial], edit=AsyncMock())
        steps = iter(
            [
                (track, None, False, 10000),
                (track, None, True, 20000),
                (track, None, False, 20000),
                (track, None, False, 30000),
                (None, None, False, 0),
            ]
        )

        async def advance(_):
            player.current, player._next, player.paused, player.position = next(steps)

        with patch("community.music_ui.asyncio.sleep", side_effect=advance):
            await refresh_playback_card(message, player, track, lambda: True)

        edits = [call.kwargs["embed"] for call in message.edit.await_args_list]
        self.assertTrue(all(embed.colour.value == 0x123456 for embed in edits))
        self.assertEqual(
            [embed.title for embed in edits],
            ["Now playing", "Paused", "Now playing", "Now playing", "Playback ended"],
        )
        self.assertIn("▰●▱▱▱▱▱▱", edits[0].fields[0].value)
        self.assertIn("0:10 / 1:20", edits[0].fields[0].value)
        self.assertNotIn("`", edits[0].fields[0].value)
        self.assertFalse(edits[0].fields[0].inline)
        self.assertIn("0:20 / 1:20", edits[1].fields[0].value)
        self.assertIn("0:20 / 1:20", edits[2].fields[0].value)
        self.assertIn("0:30 / 1:20", edits[3].fields[0].value)
        self.assertTrue(
            all("view" not in call.kwargs for call in message.edit.await_args_list)
        )

    async def test_the_card_takes_the_colour_of_each_new_cover(self):
        from community import music_ui

        first, second = (NS(source_name="soundcloud", title=name, author="Artist", duration=80000, is_stream=False,
                            artwork_url=f"https://i1.sndcdn.com/{name}.jpg") for name in ("one", "two"))
        player = NS(current=first, _next=None, queue=[], paused=False, position=0, fetch=lambda _: None)
        initial = music_card(player, "nowplaying")
        initial.colour = 0x111111
        message = NS(embeds=[initial], edit=AsyncMock())
        steps = iter([(first, 9000), (second, 0), (second, 9000), (None, 0)])

        async def advance(_):
            player.current, player.position = next(steps)

        with patch("community.music_ui.asyncio.sleep", side_effect=advance), \
             patch.object(music_ui.covers, "get", AsyncMock(return_value=0x222222)) as get:
            await music_ui.refresh_playback_card(message, player, first, lambda: True, follow_queue=True)
        shown = [call.kwargs["embed"].colour.value for call in message.edit.await_args_list]
        self.assertEqual(shown, [0x111111, 0x222222, 0x222222, 0x222222])
        get.assert_awaited_once_with("https://i1.sndcdn.com/two.jpg")

    async def test_a_cover_that_cannot_be_read_never_turns_the_player_purple(self):
        from community import music_ui

        first, second = (NS(source_name="soundcloud", title=name, author="Artist", duration=80000, is_stream=False,
                            artwork_url=f"https://i1.sndcdn.com/{name}.jpg") for name in ("one", "two"))
        for colour in (None, 0):
            player = NS(current=first, _next=None, queue=[], paused=False, position=0, fetch=lambda _: None)
            message = NS(embeds=[music_card(player, "nowplaying")], edit=AsyncMock())
            steps = iter([second, None])

            async def advance(_):
                player.current = next(steps)

            with patch("community.music_ui.asyncio.sleep", side_effect=advance), \
                 patch.object(music_ui.covers, "get", AsyncMock(return_value=colour)):
                await music_ui.refresh_playback_card(message, player, first, lambda: True, follow_queue=True)
            shown = message.edit.await_args_list[0].kwargs["embed"].colour
            self.assertEqual(None if shown is None else shown.value, colour)

    async def test_missing_or_broken_artwork_leaves_the_card_uncoloured(self):
        from community import music_ui

        track = NS(artwork_url="https://example.com/cover.jpg")
        self.assertIsNone(await music_ui.cover_colour(track))
        self.assertIsNone(await music_ui.cover_colour(None))
        with patch.object(music_ui.covers, "get", AsyncMock(side_effect=OSError)):
            self.assertIsNone(await music_ui.cover_colour(track))
        with patch.object(music_ui.covers, "get", AsyncMock(return_value=0)):
            self.assertEqual(await music_ui.cover_colour(track), 0)

    async def test_playback_refresh_does_not_edit_fallback_plain_text(self):
        from community.music_ui import refresh_playback_card

        message = NS(embeds=[], edit=AsyncMock())
        await refresh_playback_card(message, None, None, lambda: False)
        message.edit.assert_not_awaited()
