import importlib.util
import io
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from PIL import Image, ImageDraw

from database.database_backups import backup
from database.storage import DATABASE, _connection
from security import image_classifier, image_safety as s
from tests import test_image_safety as basics

HERE = importlib.util.find_spec("numpy") is not None
if HERE:
    from security.federal import Engine, ModelUnavailable
    from security.strict_check import StrictEngine
REASON = "numpy (config/requirements-image.txt) isn't installed here."


def striped(colour, second, size=(320, 240)):
    image = Image.new("RGB", size, colour)
    draw = ImageDraw.Draw(image)
    for at in range(0, size[0], 40):
        draw.polygon([(at, 0), (at + 12, 0), (at + 30, size[1]), (at + 18, size[1])], fill=second)
    return image


RED, BLUE = striped((255, 0, 0), (255, 60, 0)), striped((0, 0, 160), (0, 60, 200))


def saved(*frames, kind=None):
    out = io.BytesIO()
    more = {"save_all": True, "append_images": frames[1:], "duration": 40} if len(frames) > 1 else {}
    frames[0].save(out, kind or ("GIF" if more else "PNG"), **more)
    return out.getvalue()


class ByRed:
    def __init__(self, score, side=224, category="nsfw"):
        self.score, self.side, self.category, self.categories = score, side, category, ("nsfw", "gore")

    def available(self):
        return True

    def classify(self, picture):
        red = picture.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))[0] > 128
        return dict.fromkeys(self.categories, 0.0) | {self.category: self.score if red else 0.0}


