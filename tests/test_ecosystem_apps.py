import asyncio
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if find_spec("textual") is None:
    raise unittest.SkipTest("the console packages are optional")

from textual.app import App
from textual.screen import ModalScreen

from ecosystem.__main__ import main
from ecosystem.apps import kit, themes
from ecosystem.apps.kit_names import LINES, NAMES
from ecosystem.apps.open import make
from ecosystem.apps.prefs import Option, Prefs, look

ROOT = Path(__file__).resolve().parents[1]
KEYS = ("studio", *NAMES)


def opened(key, **settings):
    app = make(key, root=ROOT, sample=True)
    app.prefs.saved[key] = {"boot": "off", **settings}
    app.dress()
    return app


def drive(app, steps, size=(130, 42)):
    async def run():
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await steps(pilot)

    asyncio.run(run())


def page(app):
    return app.board.sheet.text()


class EveryAppTests(unittest.TestCase):
    def test_each_app_draws_at_every_window_size(self):
        async def steps(pilot):
            for size in ((150, 45), (80, 24), (62, 22), (40, 12)):
                await pilot.resize_terminal(*size)
                await pilot.pause()
                self.assertTrue(page(pilot.app).strip())
            self.assertIn("needs a window of", page(pilot.app))

        for key in KEYS:
            with self.subTest(app=key):
                drive(opened(key), steps)

    def test_help_settings_and_themes_work_in_every_app(self):
        async def steps(pilot):
            app = pilot.app
            await pilot.press("question_mark")
            self.assertIsInstance(app.screen, kit.HelpCard)
            await pilot.press("escape", "s")
            self.assertIsInstance(app.screen, kit.SettingsCard)
            before = app.pref(app.OWN[0].key)
            await pilot.press("right")
            if len(app.OWN[0].choices) > 1:
                self.assertNotEqual(app.pref(app.OWN[0].key), before)
            await pilot.press("escape", "t")
            self.assertEqual(app.pref("theme"), "phosphor")

        for key in KEYS:
            with self.subTest(app=key):
                drive(opened(key), steps)

    def test_a_last_tick_while_closing_does_no_harm(self):
        async def steps(pilot):
            await pilot.pause()

        for key in KEYS:
            with self.subTest(app=key):
                app = opened(key)
                drive(app, steps)
                self.assertEqual(app.screen_stack, [])
                app.step()
                app.each_second()

    def test_keys_never_reach_the_page_behind_a_panel(self):
        async def steps(pilot):
            app = pilot.app
            before = [dict(rule) for rule in app.rules]
            await pilot.press("question_mark", "x", "d", "n", "u", "delete")
            self.assertIsInstance(app.screen, kit.HelpCard)
            self.assertEqual(app.rules, before)

        drive(opened("composer"), steps)

    def test_apps_do_not_replace_parts_of_the_toolkit(self):
        allowed = {"BINDINGS", "CSS", "DEFAULT_CSS", "ENABLE_COMMAND_PALETTE", "title", "bell"}
        for key in KEYS:
            app = make(key, root=ROOT, sample=True)
            module = __import__(type(app).__module__, fromlist=["x"])
            for item in vars(module).values():
                base = App if isinstance(item, type) and issubclass(item, App) else (
                    ModalScreen if isinstance(item, type) and issubclass(item, ModalScreen) else None)
                if base and item.__module__ == module.__name__:
                    mine = {name for name in vars(item) if not name.startswith("_") and not name.startswith("can_focus")}
                    self.assertFalse({name for name in mine if hasattr(base, name)} - allowed, item.__name__)

    def test_every_app_has_its_own_look_and_settings(self):
        self.assertEqual(len({themes.HOUSE[key][3] for key in KEYS}), len(KEYS))
        self.assertEqual(set(LINES), set(KEYS))
        shared = {option.key for option in look("atlas")}
        for key in KEYS:
            own = make(key, root=ROOT, sample=True).OWN
            self.assertGreaterEqual(len(own), 4, key)
            self.assertFalse(shared & {option.key for option in own}, key)


class ThemeTests(unittest.TestCase):
    def test_words_stay_readable_in_every_theme_and_accent(self):
        for app in KEYS:
            for theme, _ in themes.names(app):
                for accent in themes.ACCENTS:
                    ink = themes.ink(app, theme, accent)
                    for tone in (ink.text, ink.dim, ink.faint, ink.accent, ink.second, ink.ok, ink.warn, ink.bad):
                        for surface in (ink.bg, ink.panel, ink.raised):
                            self.assertGreaterEqual(themes.contrast(tone, surface), 4.5, (app, theme, accent, tone))

    def test_badly_chosen_custom_colours_are_still_readable(self):
        ink = themes.ink("atlas", "custom", "theme", ("#101010", "#151515", "#121212", "#111111"))
        self.assertGreaterEqual(themes.contrast(ink.text, ink.raised), 4.5)
        self.assertGreaterEqual(themes.contrast(ink.accent, ink.raised), 4.5)


class PrefsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_choices_are_kept_for_each_app_by_itself(self):
        app = make("atlas", root=ROOT, sample=True, prefs_home=self.folder)
        app.set_pref(app.option["theme"], "amber")
        self.assertEqual(make("atlas", root=ROOT, sample=True, prefs_home=self.folder).pref("theme"), "amber")
        self.assertEqual(make("archive", root=ROOT, sample=True, prefs_home=self.folder).pref("theme"), "house")

    def test_two_open_apps_do_not_undo_each_others_choices(self):
        first, second = Prefs(self.folder), Prefs(self.folder)
        first.set("atlas", "theme", "ice")
        second.set("archive", "theme", "neon")
        self.assertEqual(Prefs(self.folder).saved, {"atlas": {"theme": "ice"}, "archive": {"theme": "neon"}})

    def test_a_damaged_file_or_unknown_choice_means_the_default(self):
        option = Option("fps", "Smoothness", ((24, "24"), (30, "30")), "")
        for text in ("{not json", "[]", '{"atlas": 4}', '{"atlas": {"fps": "lots"}}', '{"atlas": {"fps": true}}'):
            (self.folder / "apps.json").write_text(text, encoding="utf-8")
            self.assertEqual(Prefs(self.folder).get("atlas", option), 24)

    def test_one_look_can_be_shared_with_every_app(self):
        app = make("museum", root=ROOT, sample=True, prefs_home=self.folder)
        app.set_pref(app.option["theme"], "forest")
        app.share_look()
        saved = json.loads((self.folder / "apps.json").read_text(encoding="utf-8"))
        self.assertEqual({saved[key]["theme"] for key in KEYS}, {"forest"})


class FilmTests(unittest.TestCase):
    def test_every_film_draws_something_from_start_to_finish(self):
        for key in KEYS:
            film = make(key, root=ROOT, sample=True).film()
            with self.subTest(app=key):
                for size in ((100, 30), (60, 18)):
                    for part in (0.0, 0.3, 0.7, 1.0):
                        frame = film.frame(*size, film.seconds * part)
                        self.assertEqual(frame.chars.shape, (size[1], size[0]))
                self.assertGreater((film.frame(100, 30, film.seconds * 0.7).chars != " ").sum(), 100)

    def test_the_film_plays_on_opening_and_any_key_skips_it(self):
        async def steps(pilot):
            self.assertIsInstance(pilot.app.screen, kit.BootScreen)
            await pilot.press("x")
            await pilot.pause()
            self.assertNotIsInstance(pilot.app.screen, kit.BootScreen)

        drive(opened("atlas", boot="full"), steps)

    def test_the_film_stays_off_when_asked_for_less_motion(self):
        async def steps(pilot):
            self.assertNotIsInstance(pilot.app.screen, kit.BootScreen)

        drive(opened("atlas", boot="off"), steps)
        drive(opened("atlas", boot="full", motion="still"), steps)
        still = make("atlas", root=ROOT, sample=True, still=True)
        drive(still, steps)


class LiveTests(unittest.TestCase):
    def sources(self, **found):
        return SimpleNamespace(settings={}, root=ROOT, bot=lambda: found.get("bot"), database=lambda: None,
                               events=found.get("events"), rules=found.get("rules"), save=lambda **_: None)

    def test_live_apps_start_empty_and_never_show_samples(self):
        for key in ("atlas", "archive", "frequencies", "composer", "timeline", "museum"):
            app = make(key, root=ROOT, sources=self.sources())
            self.assertNotIn("SAMPLE", app.badge()[0], key)

    def test_no_database_is_explained_in_plain_words(self):
        app = make("timeline", root=ROOT, sources=self.sources(events=lambda: self.fail("read without a database")))
        app.prefs.saved["timeline"] = {"boot": "off"}

        async def steps(pilot):
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertIn("no bot database on this PC", app.badge()[0])

        drive(app, steps)

    def test_live_days_reach_the_timeline(self):
        rows = [{"date": "2026-12-30", "kind": "moderation", "count": 5}, {"date": "2026-12-31", "kind": "recovery", "count": 2}]
        app = make("timeline", root=ROOT, sources=self.sources(bot="beta", events=lambda: (rows, 3)))
        app.prefs.saved["timeline"] = {"boot": "off"}

        async def steps(pilot):
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(app.badge()[0], "LIVE · beta, 3 servers")
            self.assertEqual(sum(app.shown.values()), 7)

        drive(app, steps)

    def test_an_answer_that_cannot_be_shown_is_reported(self):
        app = make("timeline", root=ROOT, sources=self.sources(bot="beta", events=lambda: ([{"date": "soon"}], 1)))
        app.prefs.saved["timeline"] = {"boot": "off"}

        async def steps(pilot):
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertIn("NOT CONNECTED", app.badge()[0])

        drive(app, steps)


