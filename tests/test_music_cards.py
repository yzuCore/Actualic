"""Now-playing and queue cards."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from community.music_ui import music_card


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
        self.assertIn("100 queued", embed.footer.text)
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
        self.assertIn("▰▱▱▱▱▱▱▱", edits[0].fields[0].value)
        self.assertIn("0:10 / 1:20", edits[0].fields[0].value)
        self.assertNotIn("`", edits[0].fields[0].value)
        self.assertTrue(edits[0].fields[0].inline)
        self.assertIn("0:20 / 1:20", edits[1].fields[0].value)
        self.assertIn("0:20 / 1:20", edits[2].fields[0].value)
        self.assertIn("0:30 / 1:20", edits[3].fields[0].value)
        self.assertTrue(
            all("view" not in call.kwargs for call in message.edit.await_args_list)
        )

    async def test_playback_refresh_does_not_edit_fallback_plain_text(self):
        from community.music_ui import refresh_playback_card

        message = NS(embeds=[], edit=AsyncMock())
        await refresh_playback_card(message, None, None, lambda: False)
        message.edit.assert_not_awaited()
