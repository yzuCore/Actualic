"""The Citrus Executor app and its orange, driven headless."""

import asyncio
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

NEEDED = ("textual", "numpy", "lupa")


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ("numpy", "rich")), "needs numpy")
class OrangeTests(unittest.TestCase):
    def test_every_mood_fills_odd_sizes_exactly(self):
        from citrus.orange import draw

        for mood in ("idle", "busy", "happy", "oops", "wink"):
            for width, height in ((7, 5), (31, 13), (46, 21)):
                with self.subTest(mood=mood, size=(width, height)):
                    rows = draw(width, height, 3.3, mood, 0.5)
                    self.assertEqual(len(rows), height)
                    self.assertTrue(all(len(row.plain) == width for row in rows))

    def test_the_orange_has_a_face_and_drips_when_hurt(self):
        from citrus.orange import draw

        idle = "\n".join(row.plain for row in draw(46, 21, 1.0))
        self.assertIn("█", idle)
        hurt = "\n".join(row.plain for row in draw(46, 21, 1.0, "oops", 1.0))
        self.assertIn("x", hurt)
        self.assertNotIn("█", hurt)

    def test_moods_wear_off_after_a_while(self):
        from citrus.orange import Orange

        orange = Orange()
        orange.feel("happy", 10.0)
        self.assertEqual(orange.current(10.5)[0], "happy")
        self.assertEqual(orange.current(20.0)[0], "idle")


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in NEEDED), "needs textual, numpy and lupa")
class SplashTests(unittest.TestCase):
    def test_the_logo_is_square_and_drawn_in_half_blocks(self):
        from citrus.executor import logo
        from citrus.logo import PIXELS, SIZE

        self.assertEqual((len(PIXELS), {len(row) for row in PIXELS}), (SIZE, {SIZE * 6}))
        rows = logo().plain.split("\n")
        self.assertEqual(len(rows), SIZE // 2)
        self.assertTrue(set("".join(rows)) <= {" ", "▀", "▄"})

    def test_the_splash_shows_the_logo_then_gives_way(self):
        from citrus.executor import Executor, Splash

        async def go():
            app = Executor(reduced_motion=True, splash=True)
            async with app.run_test(size=(100, 32)) as pilot:
                await pilot.pause(0.2)
                first = isinstance(app.screen, Splash)
                await pilot.press("space")
                await pilot.pause(0.2)
                return first, isinstance(app.screen, Splash)

        self.assertEqual(asyncio.run(go()), (True, False))


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in NEEDED), "needs textual, numpy and lupa")
class ExecutorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.here = os.getcwd()
        os.chdir(folder.name)
        self.addCleanup(os.chdir, self.here)

    def drive(self, steps):
        from citrus.executor import Executor

        async def go():
            app = Executor(reduced_motion=True)
            async with app.run_test(size=(160, 50)) as pilot:
                await pilot.pause(0.2)
                return await steps(app, pilot)

        return asyncio.run(go())

    @staticmethod
    def console(app):
        return "\n".join(line.text for line in app.query_one("#console").lines)

    @staticmethod
    async def until(pilot, ready):
        for _ in range(150):
            await pilot.pause(0.03)
            if ready():
                return True
        return False

    def test_executing_attaches_first_and_shows_the_reply_and_stores(self):
        async def steps(app, pilot):
            tally = next(s for s in app.scripts if s.name == "tally.lua")
            app._show(tally)
            app.query_one("#words").value = "5"
            await pilot.press("f5")
            await self.until(pilot, lambda: "done in" in self.console(app))
            await pilot.press("f5")
            await self.until(pilot, lambda: self.console(app).count("done in") == 2)
            return self.console(app), tally.store, app.orange.mood, str(app.query_one("#status").render())

        shown, store, mood, status = self.drive(steps)
        self.assertIn("🍊 Tally: 10", shown)
        self.assertEqual(store, {"total": 10})
        self.assertEqual(mood, "happy")
        self.assertIn("attached", status)

    def test_a_broken_script_hurts_the_orange_and_says_why(self):
        async def steps(app, pilot):
            await pilot.press("ctrl+n")
            app.query_one("#code").text = "command { name = 'oops', run = function(ctx) error('no juice') end }"
            await pilot.press("f5")
            await self.until(pilot, lambda: "✖" in self.console(app))
            return self.console(app), app.orange.mood

        shown, mood = self.drive(steps)
        self.assertIn("no juice", shown)
        self.assertEqual(mood, "oops")

    def test_only_saved_scripts_that_ran_well_go_on_the_bot(self):
        from citrus.link import LinkError

        class Bot:
            name, sent, taken = "Actualic", [], []

            def send(self, name, text):
                self.sent.append((name, text))
                if "clash" in text:
                    raise LinkError("Actualic says: toss is already a Citrus command, so it was skipped.")
                return ["done"]

            def remove(self, name):
                self.taken.append(name)

        async def steps(app, pilot):
            bot = app.link = Bot()
            code = app.query_one("#code")

            async def execute(text, words, save=True):
                app.action_clear()
                code.text = text
                await pilot.pause(0.05)
                if save:
                    await pilot.press("ctrl+s")
                    await pilot.pause(0.05)
                await pilot.press("f5")
                self.assertTrue(await self.until(pilot, lambda: words in self.console(app)), self.console(app))

            app._show(next(s for s in app.scripts if s.name == "toss.lua"))
            await pilot.press("f5")
            await self.until(pilot, lambda: "done in" in self.console(app))
            self.assertEqual(bot.sent, [], "examples stay on the computer")
            await pilot.press("ctrl+n")
            good = 'command { name = "done", run = function(ctx) ctx:reply("done") end }'
            await execute(good, "save it", save=False)
            await execute("command { name = 'bad', run = function(ctx) error('no') end }", "✖")
            self.assertEqual(bot.sent, [], "unsaved and failing scripts aren't sent")
            await execute(good, "live on")
            self.assertIn("citrus done", self.console(app))
            await execute(good, "done in")
            self.assertEqual(len(bot.sent), 1, "the same text isn't sent twice")
            await execute(good + " -- clash", "already a Citrus command")
            await pilot.press("f8")
            self.assertTrue(await self.until(pilot, lambda: "off Actualic" in self.console(app)))
            return bot

        bot = self.drive(steps)
        self.assertEqual(bot.sent[0][0], "fresh-1.lua")
        self.assertEqual(bot.taken, ["fresh-1.lua"])

    def test_saving_an_example_makes_your_own_copy(self):
        async def steps(app, pilot):
            toss = next(s for s in app.scripts if s.name == "toss.lua")
            app._show(toss)
            app.query_one("#code").text = toss.text + "\n-- mine now\n"
            await pilot.press("ctrl+s")
            await pilot.pause(0.1)
            return toss.changed, app.current.path

        example_changed, saved = self.drive(steps)
        self.assertFalse(example_changed)
        self.assertEqual(saved, Path("scripts") / "toss.lua")
        self.assertTrue(Path("scripts/toss.lua").read_text(encoding="utf-8").endswith("-- mine now\n"))


if __name__ == "__main__":
    unittest.main()
