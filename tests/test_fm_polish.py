from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from database.storage import load_json, save_json
from lastfm.lastfm_client import LastFmError
from lastfm.lastfm_features import LastFmFeatures
from lastfm.music_profiles import chart_image, choose_art, register_profiles
from management import operations
from security.quarantine_features import QuarantineManager


class PolishTests(unittest.IsolatedAsyncioTestCase):
    def test_versioned_process_keeps_exact_entrypoint_matching(self):
        bogus = NS(
            info={"name": "python3.14"},
            cwd=lambda: str(operations.ROOT.parent),
            cmdline=lambda: ["python3.14", "bot.py"],
        )
        correct = NS(
            info={"name": "python3.14.exe"},
            cwd=lambda: str(operations.ROOT),
            cmdline=lambda: ["python3.14", "bot.py"],
        )
        with patch.object(
            operations.psutil, "process_iter", return_value=[bogus, correct]
        ):
            self.assertIs(operations.bot_process(), correct)

    async def test_quarantine_retention_preserves_all_unfinished_and_legacy_records(
        self,
    ):
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            root = Path(tmp)
            manager = QuarantineManager(None, root, None)
            now = datetime.now(timezone.utc)
            old = (now - timedelta(days=100)).isoformat()
            manager.state.put(
                1,
                {
                    "members": {"7": {"status": "release_partial", "released_at": old}},
                    "released": {
                        "old": {"status": "released", "released_at": old},
                        "new": {"status": "released", "released_at": now.isoformat()},
                        "legacy": {"reason": "old format"},
                        "bad": {"status": "released", "released_at": None},
                    },
                },
            )
            await manager.prune_releases(1, days=90)
            data = load_json(root / "quarantine_state.json")["1"]
            self.assertEqual(set(data["released"]), {"new", "legacy", "bad"})
            self.assertIn("7", data["members"])
            await manager.prune_releases(2, days=0)
            self.assertEqual(manager.retention_days(2), 0)

    async def test_legacy_authorization_requires_matching_protected_session(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            root = Path(tmp)
            users = {"1": {"verified": True, "lastfm_username": "tester"}}
            save_json(root / "user_data.json", users)
            service = LastFmFeatures(
                None, root, Mock(), AsyncMock(), lambda: users, Mock()
            )
            service.sessions = NS(
                get=Mock(side_effect=LastFmError("Missing local session"))
            )
            with self.assertRaisesRegex(LastFmError, r"\.fmlogin"):
                await service.index.participation(1, True, prefix=".")
            self.assertNotIn("authenticated", users["1"])
            service.sessions.get.side_effect = None
            service.sessions.get.return_value = "private-fixture-key"
            await service.index.participation(1, True)
            service.sessions.get.assert_called_with(1, "tester")
            self.assertTrue(load_json(root / "user_data.json")["1"]["authenticated"])
            self.assertIsNotNone(service.index.read_participant(1))

    async def test_artwork_falls_back_and_accepts_black_image_colour(self):
        base = "https://lastfm-img.freetls.fastly.net/i/u/300x300/"
        urls = [base + "small.jpg", base + "bad.jpg", "https://invalid.example/no.jpg"]
        colour = AsyncMock(side_effect=[None, 0])
        result = await choose_art(
            NS(artwork_colours=NS(get=colour)), [{"#text": u} for u in urls]
        )
        self.assertEqual(result, (urls[0], 0))
        self.assertEqual(
            [call.args[0] for call in colour.call_args_list], [urls[1], urls[0]]
        )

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
        self.assertIn("0% overlap", embed.description)
        self.assertEqual(len(embed.fields), 2)

    async def test_album_card_only_displays_provided_metadata_and_labels_estimates(
        self,
    ):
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
        self.assertIn("album", aliases["fmalbum"])
        ctx = NS(author=NS(id=1), guild=None, send=AsyncMock())
        await callbacks["fmalbum"](ctx, query="Example | Record")
        payload = ctx.send.await_args.kwargs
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
        interaction = NS(user=ctx.author, response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()))
        await payload["view"].send_entries(interaction, "tracks")
        tracks = interaction.followup.send.await_args.kwargs
        self.assertTrue(tracks["ephemeral"])
        self.assertEqual(tracks["embed"].author.name, "Album tracks")
        self.assertIn("`01`  Song · `3:00`", tracks["embed"].description)
        self.assertEqual(tracks["embed"].url, "https://www.last.fm/music/Example/Record")
        payload["view"].stop()
