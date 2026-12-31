from io import BytesIO
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
from lastfm.artwork import ArtworkColours, MAX_BYTES, dominant_colour, trusted_artwork
import asyncio
from lastfm.artwork import cover_copy, measure_artwork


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

    def test_a_nearly_black_cover_is_black_even_with_a_patch_of_brown(self):
        cover = Image.new("RGB", (64, 64), (92, 58, 30))
        for y in range(40):
            for x in range(64):
                cover.putpixel((x, y), (4 + x % 32, 4 + y % 28, 6 + (x + y) % 30))
        saved = BytesIO()
        cover.save(saved, "PNG")
        self.assertLess(max(dominant_colour(saved.getvalue()).to_bytes(3)), 40)

    def test_a_vivid_colour_wins_only_when_it_covers_nearly_as_much(self):
        for rows, vivid in ((30, True), (12, False)):
            cover = Image.new("RGB", (64, 64), (240, 240, 240))
            cover.paste((30, 60, 200), (0, 0, 64, rows))
            saved = BytesIO()
            cover.save(saved, "PNG")
            red, _, blue = dominant_colour(saved.getvalue()).to_bytes(3)
            self.assertEqual(blue - red > 100, vivid)

    async def test_a_moving_cover_too_big_for_discord_gets_its_next_size(self):
        base = "https://lastfm.freetls.fastly.net/i/u/"
        shown, moving = base + "300x300/" + "b" * 32 + ".gif", base + "770x0/" + "b" * 32 + ".gif"
        artwork = ArtworkColours()
        artwork.resolution = AsyncMock(side_effect=lambda url: {shown: 300, moving: 770}.get(url, 0))
        self.assertEqual(await artwork.best([shown]), (moving, 770))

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