@unittest.skipUnless(HERE, REASON)
class EngineCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        basics.PilotTests.setUp(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.use(ByRed(0.99))

    def use(self, first, *second):
        if hasattr(self, "checks"):
            self.checks.close()
        self.checks = s.Classifier(root=self.root)
        self.addCleanup(self.checks.close)
        self.checks.engine = Engine(first, second, self.checks.store())
        self.checks.engine.close = lambda: None
        self.cog = s.ImageSafety(self.bot, self.checks)
        self.cog.ready = (s.time.monotonic(), True)
        self.checks.available = lambda: True

    async def post(self, data, kind="image/png", channel=None):
        self.review.send.reset_mock()
        message = basics.PilotTests.message(self, channel, kind=kind)
        message.reply = AsyncMock()
        message.attachments[0].read.return_value = data
        await self.cog.on_message(message)
        await basics.PilotTests.drain(self)
        self.reply = message.reply
        return self.review.send.await_args.kwargs["embed"] if self.review.send.await_args else None

    async def press(self, card, outcome):
        reviewer = NS(guild=self.guild, user=NS(id=50), message=NS(embeds=[card.copy()]),
                      response=NS(send_message=AsyncMock(), edit_message=AsyncMock()))
        await s.ReviewView(self.cog).record(reviewer, outcome)
        return reviewer.response.edit_message.await_args.kwargs["embed"].fields[-1].value

    async def answer(self, card, label):
        reviewer = NS(guild=self.guild, user=NS(id=50), message=NS(embeds=[card.copy()]),
                      response=NS(send_message=AsyncMock(), edit_message=AsyncMock()))
        button = next(item for item in s.LabelView(self.cog).children if item.custom_id == f"imagescan:label:{label}")
        await button.callback(reviewer)
        edited = reviewer.response.edit_message.await_args
        return edited and edited.kwargs["embed"].fields[-1].value

    def value(self, card, name):
        return next(item.value for item in card.fields if item.name == name)


class DecisionTests(EngineCase):
    async def test_a_late_frame_of_a_gif_is_found_and_named(self):
        card = await self.post(saved(*[striped((0, 0, 100 + 4 * at), (0, 60, 200)) for at in range(30)], RED, BLUE), "image/gif")
        self.assertEqual((card.title, self.value(card, "Confidence")), ("Possible NSFW", "99% · frame 31 of 32"))

    async def test_a_disagreement_tells_staff_but_never_punishes(self):
        self.use(ByRed(0.90), ByRed(0.60))
        self.settings[10][s.CONFIG].update(action="mute", seconds=600)
        with patch("security.auto_actions.punish", AsyncMock(return_value="Timed out")) as punish, \
             patch.object(s.ImageSafety, "remove", AsyncMock(return_value=(True, ""))) as remove:
            card = await self.post(saved(RED))
            punish.assert_not_awaited()
            remove.assert_not_awaited()
            self.assertIn("second opinions disagree", self.value(card, "Confidence"))
            self.assertIn("isn't sure", self.value(card, "Action"))
            self.use(ByRed(0.90), ByRed(0.95))
            await self.post(saved(RED))
            punish.assert_awaited_once()
            remove.assert_awaited_once()

    async def test_a_second_opinion_can_clear_a_false_alarm(self):
        self.use(ByRed(0.94), ByRed(0.10))
        self.assertIsNone(await self.post(saved(RED)))

    async def test_staff_only_hear_about_what_reaches_their_threshold(self):
        self.use(ByRed(0.90), ByRed(0.60))
        self.settings[10][s.CONFIG]["threshold"] = 0.95
        self.assertIsNone(await self.post(saved(RED)))

    async def test_graphic_content_has_its_own_threshold(self):
        self.use(ByRed(0.88, category="gore"))
        self.assertIsNone(await self.post(saved(RED)))
        with patch("security.image_safety.require_server_owner"):
            note = await self.cog.set_threshold_value(self.guild, 99, 80, "graphic")
        self.assertIn("NSFW flags from 85% confidence, and graphic ones from 80%", note)
        self.assertEqual((await self.post(saved(RED))).title, "Possible graphic violence")
        self.assertEqual([s.levels({}), s.levels({"threshold": 0.7}), s.levels({"threshold": 0.95})],
                         [(0.85, 0.90), (0.7, 0.90), (0.95, 0.95)])


class Named(ByRed):
    def __init__(self, name, score):
        super().__init__(score, 384)
        self.spec, self.asked = NS(name=name), 0

    def classify(self, picture):
        self.asked += 1
        return super().classify(picture)


class StrictTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.bot.application_id = s.DEVELOPMENT_APP
        self.models(0.96, 0.92)

    def models(self, strict, large, first=0.03):
        self.strict, self.large = Named("independent", strict), Named("large", large)
        self.use(ByRed(first), self.large, self.strict)
        self.checks.engine = StrictEngine(ByRed(first), (self.large, self.strict), self.checks.store())
        self.checks.engine.close = lambda: None

    async def test_a_picture_the_first_model_missed_is_found_on_beta(self):
        self.assertEqual((await self.post(saved(RED))).title, "Possible NSFW")
        self.assertIsNone(await self.post(saved(BLUE)))

    async def test_production_checks_pictures_exactly_as_before(self):
        self.bot.application_id = 1547018483940982844
        self.assertIsNone(await self.post(saved(RED)))
        self.assertEqual((self.strict.asked, self.large.asked), (0, 0))

    async def test_persona_pictures_on_beta_are_checked_as_before(self):
        self.assertEqual(self.checks.scan(saved(RED)).decision, "clear")
        self.assertEqual(self.strict.asked, 0)

    async def test_the_strict_model_alone_tells_staff_but_never_punishes(self):
        self.models(0.96, 0.05)
        self.settings[10][s.CONFIG].update(action="mute", seconds=600)
        with patch("security.auto_actions.punish", AsyncMock(return_value="Timed out")) as punish:
            card = await self.post(saved(RED))
            punish.assert_not_awaited()
        self.assertIn("second opinions disagree", self.value(card, "Confidence"))

    async def test_a_mild_suspicion_the_others_dont_share_is_cleared(self):
        self.models(0.60, 0.05)
        self.assertIsNone(await self.post(saved(RED)))

    async def test_it_does_nothing_without_another_model_to_ask(self):
        self.checks.engine.second = (self.strict,)
        self.assertIsNone(await self.post(saved(RED)))
        self.assertEqual(self.strict.asked, 0)

    async def test_long_gifs_get_at_most_three_strict_looks(self):
        self.models(0.96, 0.92)
        frames = [striped((0, 5 * at, 90 * at % 256), (0, 70 * at % 256, 40 * at % 256), (96, 72)) for at in range(20)]
        self.assertIsNone(await self.post(saved(*frames), "image/gif"))
        self.assertEqual((self.strict.asked, self.large.asked), (3, 0))

    async def test_a_strict_model_that_fails_leaves_the_usual_check_working(self):
        self.strict.classify = lambda picture: (_ for _ in ()).throw(ModelUnavailable("broken"))
        with self.assertLogs("federal", "WARNING"):
            result = self.checks.scan(saved(RED), "10", strict=True)
        self.assertEqual((result.decision, result.second_scores), ("clear", None))

    async def test_the_test_channel_shows_the_strict_score(self):
        self.models(0.40, 0.05)
        self.settings[10][s.CONFIG]["test_channel"] = 1
        await self.post(saved(RED))
        self.assertIn("NSFW `3%`", self.reply.await_args.args[0])
        self.assertIn("Second opinion: NSFW `40%`", self.reply.await_args.args[0])


def troubled(folder):
    class Troubled(ByRed):
        def classify(self, picture):
            _, green, blue = picture.getpixel((0, 0))
            if green > 200:
                time.sleep(600)
            if blue > 200:
                os._exit(3)
            return super().classify(picture)

    return Engine(Troubled(0.99))


class IsolationTests(EngineCase):
    def use(self, *_):
        super().use(ByRed(0.99))
        with patch.object(self.checks, "available", lambda: True), patch.object(image_classifier, "checker", troubled):
            self.engine = self.checks.engine = None
            self.engine = self.checks.start()

    async def test_a_picture_that_hangs_or_crashes_is_skipped_and_the_next_is_checked(self):
        hangs, crashes = (saved(Image.new("RGB", (64, 64), colour)) for colour in ("#00ff00", "#0000ff"))
        self.assertIsNotNone(await self.post(saved(RED)))
        with self.assertLogs("federal", "ERROR"):
            self.engine.seconds = 1
            self.assertIsNone(await self.post(hangs))
            self.engine.seconds = 30
            self.assertIsNone(await self.post(crashes))
        self.assertIsNotNone(await self.post(saved(RED)))
        numbers = await self.cog.numbers(10)
        self.assertEqual((numbers["scanned"], numbers["skipped"]), (2, 2))

    async def test_closing_the_bot_ends_the_worker_process(self):
        await self.post(saved(BLUE))
        process = self.engine.idle.queue[-1].process
        self.assertIsNone(process.poll())
        self.checks.close()
        self.assertIsNotNone(process.poll())

    def test_a_worker_loads_the_image_check_and_not_the_whole_bot(self):
        code = ("import sys; from security.image_classifier import checker, MODELS; checker(MODELS); "
                "print([name for name in ('discord', 'bot', 'aiohttp') if name in sys.modules])")
        shown = subprocess.run([sys.executable, "-B", "-c", code], cwd=image_classifier.RUNTIME.parent,
                               capture_output=True, text=True, timeout=60)
        self.assertEqual((shown.stdout.strip(), shown.returncode), ("[]", 0), shown.stderr)


class CoverageTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.long = [striped((0, 5 * at % 256, 90 * at % 256), (0, 70 * at % 256, 40 * at % 256), (96, 72)) for at in range(80)]

    async def test_an_uncovered_gif_with_nothing_found_never_alerts_staff(self):
        result = self.checks.scan(saved(*self.long), "10")
        self.assertEqual((result.decision, image_classifier.concerning(result)), ("incomplete", False))
        self.assertIsNone(await self.post(saved(*self.long), "image/gif"))
        self.assertIn("Not every frame was covered", self.cog.scores_text(result))

    async def test_a_suspicion_nobody_looked_at_twice_says_so(self):
        reds = [striped((255, 0, 0), (0, 80 * at % 256, 50 * at % 256)) for at in range(5)]
        self.use(ByRed(0.90), ByRed(0.10))
        card = await self.post(saved(*reds), "image/gif")
        self.assertIn("no second opinion on this frame", self.value(card, "Confidence"))
        self.assertIn("isn't sure", self.value(card, "Action"))


class MemoryTests(EngineCase):
    async def test_a_dismissed_image_is_not_flagged_again_even_after_a_restart(self):
        card = await self.post(saved(RED))
        self.assertTrue(card.footer.text.startswith("Image scanning by Federal"))
        self.assertIn("won't be flagged here again", await self.press(card, "dismissed"))
        self.use(ByRed(0.99))
        for copy in (saved(RED), saved(RED.resize((200, 150)), kind="JPEG")):
            self.assertIsNone(await self.post(copy))
        self.assertEqual((await self.cog.overview(self.guild)).footer.text, "Image scanning by Federal")
        numbers = await self.cog.numbers(10)
        self.assertEqual([numbers[name] for name in ("scanned", "alerts", "dismissed", "repeats")], [3, 1, 1, 2])
        self.assertIn("3 checked · 1 sent to staff · 1 not a problem", self.value(await self.cog.overview(self.guild), "So far"))
        self.assertEqual(self.checks.scan(saved(RED), "11").decision, "flagged")

    async def test_staff_can_change_their_mind_about_a_confirmed_image(self):
        await self.press(await self.post(saved(RED)), "confirmed")
        card = await self.post(saved(RED))
        self.assertEqual(self.value(card, "Confidence"), "Staff flagged this image before")
        await self.press(card, "dismissed")
        self.assertIsNone(await self.post(saved(RED)))

    async def test_old_cards_without_a_fingerprint_still_count(self):
        card = discord.Embed(title="Possible NSFW").set_footer(text="user:5 · channel:1")
        self.assertNotIn("again", await self.press(card, "dismissed"))
        self.assertEqual((await self.cog.numbers(10))["dismissed"], 1)

    async def test_reset_and_leaving_delete_only_that_server(self):
        for forget in (lambda: s.ImageSafety.reset.callback(self.cog, self.owner), lambda: self.cog.on_guild_remove(self.guild)):
            self.owner = NS(guild=self.guild, author=NS(id=99), send=AsyncMock())
            await self.press(await self.post(saved(RED)), "dismissed")
            self.checks.scan(saved(RED), "11")
            await forget()
            self.assertEqual((await self.cog.numbers(10))["scanned"], 0)
            self.assertGreater(self.checks.stats("11")["scanned"], 0)
        self.assertIsNotNone(await self.post(saved(RED)))

    async def test_the_beta_test_channel_keeps_separate_records(self):
        self.bot.application_id = s.DEVELOPMENT_APP
        self.settings[10][s.CONFIG]["test_channel"] = 7
        self.channels[7] = test = basics.Channel(7)
        calm = [striped((0, 0, 100 + at % 2 * 9), (0, 60, 200)) for at in range(6)]
        self.assertIn("2 of 6 frames checked. The others look the same",
                      self.value(await self.post(saved(*calm), "image/gif", test), "Scores"))
        card = await self.post(saved(RED, BLUE), "image/gif", test)
        self.assertTrue(self.value(card, "Scores").endswith("1 of 2 frames checked"))
        await self.answer(card, "safe")
        again = await self.post(saved(RED, BLUE), "image/gif", test)
        self.assertIn("NSFW `99%`", self.value(again, "Scores"))
        self.assertEqual(self.value(again, "Answered before"), "Safe")
        self.assertEqual((await self.cog.numbers(10))["scanned"], 0)
        self.assertIsNotNone(await self.post(saved(RED)))


class TestChannelTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.bot.application_id = s.DEVELOPMENT_APP
        self.settings[10][s.CONFIG]["test_channel"] = 7
        self.channels[7] = self.test = basics.Channel(7, nsfw=True)

    async def test_answers_are_saved_for_images_it_missed_too(self):
        self.assertEqual(await self.answer(await self.post(saved(BLUE), channel=self.test), "nsfw"),
                         "NSFW · Federal missed it · <@50>")
        card = await self.post(saved(RED), channel=self.test)
        self.assertIn("false alarm", await self.answer(card, "safe"))
        self.assertIn("Federal was right", await self.answer(card, "nsfw"))
        test_field = self.value(await self.cog.overview(self.guild), "Test channel (beta only)")
        self.assertIn("Answers: 1 right · 1 missed", test_field)
        with _connection(self.root) as db:
            rows = db.execute("SELECT label, found, scores FROM image_tests ORDER BY rowid").fetchall()
        self.assertEqual([row[:2] for row in rows], [("nsfw", None), ("nsfw", "nsfw")])
        self.assertIn('"nsfw": 0.99', rows[1][2])

    async def test_answers_go_when_the_server_forgets_or_time_runs_out(self):
        for forget in (lambda: self.cog.forget(10), lambda: self.later(image_classifier.KEEP_TESTS + 5)):
            card = await self.post(saved(RED), channel=self.test)
            await self.answer(card, "nsfw")
            await forget()
            self.assertEqual(self.checks.answers("10:test"), {})
            self.assertIsNone(await self.answer(card, "nsfw"))

    async def later(self, seconds):
        now = time.time()
        with patch.object(image_classifier.time, "time", return_value=now + seconds):
            self.checks.tidy()

    async def test_only_reviewers_of_that_channel_can_answer(self):
        card = await self.post(saved(RED), channel=self.test)
        self.guild.get_member = lambda _: None
        self.assertIsNone(await self.answer(card, "nsfw"))
        self.assertEqual(self.checks.answers("10:test"), {})


class RecordTests(EngineCase):
    async def test_the_usual_backup_includes_what_staff_decided(self):
        await self.press(await self.post(saved(RED)), "dismissed")
        copy = backup(self.root, date(2026, 12, 27))
        with closing(sqlite3.connect(copy)) as db:
            self.assertEqual(db.execute("SELECT scope, correct FROM federal_pictures").fetchall(), [("10", 0)])
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (1,))

    async def test_checks_carry_on_when_records_cannot_be_saved(self):
        broken = sqlite3.OperationalError("locked")
        with patch.object(self.checks, "count", side_effect=broken), self.assertLogs(s.log, "WARNING"):
            self.assertIsNotNone(await self.post(saved(RED)))
        with patch.object(self.checks, "stats", side_effect=broken), self.assertLogs(s.log, "WARNING"):
            self.assertEqual(self.value(await self.cog.overview(self.guild), "So far"), "Nothing checked yet")

    async def test_nothing_is_written_without_a_server(self):
        self.checks.scan(saved(RED))
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT (SELECT COUNT(*) FROM federal_pictures) + (SELECT COUNT(*) FROM federal_counts)")
                             .fetchone(), (0,))
        self.assertTrue((self.root / DATABASE).is_file())

    def test_the_model_from_before_federal_still_works(self):
        with patch.object(image_classifier, "EARLIER_MODEL", self.root / "old.onnx"), \
             patch.object(image_classifier, "MODELS", self.root / "none"):
            first, second = image_classifier.models(self.root / "none")
            self.assertEqual(first.path, self.root / "old.onnx")
            self.assertEqual([model.available() for model in second], [False, False])


if __name__ == "__main__":
    unittest.main()
