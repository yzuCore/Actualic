import unittest
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from lastfm.music_profiles import register_profiles
from lastfm.profile_cards import chart_image, choose_art, genres_of


class MusicProfileCardTests(unittest.IsolatedAsyncioTestCase):
    async def test_artwork_falls_back_and_accepts_black_image_colour(self):
        base = "https://lastfm-img.freetls.fastly.net/i/u/300x300/"
        urls = [base + "small.jpg", base + "bad.jpg", "https://invalid.example/no.jpg"]
        colour = AsyncMock(side_effect=[None, 0])
        result = await choose_art(
            NS(artwork_colours=NS(get=colour, best=AsyncMock(return_value=(None, 0)))), [{"#text": u} for u in urls]
        )
        self.assertEqual(result, (urls[0], 0))
        self.assertEqual(
            [call.args[0] for call in colour.call_args_list], [urls[1], urls[0]]
        )

    async def test_a_small_album_cover_is_swapped_for_a_sharper_one_and_its_colour(self):
        small, sharp = "https://lastfm.freetls.fastly.net/i/u/300x300/small.jpg", "https://i.scdn.co/image/abc"
        for size, moves, expected in ((300, False, (sharp, 2)), (300, True, (small, 1)), (900, False, (small, 1))):
            covers = NS(get=AsyncMock(side_effect=lambda url: 2 if url == sharp else 1), animated=lambda _: moves,
                        best=AsyncMock(return_value=(small, size)), resolution=AsyncMock(return_value=640))
            service = NS(artwork_colours=covers, bot=NS(stats_fm=NS(cover=AsyncMock(return_value=sharp))))
            self.assertEqual(await choose_art(service, [{"#text": small}], "Album", "Artist"), expected)

    def test_collage_counts_failed_render_and_leaves_unused_cells_blank(self):
        source = BytesIO()
        Image.new("RGB", (40, 40), "white").save(source, format="PNG")
        output, missing = chart_image(
            [source.getvalue(), b"invalid"],
            3,
            "#AF4120",
            labelled=False,
            with_status=True,
        )
        self.assertEqual(missing, 1)
        with Image.open(output) as img:
            self.assertEqual(img.size, (450, 228))
            self.assertEqual(img.getpixel((20, 20)), (255, 255, 255))
            self.assertEqual(img.getpixel((240, 20)), (175, 65, 32))

    async def test_genres_fall_back_to_tags_without_names_or_slurs(self):
        store = NS(artist=AsyncMock(return_value=(None, ["rage rap", "trap", "third"])))
        info = {"tags": {"tag": [{"name": name} for name in ("seen live", "Artist", "blocked", "UK Drill", "rap", "drill")]}}
        with patch("community.slurs.has_slur", lambda text: text == "blocked"):
            self.assertEqual(await genres_of(NS(bot=NS(stats_fm=store)), "Artist", "", info), ["rage rap", "trap"])
            store.artist.side_effect = TimeoutError()
            self.assertEqual(await genres_of(NS(bot=NS(stats_fm=store)), "Artist", "", info), ["UK Drill", "rap"])
        for nothing in ({}, {"tags": ""}, {"toptags": {"tag": []}}):
            self.assertEqual(await genres_of(NS(), "Artist", "Song", nothing), [])

    async def test_an_artist_collage_uses_their_pictures(self):
        callbacks, source = {}, BytesIO()
        Image.new("RGB", (60, 60), "white").save(source, "PNG")

        def register(name, *args, **kwargs):
            return lambda callback: callbacks.setdefault(name, callback)

        face = "https://i.scdn.co/image/face"
        colours = NS(download=AsyncMock(return_value=source.getvalue()), get=AsyncMock(return_value=1))
        service = NS(account=lambda _: "someone", generation=lambda _: None, settings=lambda _: {}, embed_colour=lambda _: 1,
                     require_generation=Mock(), artwork_colours=colours, bot=NS(stats_fm=NS(artist=AsyncMock(return_value=(face, [])))),
                     request=AsyncMock(return_value={"topartists": {"artist": [{"name": "One"}, {"name": "Two"}]}}))
        register_profiles(register, service)
        ctx = NS(author=NS(id=1), send=AsyncMock())
        await callbacks["fmcollage"](ctx, "artist", "month", 2)
        self.assertEqual([call.args for call in colours.download.await_args_list], [(face,), (face,)])
        self.assertIsNone(ctx.send.await_args.kwargs["embed"].footer.text)

    async def test_comparison_discloses_empty_charts_and_distinguishes_zero_overlap(
        self,
    ):
        callbacks = {}

        def register(name, *args, **kwargs):
            def store(callback):
                callbacks[name] = callback
                return callback

            return store

        service = NS(
            account=lambda _: "first",
            generation=lambda _: object(),
            request=AsyncMock(),
            settings=lambda _: {},
            embed_colour=lambda _: 0xAF4120,
            require_generation=Mock(),
        )
        register_profiles(register, service)
        ctx = NS(author=NS(id=1), send=AsyncMock())
        chart = lambda name: {
            "topartists": {"artist": [{"name": name}] if name else []}
        }
        service.request.side_effect = [chart("Artist A"), chart(None)]
        await callbacks["fmcompare"](ctx, "second")
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertEqual(embed.title, "first × second")
        self.assertIn("No chart entries for second", embed.description)
        self.assertNotIn("0%", embed.description)
        service.request.side_effect = [chart("Artist A"), chart("Artist B")]
        await callbacks["fmcompare"](ctx, "second")
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertIn("**0% compatibility**", embed.description)
        self.assertIn("No shared artists", embed.description)
        self.assertEqual(len(embed.fields), 2)

    async def show_album(self):
        import asyncio

        callbacks = {}
        aliases = {}

        def register(name, *args, **kwargs):
            def store(callback):
                callbacks[name] = callback
                aliases[name] = kwargs.get("aliases", ())
                return callback

            return store

        async def request(method, **kwargs):
            if method == "album.getInfo":
                return {
                    "album": {
                        "artist": "Example",
                        "name": "Record",
                        "userplaycount": "12",
                        "releasedate": "1 Jan 2022",
                        "label": "Label",
                        "wiki": {"summary": "A description."},
                        "tracks": {"track": [{"name": "Song", "duration": "180"}]},
                    }
                }
            if method == "user.getInfo":
                return {"user": {"playcount": "120"}}
            return {
                "recenttracks": {
                    "@attr": {"total": "400"},
                    "track": [
                        {
                            "artist": {"#text": "Example"},
                            "album": {"#text": "Record"},
                            "name": "Song",
                            "date": {
                                "uts": str(
                                    int(datetime.now(timezone.utc).timestamp()) - 30
                                )
                            },
                        }
                    ],
                }
            }

        service = NS(
            account=lambda _: "tester",
            generation=lambda _: object(),
            request=request,
            settings=lambda _: {},
            embed_colour=lambda *args: 0xAF4120,
            require_generation=Mock(),
            write_lock=asyncio.Lock(),
        )
        register_profiles(register, service)
        ctx = NS(author=NS(id=1), guild=None, send=AsyncMock())
        await callbacks["fmalbum"](ctx, query="Example | Record")
        payload = ctx.send.await_args.kwargs
        self.addCleanup(payload["view"].stop)
        return ctx, payload, aliases

    async def test_album_card_only_displays_provided_metadata_and_labels_estimates(self):
        _, payload, aliases = await self.show_album()
        self.assertIn("album", aliases["fmalbum"])
        fields = {field.name: field.value for field in payload["embed"].fields}
        self.assertIn("1 Jan 2022 · Label", payload["embed"].description)
        self.assertIn("At least `1`", fields["Your listening"])
        self.assertIn("10.0%", fields["Your listening"])
        self.assertRegex(fields["Your listening"], r"~.+ listened")
        self.assertIsNone(payload["embed"].footer.text)
        self.assertIsNone(payload["embed"].timestamp)
        self.assertEqual(
            [item.label for item in payload["view"].children],
            ["Tracks", "Cover", "Listeners"],
        )

    async def test_album_tracks_button_lists_tracks_privately(self):
        ctx, payload, _ = await self.show_album()
        interaction = NS(user=ctx.author, response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()))
        await payload["view"].send_entries(interaction, "tracks")
        tracks = interaction.followup.send.await_args.kwargs
        self.assertTrue(tracks["ephemeral"])
        self.assertEqual(tracks["embed"].author.name, "Album tracks")
        self.assertIn("`01`  Song · `3:00`", tracks["embed"].description)
        self.assertEqual(tracks["embed"].url, "https://www.last.fm/music/Example/Record")

    def test_rank_label_is_drawn_over_bright_artwork(self):
        source = BytesIO()
        Image.new("RGB", (144, 144), "white").save(source, format="PNG")
        with Image.open(chart_image([source.getvalue()], 2, "#AF4120")) as collage:
            self.assertEqual(collage.getpixel((60, 45)), (255, 255, 255))
            pixels = set(collage.crop((12, 13, 50, 34)).get_flattened_data())
            self.assertIn((20, 16, 16), pixels)
            self.assertTrue(any(r > 225 and g > 225 and b > 225 for r, g, b in pixels))

    def test_collage_handles_missing_and_invalid_covers(self):
        from PIL import Image

        with Image.open(chart_image([None, b"invalid"], 2, "#AF4120")) as image:
            self.assertEqual(image.size, (450, 228))
            self.assertEqual(image.getpixel((7, 7)), (175, 65, 32))