class CoverResolutionTests(unittest.IsolatedAsyncioTestCase):
    SOURCE = "https://lastfm.freetls.fastly.net/i/u/300x300/" + "a" * 32 + ".png"

    @staticmethod
    def answers(pictures, *, length=None):
        read = {}

        def get(url, **_):
            data = pictures.get(url)

            async def chunks(size):
                for start in range(0, len(data), size):
                    read[url] = read.get(url, 0) + 1
                    yield data[start:start + size]

            response = Mock(status=200 if data else 404, content_length=length or len(data or b""))
            response.content.iter_chunked = chunks
            request = AsyncMock()
            request.__aenter__.return_value = response
            return request
        return Mock(get=Mock(side_effect=get)), read

    async def test_the_uploaded_copy_wins_unless_it_is_broken_and_is_measured_once(self):
        original = cover_copy(self.SOURCE)
        self.assertTrue(original.endswith("/i/u/" + "a" * 32 + ".jpg"))
        small = png((0, 0, 0, 255), (300, 300))
        for uploaded, expected in ((png((0, 0, 0, 255), (3000, 3000)), (original, 3000)), (b"corrupt", (self.SOURCE, 300)),
                                   (small, (original, 300))):
            session, _ = self.answers({original: uploaded, self.SOURCE: small})
            with patch("lastfm.artwork.artwork_session", return_value=session):
                artwork = ArtworkColours()
                self.assertEqual(await artwork.best([self.SOURCE]), expected)
                self.assertEqual(await artwork.best([self.SOURCE]), expected)
                self.assertEqual(session.get.call_count, 2)
        for other in (self.SOURCE + "?url=other", "https://example.com/i/u/" + "a" * 32 + ".png", None):
            self.assertIsNone(cover_copy(other))

    async def test_measuring_reads_the_start_and_refuses_what_discord_may_not_load(self):
        noise = BytesIO()
        Image.effect_noise((1200, 1200), 90).save(noise, "PNG")
        session, read = self.answers({"u": noise.getvalue()})
        with patch("lastfm.artwork.artwork_session", return_value=session):
            self.assertEqual(await measure_artwork("u"), (1200, False))
        self.assertLessEqual(read["u"], 2)
        session, _ = self.answers({"u": noise.getvalue()}, length=9 * 1024 * 1024)
        with patch("lastfm.artwork.artwork_session", return_value=session):
            self.assertEqual(await measure_artwork("u"), (0, False))

    async def test_a_moving_cover_stays_moving_and_its_colour_comes_from_a_small_copy(self):
        source = self.SOURCE.replace(".png", ".gif")
        original, moving = cover_copy(source), BytesIO()
        self.assertTrue(original.endswith(".gif"))
        frames = [Image.new("RGB", (500, 500), colour) for colour in ("red", "blue")]
        frames[0].save(moving, "GIF", save_all=True, append_images=frames[1:])
        session, _ = self.answers({original: moving.getvalue()})
        with patch("lastfm.artwork.artwork_session", return_value=session), \
             patch("lastfm.artwork.download_artwork", AsyncMock(return_value=png((1, 2, 3, 255)))) as download:
            artwork = ArtworkColours()
            self.assertEqual(await artwork.best([source]), (original, 500))
            self.assertTrue(artwork.animated(original))
            self.assertEqual(await artwork.get(original), 0x010203)
        download.assert_awaited_once_with(cover_copy(source, "174s"))

    async def test_every_copy_gets_the_whole_time_to_answer(self):
        original, artwork = cover_copy(self.SOURCE), ArtworkColours()

        async def size(url):
            await asyncio.sleep(0.12 if url == original else 0.2)
            return 1500 if url == original else 300

        with patch.object(artwork, "resolution", side_effect=size):
            self.assertEqual(await artwork.best([self.SOURCE], timeout=0.17), (original, 1500))

    async def test_simultaneous_palette_and_bytes_share_one_decode(self):
        import lastfm.artwork as artwork_module

        url = "https://lastfm.freetls.fastly.net/i/u/cover.png"
        data = png((15, 30, 45, 255), (32, 32))
        with patch.object(artwork_module, "download_artwork", AsyncMock(return_value=data)) as fetch, \
             patch.object(artwork_module, "inspect_artwork", wraps=artwork_module.inspect_artwork) as decode:
            artwork = ArtworkColours()
            self.assertEqual(await asyncio.gather(artwork.download(url), artwork.get(url)),
                             [data, 0x0F1E2D])
        self.assertEqual(fetch.await_count, 1)
        self.assertEqual(decode.call_count, 1)

    async def test_best_returns_available_cover_when_another_candidate_stalls(self):
        artwork = ArtworkColours()
        host = "https://lastfm.freetls.fastly.net/i/u/"

        async def size(url):
            if url.endswith("slow.png"):
                await asyncio.Event().wait()
            return 300

        with patch.object(artwork, "resolution", side_effect=size):
            self.assertEqual(await artwork.best([host + "slow.png", host + "good.png"], timeout=0.02),
                             (host + "good.png", 300))

    async def test_soundcloud_covers_use_a_small_copy_from_its_own_servers(self):
        from lastfm.artwork import MUSIC_HOSTS, MusicColours

        with patch("lastfm.artwork.download_artwork", AsyncMock(return_value=None)) as download:
            for size in ("original", "large", "t500x500"):
                self.assertIsNone(await MusicColours().get(f"https://i1.sndcdn.com/artworks-abc-{size}.jpg"))
                download.assert_awaited_with("https://i1.sndcdn.com/artworks-abc-t300x300.jpg", hosts=MUSIC_HOSTS)
            download.reset_mock()
            for url in ("https://example.com/a.jpg", "http://i1.sndcdn.com/a.jpg", None):
                self.assertIsNone(await MusicColours().get(url))
            download.assert_not_awaited()

    async def test_collages_and_colour_extraction_share_download_budget(self):
        artwork = ArtworkColours()
        url = "https://lastfm-img.freetls.fastly.net/i/u/300x300/example.png"
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def download(_):
            nonlocal calls
            calls += 1
            if calls == 4:
                started.set()
            await release.wait()
            return None

        with patch("lastfm.artwork.download_artwork", side_effect=download):
            tasks = [asyncio.create_task(artwork.get(url))]
            tasks += [
                asyncio.create_task(artwork.download(url + f"?image={n}"))
                for n in range(7)
            ]
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                await asyncio.sleep(0)
                self.assertEqual(calls, 4)
            finally:
                release.set()
                await asyncio.gather(*tasks)
            await artwork.download(url)
        self.assertEqual(calls, 8)
