"""Finding a track's details."""
import unittest
from unittest.mock import AsyncMock

from lastfm import track_lookup


class TrackLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_artist_stats_do_not_hide_now_playing(self):
        for payload in (None, {"artist": None}, {"artist": {"stats": []}}):
            with self.subTest(payload=payload):
                self.assertEqual(
                    await track_lookup.artist_total(AsyncMock(return_value=payload), "listener", "artist"),
                    "Unavailable",
                )

    async def test_missing_track_count_and_missing_track_are_distinct(self):
        self.assertEqual(await track_lookup.track_total(AsyncMock(return_value={"track": {}}),
                                                       "listener", "artist", "track"), 0)
        self.assertEqual(await track_lookup.track_total(AsyncMock(return_value=[]),
                                                       "listener", "artist", "track"), "Unavailable")
