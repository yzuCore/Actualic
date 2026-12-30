import asyncio
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import discord

from community import lyrics_sync as sync, song_bars
from community.lyrics import Lyrics
from community.music_ui import song_bar
from community.song_clock import Playing, Reading, Sight
from core import application_emojis as icons


def reading(began, playing=True, between=None):
    return Reading("Song", "Artist", began, 100, None, playing, time.time(), None, None, between)


class DrawingTests(unittest.TestCase):
    def test_the_circle_moves_and_everything_before_it_is_filled(self):
        for position, expected in ((-5, "●▱▱▱▱▱▱▱"), (50_000, "▰▰▰▰●▱▱▱"), (900_000, "▰▰▰▰▰▰▰●")):
            self.assertEqual(song_bar(position, 100_000).split("\n")[0], expected)
        self.assertEqual(song_bar(63_000, 100_000).split("\n")[1], "-# 1:03 / 1:40")

    def test_custom_pieces_are_used_only_when_the_bot_has_all_of_them(self):
        names = [f"bar_{end}_{kind}" for end in ("left", "mid", "right") for kind in ("full", "empty", "at1", "at2", "at3")]
        with patch.object(icons, "_active", {name: f"<{name}>" for name in names}):
            self.assertEqual(song_bar(0, 100).split("\n")[0], "<bar_left_at1>" + "<bar_mid_empty>" * 6 + "<bar_right_empty>")
            self.assertEqual(song_bar(100, 100).split("\n")[0], "<bar_left_full>" + "<bar_mid_full>" * 6 + "<bar_right_at3>")
            del icons._active["bar_mid_empty"]
            self.assertIn("●", song_bar(0, 100))


class LyricsBarTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_bar_is_shown_with_the_words_and_stays_put_while_paused(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        words = sync.Follower(NS(draw=AsyncMock(), closed=AsyncMock()), lines, seconds=100, song=("Song", "Artist"))
        self.assertNotIn("●", words.text())
        words.begin(time.time() - 25)
        self.assertIn("-# 0:25 / 1:40", words.text())
        self.assertNotIn("●", words.text(ended=True))
        await words.pause(Sight(Playing("Song", "Artist", None), None,
                                reading(None, False, (time.time() - 32, time.time() - 30))), 5)
        self.assertIn("-# 0:30 / 1:40\n-# Paused", words.text())
        words.finish()

    async def test_the_bar_moves_while_a_line_is_held(self):
        card = NS(draw=AsyncMock(), closed=AsyncMock())
        words = sync.Follower(card, Lyrics(("a", "b"), (0, 90_000)), seconds=100, song=("Song", "Artist"))
        with patch.object(sync, "MOVE", 0.02):
            words.begin(time.time() - 5)
            await asyncio.sleep(0.2)
        self.assertGreater(card.draw.await_count, 2)
        words.finish()


class CardBarTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = NS(get_user=lambda _: None, now_playing=NS(users=dict), stats_fm=None)
        self.bars = song_bars.SongBars(self.bot)
        self.message = NS(embeds=[discord.Embed(description="Card")], edit=AsyncMock())
        self.ctx = NS(author=NS(id=7), guild=None)
        self.view = NS(lyrics=None, plain=None)
        for name in ("EVERY", "LOOK"):
            self.enterContext(patch.object(song_bars, name, 0.01))

    def shown(self):
        return self.message.edit.await_args.kwargs["embed"].description

    async def follow(self, sight, **more):
        with patch.object(song_bars, "look", AsyncMock(return_value=sight, **more)) as look:
            self.bars.follow(self.ctx, self.message, self.view, "Song", "Artist")
            yield look

    async def test_a_bar_is_added_then_taken_off_when_the_song_changes(self):
        song = Playing("Song", "Artist", None)
        async for look in self.follow(Sight(song, None, reading(time.time() - 25))):
            await asyncio.sleep(0.05)
            self.assertIn("Card\n\n▰▰●▱▱▱▱▱\n-# 0:25 / 1:40", self.shown())
            self.assertEqual(self.view.plain.description, "Card")
            look.return_value = Sight(song._replace(title="Next"), None, None)
            await asyncio.sleep(0.05)
        self.assertEqual((self.shown(), self.bars.cards), ("Card", {}))

    async def test_a_skip_moves_the_bar_as_soon_as_it_is_roughly_known(self):
        song, now = Playing("Song", "Artist", None), time.time()
        async for look in self.follow(Sight(song, None, reading(now - 25))):
            await asyncio.sleep(0.05)
            for between, expected in (((now - 28, now - 23), "0:25"), ((now - 72, now - 68), "1:10")):
                look.return_value = Sight(song, None, reading(None, between=between))
                await asyncio.sleep(0.05)
                self.assertIn(f"-# {expected} / 1:40", self.shown())
            self.bars.cards[7][0].stop.set()
            await self.bars.cards[7][1]

    async def test_nothing_changes_when_the_place_is_not_known(self):
        async for look in self.follow(Sight(Playing("Song", "Artist", None), None, None)):
            self.bot.lastfm_service = NS(request=AsyncMock(return_value={}))
            self.bot.lyrics = NS(length=AsyncMock(return_value=100))
            await asyncio.sleep(0.05)
            self.assertEqual(look.await_count, 1)
        self.message.edit.assert_not_awaited()
        self.assertEqual(self.bars.cards, {})

    async def test_lyrics_on_the_card_replace_the_bar_and_a_new_card_ends_the_old_one(self):
        self.view.lyrics = NS(words=object())
        async for _ in self.follow(Sight(Playing("Song", "Artist", None), None, reading(time.time() - 25))):
            await asyncio.sleep(0.05)
            self.message.edit.assert_not_awaited()
            first = self.bars.cards[7][1]
            self.view.lyrics = None
            await asyncio.sleep(0.05)
            newer = NS(embeds=[discord.Embed(description="Newer")], edit=AsyncMock())
            self.bars.follow(self.ctx, newer, None, "Song", "Artist")
            await asyncio.sleep(0.05)
            self.assertTrue(first.done())
            self.assertEqual(self.shown(), "Card")
            self.assertIn("Newer\n\n▰", newer.edit.await_args.kwargs["embed"].description)
            self.bars.cards[7][0].stop.set()
            await self.bars.cards[7][1]


if __name__ == "__main__":
    unittest.main()
