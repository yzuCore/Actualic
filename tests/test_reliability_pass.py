import asyncio
from collections import OrderedDict
from io import BytesIO
import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from PIL import Image
from core.command_ui import UsageError
from lastfm.artwork import ArtworkColours
from lastfm.music_profiles import chart_image
from security.ops_cog import StaffOperations
from security.security_features import QuarantineRecords


class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_notification_store_does_not_suppress_incidents(self):
        guild = NS(id=8, me=object(), get_channel=lambda _: None)
        ops = NS(
            config=lambda _: {"scam": {"enabled": True, "channel": "9"}},
            incident=AsyncMock(),
            optional_record=AsyncMock(),
            private=AsyncMock(),
        )
        cog = object.__new__(StaffOperations)
        cog.cooldowns = OrderedDict((i, 500) for i in range(4096))
        cog.scam_recent = OrderedDict()
        cog.ops = ops
        cog.feed = NS(match=lambda *args: "example.invalid")
        message = NS(
            guild=guild,
            author=NS(id=7, bot=False),
            webhook_id=None,
            channel=NS(id=10),
            id=11,
            content="fixture",
        )
        with patch.dict(os.environ, ACTUALIC_OPENPHISH="1"), patch(
            "security.ops_cog.monotonic", return_value=100
        ):
            await cog.scan(message)
            await cog.scan(message)
            message.id = 12
            await cog.scan(message)
        self.assertEqual(ops.incident.await_count, 2)
        self.assertEqual(ops.optional_record.await_count, 2)
        ops.private.assert_not_called()

    def test_scam_dedup_expires_and_evicts_oldest(self):
        cog = object.__new__(StaffOperations)
        cog.scam_recent = OrderedDict()
        with patch("security.ops_cog.SCAM_RECENT_LIMIT", 2), patch(
            "security.ops_cog.monotonic"
        ) as clock:
            clock.return_value = 100
            self.assertTrue(cog.first_scam_match((1, 1)))
            self.assertFalse(cog.first_scam_match((1, 1)))
            self.assertTrue(cog.first_scam_match((2, 1)))
            self.assertTrue(cog.first_scam_match((1, 2)))
            self.assertEqual(list(cog.scam_recent), [(2, 1), (1, 2)])
            clock.return_value = 160
            self.assertTrue(cog.first_scam_match((1, 2)))
            self.assertEqual(len(cog.scam_recent), 1)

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

    async def test_quarantine_view_refreshes_after_failed_confirmation(self):
        guild = NS(id=8, get_member=lambda _: None, get_channel=lambda _: None)
        manager = NS(
            releasing=set(),
            records=lambda _: {"7": {"status": "release_partial", "room_id": 91}},
            release=AsyncMock(side_effect=UsageError("Release is incomplete.")),
        )
        ctx = NS(guild=guild, author=NS(id=3))
        view = QuarantineRecords(ctx, manager)
        view.message = NS(edit=AsyncMock())
        view.selection = ("7", 91)
        interaction = NS(response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()))
        await view.release_selected.callback(interaction)
        manager.release.assert_awaited_once_with(
            ctx, 7, expected_room=91, reviewed=True
        )
        self.assertIn(
            "Release incomplete",
            view.message.edit.await_args.kwargs["embed"].description,
        )
        self.assertIn("incomplete", interaction.followup.send.await_args.args[0])
        self.assertTrue(view.release_selected.disabled)
        view.stop()

    def test_rank_label_is_drawn_over_bright_artwork(self):
        source = BytesIO()
        Image.new("RGB", (144, 144), "white").save(source, format="PNG")
        with Image.open(chart_image([source.getvalue()], 2, "#AF4120")) as collage:
            self.assertEqual(collage.getpixel((60, 45)), (255, 255, 255))
            pixels = set(collage.crop((12, 13, 50, 34)).get_flattened_data())
            self.assertIn((20, 16, 16), pixels)
            self.assertTrue(any(r > 225 and g > 225 and b > 225 for r, g, b in pixels))
