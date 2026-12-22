"""Actualic Wrapped: recap accuracy, discoveries, artwork cards and the page selector."""

import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

from PIL import Image

from database.storage import _connection
from lastfm import wrapped_card
from lastfm.lastfm_client import LastFmError
from lastfm.listening import prepare
from lastfm.wrapped import PERIODS, WrappedView, period_label, recap, register_wrapped

DAY = 86400
START = int(datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp())  # A Sunday.
END = START + 7 * DAY


def cover(colour):
    output = BytesIO()
    Image.new("RGB", (300, 300), colour).save(output, "PNG")
    return output.getvalue()


class WrappedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2])
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        with _connection(self.root) as db:
            prepare(db)
            db.execute("INSERT INTO fm_participants VALUES('3','listener',?,?,0,'epoch')", (END, END))
            db.execute("INSERT INTO fm_reconciled VALUES('3','epoch')")
            db.executemany("INSERT INTO fm_listens VALUES(?,?,?,?,?,?)", [
                ("3", START - 40 * DAY, "aurora", "runaway", "all my demons", 4),  # Before the week.
                ("3", START + 3600 * 9, "aurora", "runaway", "all my demons", 2),  # Sunday 09:00.
                ("3", START + DAY + 3600 * 21, "aurora", "cure for me", "the gods we can touch", 1),
                ("3", START + 2 * DAY, "sigur rós", "hoppípolla", "takk...", 3),  # New this week.
                ("3", START + 2 * DAY + 60, "sigur rós", "glósóli", "takk...", 1),
                ("4", START + DAY, "someone else", "song", "", 50),
            ])
            db.executemany("INSERT INTO fm_names VALUES('3',?,?,?)", [
                ("artist", "aurora", "AURORA"), ("artist", "sigur rós", "Sigur Rós"),
                ("track", "hoppípolla", "Hoppípolla"), ("album", "takk...", "Takk..."),
            ])

    def test_recap_counts_only_this_member_with_original_names(self):
        data = recap(self.root, 3, START, END, "week")
        self.assertEqual(data["total"], 7)
        self.assertEqual(data["unique"], {"artists": 2, "albums": 3, "tracks": 4})
        self.assertEqual(data["top"]["artists"], [("Sigur Rós", 4), ("AURORA", 3)])
        self.assertEqual(data["top"]["tracks"][0], ("Sigur Rós", "Hoppípolla", 3))
        self.assertEqual(data["top"]["albums"][0], ("Sigur Rós", "Takk...", 4))
        # Stored names without a saved capitalisation fall back to the indexed form.
        self.assertIn(("AURORA", "runaway", 2), data["top"]["tracks"])
        self.assertEqual(sum(data["weekdays"]), 7)
        self.assertEqual(sum(data["hours"]), 7)
        self.assertEqual(data["weekdays"][6], 2)  # Sunday, with Monday first.
        self.assertEqual((data["hours"][9], data["hours"][21]), (2, 1))
        self.assertEqual([label for label, _ in data["timeline"]][:2], ["Sun", "Mon"])
        self.assertEqual(sum(plays for _, plays in data["timeline"]), 7)
        self.assertAlmostEqual(data["daily_average"], 1.0)
        self.assertIsNone(recap(self.root, 4, START, END, "week"))

    def test_discoveries_mean_first_ever_listens_and_need_a_complete_history(self):
        found = recap(self.root, 3, START, END, "week")["discoveries"]
        self.assertEqual((found["artists"], found["tracks"], found["plays"]), (1, 3, 4))
        self.assertEqual(found["top"], [("Sigur Rós", 4)])
        self.assertIsNone(recap(self.root, 3, 0, END, "all")["discoveries"])
        with _connection(self.root) as db:
            db.execute("UPDATE fm_participants SET partial=1 WHERE member='3'")
        self.assertIsNone(recap(self.root, 3, START, END, "week")["discoveries"])

    def test_all_time_starts_at_the_first_listen_and_buckets_by_year(self):
        data = recap(self.root, 3, 0, END, "all")
        self.assertEqual(data["start"], START - 40 * DAY)
        self.assertEqual(data["total"], 11)
        self.assertEqual(data["timeline"], [("2026", 11)])
        self.assertTrue(period_label(data).startswith("All time · since January 2026"))
        year = recap(self.root, 3, int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()), END, "year")
        self.assertEqual([label for label, _ in year["timeline"]], ["Jan", "Feb", "Mar"])

    def test_cards_render_with_and_without_artwork(self):
        data = {**recap(self.root, 3, START, END, "week"), "label": "Week"}
        for image in (
            wrapped_card.overview(data, 0xAF4120, [cover((200, 40, 40)), b"not an image"]),
            wrapped_card.overview(data, 0x000000, []),
            wrapped_card.patterns(data, 0x5A2D91),
        ):
            with Image.open(image) as picture:
                self.assertEqual(picture.format, "PNG")
                self.assertEqual(picture.width, 1200)
        # Very dark accents are lifted so bars stay visible on the dark card.
        red, green, blue = wrapped_card.readable_accent(0x050505)
        self.assertGreaterEqual((max(red, green, blue) + min(red, green, blue)) / 510, 0.44)
        self.assertEqual(wrapped_card.readable_accent(0xFFD263), (0xFF, 0xD2, 0x63))

    def service(self):
        participant = Mock(return_value=("listener", END, END, 0, "epoch"))
        generation = object()
        return NS(
            root=self.root, account=lambda _: "listener", generation=lambda _: generation,
            require_generation=Mock(), settings=lambda _: {"color": "auto"},
            embed_colour=lambda settings, colour=None: colour or 0x5A2D91,
            write_lock=asyncio.Lock(),
            request=AsyncMock(return_value={"album": {"image": [
                {"#text": "https://lastfm.freetls.fastly.net/i/u/300x300/a.png", "size": "extralarge"}]}}),
            artwork_colours=NS(download=AsyncMock(return_value=cover((20, 120, 200))),
                               get=AsyncMock(return_value=0x1478C8)),
            index=NS(read_participant=participant),
        )

    async def test_command_sends_a_private_recap_with_pages(self):
        callbacks = {}

        def register(name, *args, **kwargs):
            def decorate(callback):
                callbacks[name] = callback
                return callback
            return decorate

        service = self.service()
        register_wrapped(register, service)
        author = NS(id=3, send=AsyncMock())
        ctx = NS(author=author, send=AsyncMock(), clean_prefix="?")
        moment = datetime.fromtimestamp(END, timezone.utc)
        with patch("lastfm.wrapped.datetime") as clock:
            clock.now.return_value = moment
            clock.fromtimestamp = datetime.fromtimestamp
            clock.side_effect = datetime
            await callbacks["wrapped"](ctx, "week")
        sent = author.send.await_args.kwargs
        self.assertEqual(sent["embed"].image.url, "attachment://wrapped-overview.png")
        self.assertEqual(sent["files"][0].filename, "wrapped-overview.png")
        self.assertEqual(sent["embed"].colour.value, 0x1478C8)  # From the top album's artwork.
        self.assertEqual(ctx.send.await_args.args[0], "📬 Sent your Wrapped recap by DM.")
        view = sent["view"]
        self.assertEqual([o.value for o in view.picker.options],
                         ["overview", "artists", "albums", "tracks", "patterns", "discoveries"])
        view.stop()
        with self.assertRaisesRegex(LastFmError, "week, month, year or all"):
            await callbacks["wrapped"](ctx, "decade")
        self.assertEqual({PERIODS[name] for name in ("lifetime", "overall", "alltime")}, {"all"})

    async def test_pages_switch_and_stale_recaps_refuse(self):
        service = self.service()
        data = recap(self.root, 3, START, END, "week")
        ctx = NS(author=NS(id=3))
        view = WrappedView(ctx, service, data, 0x5A2D91, [], service.generation(3))

        async def press(value):
            interaction = NS(user=NS(id=3), response=NS(edit_message=AsyncMock(), send_message=AsyncMock()))
            with patch.object(type(view.picker), "values", new_callable=PropertyMock, return_value=[value]):
                await view.choose(interaction)
            return interaction

        interaction = await press("artists")
        page = interaction.response.edit_message.await_args.kwargs
        self.assertIn("**Sigur Rós** · 4 plays · 57%", page["embed"].description)
        self.assertEqual(page["attachments"], [])
        page = (await press("patterns")).response.edit_message.await_args.kwargs
        self.assertEqual(page["attachments"][0].filename, "wrapped-patterns.png")
        self.assertEqual([o.default for o in view.picker.options][4], True)
        interaction = await press("discoveries")
        self.assertIn("**1** new artists · **3** new tracks",
                      interaction.response.edit_message.await_args.kwargs["embed"].description)
        # After opting out (or relinking), the old recap stops instead of showing data.
        service.index.read_participant.return_value = None
        interaction = await press("tracks")
        interaction.response.edit_message.assert_not_awaited()
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])
        self.assertTrue(view.is_finished())


if __name__ == "__main__":
    unittest.main()