class FeatureTests(unittest.TestCase):
    def test_timeline_compares_two_periods_and_finds_spikes(self):
        async def steps(pilot):
            app = pilot.app
            app.gather()
            self.assertTrue(app.peaks)
            await pilot.press("n")
            self.assertIn(app.days[app.at], app.peaks)
            await pilot.press("c", "right", "right", "c")
            self.assertEqual(type(app.screen).__name__, "DayCard")
            await pilot.press("escape", "minus")
            self.assertEqual(app.days[0].weekday(), 0)
            self.assertEqual(sum(app.shown.values()), sum(count for _, _, count in app.rows))

        drive(opened("timeline", spike=2), steps)

    def test_composer_edits_undo_and_never_saves_a_broken_rule(self):
        async def steps(pilot):
            app = pilot.app
            before = [dict(rule) for rule in app.rules]
            self.assertEqual(app.fired, {0})
            await pilot.press("delete", "enter")
            self.assertEqual(len(app.rules), len(before) - 1)
            await pilot.press("u")
            self.assertEqual(app.rules, before)
            from ecosystem.workflows import composer

            self.assertEqual(len(composer(json.loads(app.text()))["rules"]), len(before))

        drive(opened("composer"), steps)

    def test_museum_hangs_versions_as_it_finds_them(self):
        app = opened("museum")

        async def steps(pilot):
            every = app.collection
            app.collection = []
            app.hang(every[1:2])
            app.hang(every)
            self.assertIs(app.versions[app.at], every[1])
            await pilot.press("home", "c", "end", "c")
            self.assertEqual(app.screen.version, every[-1])
            self.assertEqual(app.screen.before, every[0])

        drive(app, steps)

    def test_closing_the_museum_stops_it_reading_old_versions(self):
        import time

        read = []

        def slowly(*_):
            read.append(1)
            time.sleep(0.05)

        app = make("museum", root=ROOT, sources=SimpleNamespace(settings={}, root=ROOT))
        app.prefs.saved["museum"] = {"boot": "off"}

        async def steps(pilot):
            await pilot.pause(0.3)

        with (patch("ecosystem.museum.shelves", return_value=[("place", None, None)] * 100),
              patch("ecosystem.museum.read_version", side_effect=slowly)):
            drive(app, steps)
        self.assertGreater(len(read), 0)
        self.assertLess(len(read), 60)

    def test_atlas_audit_points_at_what_to_check(self):
        async def steps(pilot):
            await pilot.press("v", "v")
            self.assertIn("Admins can do everything", page(pilot.app))
            self.assertIn("Visitors can see #appeals", page(pilot.app))

        drive(opened("atlas"), steps)

    def test_saving_never_replaces_a_file(self):
        with tempfile.TemporaryDirectory() as folder:
            kept = Path(folder) / "exports" / "mine.json"
            kept.parent.mkdir()
            kept.write_text("keep me", encoding="utf-8")
            app = opened("timeline")
            app.home = Path(folder)

            async def steps(pilot):
                app.save_text("mine.json", "new")
                await pilot.pause()
                await pilot.press("enter")
                self.assertIsInstance(app.screen, kit.Ask)

            drive(app, steps)
            self.assertEqual(kept.read_text(encoding="utf-8"), "keep me")


class StartTests(unittest.TestCase):
    def started(self, *words):
        with patch("ecosystem.apps.kit.StudioApp.run", autospec=True) as run, patch("ecosystem.apps.open.name_window"):
            main([*words, "--sample"])
        return run.call_args.args[0]

    def test_a_name_opens_that_app_and_nothing_opens_the_launcher(self):
        self.assertEqual(self.started().key, "studio")
        for key in NAMES:
            self.assertEqual(self.started(key).key, key)

    def test_an_opened_app_uses_the_launchers_folder(self):
        ask = [sys.executable, "-B", "-c", "from ecosystem.__main__ import ROOT; print(ROOT)"]
        with tempfile.TemporaryDirectory() as folder:
            place = {"cwd": ROOT, "env": {**os.environ, "ACTUALIC_STUDIO_FOLDER": folder}}
            done = subprocess.run(ask, **place, capture_output=True, text=True, timeout=60)
            self.assertEqual(Path(done.stdout.strip()), Path(folder))

    def test_the_older_studio_still_opens(self):
        with patch("ecosystem.studio.app.Studio.run", autospec=True) as run:
            main(["classic", "--sample"])
        self.assertEqual(len(run.call_args.args[0].rooms), 9)

    @unittest.skipUnless(os.name == "nt", "a window of its own is a Windows console")
    def test_the_launcher_opens_each_app_in_its_own_window(self):
        app = opened("studio")

        async def steps(pilot):
            with patch("ecosystem.apps.launcher.subprocess.Popen") as popen:
                popen.return_value.poll.return_value = None
                await pilot.press("3")
            command, settings = popen.call_args.args[0], popen.call_args.kwargs
            self.assertEqual(command[2:], ["-m", "ecosystem", "blueprint", "--sample"])
            self.assertTrue(settings["creationflags"])
            self.assertEqual(settings["cwd"], ROOT)
            self.assertEqual(settings["env"]["ACTUALIC_STUDIO_FOLDER"], str(app.root))
            await pilot.pause()
            self.assertIn("● open", page(app))

        drive(app, steps)


if __name__ == "__main__":
    unittest.main()
