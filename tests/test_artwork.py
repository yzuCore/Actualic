"""Offline tests for Last.fm artwork colour extraction."""
from io import BytesIO
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
from lastfm.artwork import ArtworkColours, MAX_BYTES, dominant_colour, trusted_artwork


def png(colour, size=(20, 20)):
    buffer = BytesIO()
    Image.new("RGBA", size, colour).save(buffer, "PNG")
    return buffer.getvalue()


class ArtworkTests(unittest.IsolatedAsyncioTestCase):
    def test_solid_transparent_and_invalid_images(self):
        self.assertEqual(dominant_colour(png((21, 132, 196, 255))), 0x1584C4)
        self.assertEqual(dominant_colour(png((0, 0, 0, 255))), 0)
        self.assertIsNone(dominant_colour(png((21, 132, 196, 0))))
        self.assertIsNone(dominant_colour(b"not an image"))
        self.assertIsNone(dominant_colour(b"x" * (MAX_BYTES + 1)))

    def test_only_trusted_https_urls(self):
        self.assertTrue(trusted_artwork("https://lastfm.freetls.fastly.net/i/u/cover.jpg"))
        for url in (
            "http://lastfm.freetls.fastly.net/a",
            "https://lastfm.freetls.fastly.net.evil.example/a",
            "https://user@lastfm.freetls.fastly.net/a",
            "https://lastfm.freetls.fastly.net:8080/a",
            "https://127.0.0.1/a",
            None,
        ):
            self.assertFalse(trusted_artwork(url))

    async def test_download_cache_and_no_redirects(self):
        url = "https://lastfm.freetls.fastly.net/i/u/cover.png"
        data = png((32, 120, 210, 255))

        async def chunks(_):
            yield data

        response = Mock(status=200, content_length=len(data))
        response.content.iter_chunked = chunks
        request = AsyncMock()
        request.__aenter__.return_value = response
        session = Mock()
        session.get.return_value = request
        colours = ArtworkColours()
        with patch("lastfm.artwork.artwork_session", return_value=session):
            self.assertEqual(await colours.get(url), 0x2078D2)
            self.assertEqual(await colours.get(url), 0x2078D2)
            self.assertIsNone(await colours.get("https://example.com/cover.png"))
        session.get.assert_called_once_with(url, allow_redirects=False)

    async def test_failed_artwork_candidate_does_not_hide_a_verified_cover(self):
        colours = ArtworkColours()
        good = "https://lastfm.freetls.fastly.net/i/u/600x600/good.png"
        bad = "https://lastfm.freetls.fastly.net/i/u/600x600/bad.png"

        async def resolution(url):
            if url == bad:
                raise OSError("fixture decoder failure")
            return 600 if url == good else 0

        with patch.object(colours, "resolution", side_effect=resolution):
            self.assertEqual(await colours.best([bad, good]), (good, 600))

    async def test_rejected_response_falls_back_and_caches_failure(self):
        response = Mock(status=302, content_length=0)
        request = AsyncMock()
        request.__aenter__.return_value = response
        session = Mock()
        session.get.return_value = request
        colours = ArtworkColours()
        url = "https://lastfm.freetls.fastly.net/i/u/redirect.png"
        with patch("lastfm.artwork.artwork_session", return_value=session):
            self.assertIsNone(await colours.get(url))
            self.assertIsNone(await colours.get(url))
        session.get.assert_called_once_with(url, allow_redirects=False)
