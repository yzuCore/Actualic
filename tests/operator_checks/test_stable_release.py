"""Choosing what goes into a stable release."""
import unittest
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from PIL import Image

from lastfm.lastfm_features import defer_lastfm_interaction
from lastfm.profile_cards import collage_cover


class StableReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_defer_only_for_unacknowledged_slash_calls(self):
        ctx = NS(interaction=None, defer=AsyncMock())
        await defer_lastfm_interaction(ctx)
        ctx.defer.assert_not_awaited()
        response = NS(is_done=lambda: False)
        ctx.interaction = NS(response=response)
        await defer_lastfm_interaction(ctx)
        response.is_done = lambda: True
        await defer_lastfm_interaction(ctx)
        ctx.defer.assert_awaited_once()

    async def test_collage_falls_back_from_corrupt_and_failed_downloads(self):
        source = BytesIO()
        Image.new("RGB", (20, 20), "black").save(source, format="PNG")
        valid = source.getvalue()
        base = "https://lastfm-img.freetls.fastly.net/i/u/300x300/"
        preferred, middle, fallback = [
            base + s for s in ("one.jpg", "two.jpg", "three.jpg")
        ]
        artwork = NS(download=AsyncMock(side_effect=[None, b"corrupt", valid]))
        images = [
            {"#text": u}
            for u in (fallback, middle, preferred, "https://example.invalid/one.jpg")
        ]
        self.assertEqual(await collage_cover(artwork, images), valid)
        self.assertEqual(
            [call.args[0] for call in artwork.download.call_args_list],
            [preferred, middle, fallback],
        )
