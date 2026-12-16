"""The eye's forms, the scenes behind it, named looks and how they're saved and changed."""
import asyncio
from importlib.util import find_spec
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from management.control_centre import eye_preferences as saved
from management.control_centre.status import Mood

HAS_NUMPY = bool(find_spec("numpy"))


class SavedEye(unittest.TestCase):
    """Each test gets its own preference file."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "theme"
        override = patch.dict(os.environ, ACTUALIC_EYE_PREFERENCES=str(self.file))
        override.start()
        self.addCleanup(override.stop)


class PreferenceTests(SavedEye):
    def test_form_and_background_are_saved_beside_the_theme(self):
        self.assertEqual(saved.load_scene(), ("human", "auto"))
        saved.save_theme("oracle")
        saved.save_scene("dragon", "embers")
        self.assertEqual(saved.load_scene(), ("dragon", "embers"))
        # Versions from before forms existed read this file, so it must hold the theme and nothing else.
        self.assertEqual(self.file.read_text(encoding="utf-8").strip(), "oracle")

    def test_damaged_or_unknown_choices_fall_back_to_the_default(self):
        for content in (b"", b"\xff\xfe", b"goose", b"goose swamp", b"dragon"):
            with self.subTest(content=content):
                saved.scene_path().write_bytes(content)
                form, background = saved.load_scene()
                self.assertEqual(form, "dragon" if content == b"dragon" else "human")
                self.assertEqual(background, "auto")
        with self.assertRaises(ValueError):
            saved.save_scene("goose", "stars")

    def test_every_named_look_uses_real_parts_and_is_unique(self):
        for name, (theme, form, background) in saved.LOOKS.items():
            with self.subTest(name=name):
                self.assertIn(theme, saved.THEMES)
                self.assertIn(form, saved.FORMS)
                self.assertIn(background, saved.BACKGROUNDS)
        self.assertEqual(len(set(saved.LOOKS.values())), len(saved.LOOKS))

    def test_random_always_changes_and_cycling_reaches_everything(self):
        for kind, names in saved.KINDS.items():
            for _ in range(30):
                self.assertNotIn(saved.select(kind, "random", names[2]), (names[2], "none"))
            seen, current = set(), names[0]
            for _ in names:
                seen.add(current)
                current = saved.following(kind, current)
            self.assertEqual(seen, set(names))
            self.assertEqual(current, names[0])


class ShellEyeTests(SavedEye):
    def setUp(self):
        super().setUp()
        from rich.console import Console

        from management.control_centre.demo import DemoBackend
        from management.control_centre.shell import ReplHost, Shell

        self.out = StringIO()
        backend = DemoBackend(tour=False)
        self.shell = Shell(backend, ReplHost(backend, Console(file=self.out, width=200, color_system=None)))

    def run_line(self, line):
        self.out.seek(0)
        self.out.truncate()
        self.shell.execute(line)
        return self.out.getvalue()

    def test_looks_forms_and_backgrounds_can_be_listed_and_chosen(self):
        self.assertIn("Dragon", self.run_line("eye forms"))
        self.assertIn("Auto (selected)", self.run_line("eye backgrounds"))
        self.run_line("eye look wyrm")
        self.assertEqual((saved.load_theme(), *saved.load_scene()), saved.LOOKS["wyrm"])
        self.assertIn("Wyrm (selected)", self.run_line("eye looks"))
        self.run_line("eye background rain")
        self.assertEqual(saved.load_scene(), ("dragon", "rain"))
        self.run_line("eye reset")
        self.assertEqual((saved.load_theme(), *saved.load_scene()), saved.LOOKS["actualic"])

    def test_mistakes_are_explained_and_change_nothing(self):
        for line, reply in (("eye form goose", "eye forms"), ("eye look goose", "eye looks"),
                            ("eye wobble", "eye random"), ("eye background", "Auto (selected)")):
            with self.subTest(line=line):
                self.assertIn(reply, self.run_line(line))
        self.assertEqual(saved.load_scene(), ("human", "auto"))

    def test_tab_completes_forms_backgrounds_and_looks(self):
        self.assertIn("eye form dragon", self.shell.complete("eye form dr"))
        self.assertIn("eye background aurora", self.shell.complete("eye background au"))
        self.assertIn("eye look wyrm", self.shell.complete("eye look wy"))


@unittest.skipUnless(HAS_NUMPY, "numpy is optional; install config/requirements-console.txt")
class RendererTests(unittest.TestCase):
    def test_the_lists_match_what_can_be_drawn(self):
        from management.control_centre.eye_backgrounds import BACKGROUNDS
        from management.control_centre.eye_forms import FORMS

        self.assertEqual(set(saved.FORMS), {*FORMS, "classic"})  # eye_classic.py draws that one by itself.
        self.assertEqual(set(saved.BACKGROUNDS), {*BACKGROUNDS, "auto", "none"})

    def test_every_form_draws_differently_at_any_size(self):
        from management.control_centre.eye import Look, render

        pictures = set()
        for form in saved.FORMS:
            with self.subTest(form=form):
                for width, height in ((12, 6), (41, 9), (90, 30)):
                    frame = render(width, height, Look(form=form, gaze_x=0.6), 1.2)
                    self.assertEqual(frame.chars.shape, (height, width))
                pictures.add(render(90, 30, Look(form=form)).rgb.tobytes())
                looking = render(90, 30, Look(form=form, gaze_x=0.8)).rgb.tobytes()
                self.assertNotIn(looking, pictures)
        self.assertEqual(len(pictures), len(saved.FORMS))

    def test_every_background_moves_and_holds_still_when_asked(self):
        from management.control_centre.eye import Look, render

        plain = render(80, 28, Look()).rgb.tobytes()
        for name in saved.BACKGROUNDS[2:]:
            with self.subTest(name=name):
                look = Look(background=name)
                self.assertNotEqual(render(80, 28, look, 1.0).rgb.tobytes(), plain)
                self.assertNotEqual(render(80, 28, look, 1.0).rgb.tobytes(), render(80, 28, look, 2.3).rgb.tobytes())
                still = Look(background=name, still=True)
                self.assertEqual(render(80, 28, still, 1.0).rgb.tobytes(), render(80, 28, still, 2.3).rgb.tobytes())

    def test_a_background_never_covers_the_pupil(self):
        from management.control_centre.eye import Look, render

        for name in saved.BACKGROUNDS[2:]:
            with self.subTest(name=name):
                frame = render(124, 46, Look(background=name), 1.7)
                self.assertLess(int(frame.rgb[22:25, 60:64].max()), 60)

    def test_the_classic_eye_is_the_original_drawing_with_scenes_only_around_it(self):
        from management.control_centre import eye, eye_classic

        plain = eye.render(92, 26, eye.Look(form="classic", gaze_x=0.4), 3.0)
        original = eye_classic.render(92, 26, eye.Look(gaze_x=0.4), 3.0)
        self.assertTrue((plain.chars == original.chars).all() and (plain.rgb == original.rgb).all())
        for name in saved.BACKGROUNDS[2:]:
            with self.subTest(name=name):
                scene = eye.render(92, 26, eye.Look(form="classic", background=name, gaze_x=0.4), 3.0)
                drawn = plain.chars != " "
                self.assertTrue((scene.chars[drawn] == plain.chars[drawn]).all())
                self.assertFalse((scene.chars == plain.chars).all())

    def test_reusing_the_last_eye_never_shows_an_old_one(self):
        from management.control_centre import eye

        first = eye.Look(background="stars")
        wide = eye.Look(background="stars", pupil=1.6)
        expected = {}
        for look in (first, wide):
            eye._last["key"] = None
            expected[look] = eye.render(80, 28, look, 2.0).rgb.tobytes()
        self.assertNotEqual(expected[first], expected[wide])
        for look in (first, wide, wide, first, first):
            self.assertEqual(eye.render(80, 28, look, 2.0).rgb.tobytes(), expected[look])


@unittest.skipUnless(HAS_NUMPY, "numpy is optional; install config/requirements-console.txt")
class MotionTests(unittest.TestCase):
    def motion(self, mood=Mood.ONLINE, reduced=False):
        from management.control_centre.animator import Animator

        motion = Animator(seed=4)
        motion.reduced_motion = reduced
        motion.set_mood(mood)
        return motion

    def test_a_very_large_eye_is_lit_coarsely_and_looks_the_same(self):
        import numpy as np

        from management.control_centre import eye

        look = eye.Look(gaze_x=0.2, still=True)
        large = eye.render(240, 66, look)
        with patch.object(eye, "FULL_DETAIL_CELLS", 10 ** 9):
            exact = eye.render(240, 66, look)
        self.assertEqual(large.chars.shape, (66, 240))
        self.assertLess(np.abs(large.rgb.astype(int) - exact.rgb).mean(), 6)

    def test_the_form_changes_while_the_eye_is_shut(self):
        motion = self.motion()
        for _ in range(60):
            motion.update(1 / 30)
        motion.set_form("dragon")
        self.assertEqual(motion.look().form, "human")
        while motion.look().form == "human":
            before = motion.look().openness
            motion.update(1 / 60)
        self.assertLess(min(before, motion.look().openness), 0.3)

    def test_the_auto_background_follows_the_bot_and_fades(self):
        motion = self.motion()
        motion.set_background("auto", immediately=True)
        self.assertEqual(motion.look().background, "stars")
        motion.set_mood(Mood.ERROR)
        motion.update(0.2)
        self.assertEqual(motion.look().background, "stars")
        self.assertLess(motion.look().backdrop, 1)
        for _ in range(60):
            motion.update(1 / 30)
        self.assertEqual((motion.look().background, motion.look().backdrop), ("storm", 1.0))

    def test_reduced_motion_swaps_at_once_and_stays_still(self):
        motion = self.motion(reduced=True)
        motion.set_background("auto")
        motion.set_form("planet")
        motion.set_mood(Mood.ERROR)
        motion.update(1 / 30)
        look = motion.look()
        self.assertEqual((look.form, look.background, look.backdrop, look.pulse), ("planet", "storm", 1.0, None))
        self.assertTrue(look.still)
        self.assertFalse(motion.animating() or motion.drifting())

    def test_a_ring_of_light_marks_a_change_then_ends(self):
        motion = self.motion()
        self.assertIsNotNone(motion.look().pulse)
        for _ in range(60):
            motion.update(1 / 30)
        self.assertIsNone(motion.look().pulse)


@unittest.skipUnless(HAS_NUMPY and find_spec("textual"), "needs config/requirements-console.txt")
class ControlCentreTests(SavedEye):
    def test_keys_and_shell_change_the_eye_and_save_it(self):
        from management.control_centre.app import ControlCentre
        from management.control_centre.demo import DemoBackend

        saved.save_scene("orb", "nebula")

        async def run():
            app = ControlCentre(DemoBackend(tour=False), reduced_motion=True, quality="low")
            app.alerts.notify = lambda title, body: True
            async with app.run_test(size=(140, 46)) as pilot:
                await pilot.pause(0.2)
                self.assertEqual((app.motion.form, app.motion.background), ("orb", "nebula"))
                await pilot.press("i", "u")
                self.assertEqual(saved.load_scene(), ("lens", "aurora"))
                await pilot.press("colon")
                app.submit_shell("eye look wyrm")
                async with asyncio.timeout(5):
                    while app.shell_busy is not None:
                        await pilot.pause(0.05)
                self.assertEqual((app.motion.theme, app.motion.form, app.motion.background), saved.LOOKS["wyrm"])
                self.assertGreater(len(app.eye_view.styles_cache), 10)

        asyncio.run(run())

    def test_full_screen_eye_shares_the_mood_and_hands_back_control(self):
        from management.control_centre.app import ControlCentre
        from management.control_centre.demo import DemoBackend
        from management.control_centre.eye_screen import EyeScreen

        async def run():
            app = ControlCentre(DemoBackend(tour=False), quality="low")
            app.alerts.notify = lambda title, body: True
            async with app.run_test(size=(140, 46)) as pilot:
                await pilot.pause(0.2)
                await pilot.press("h")
                await pilot.pause(0.3)
                full = app.screen
                self.assertIsInstance(full, EyeScreen)
                self.assertEqual((full.view.size.width, full.view.size.height), (140, 46))
                self.assertIs(full.motion, app.motion)
                ticks = []
                with patch.object(app.eye_view, "_strips", side_effect=ticks.append):
                    await pilot.pause(0.4)
                self.assertEqual(ticks, [])  # only one view may move the eye
                await pilot.press("s")  # Start, in the Control Centre
                self.assertFalse(app.working)
                app.motion.set_mood(Mood.ERROR)
                full.say()
                self.assertIn("error", str(full.query_one("#eye-name").content))
                await pilot.press("escape")
                await pilot.pause(0.3)
                self.assertNotIsInstance(app.screen, EyeScreen)
                self.assertTrue(app.eye_view.timer._active.is_set())

        asyncio.run(run())

    def test_a_slideshow_never_replaces_the_saved_eye(self):
        from management.control_centre.eye_screen import EyeApp

        saved.save_theme("oracle")
        saved.save_scene("dragon", "embers")

        async def run():
            app = EyeApp(quality="low")
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause(0.2)
                await pilot.press("a")
                self.assertIsNotNone(app.eye.slides)
                await pilot.press("5")
                self.assertEqual(app.motion.mood, Mood.ERROR)
                await pilot.press("a")
                self.assertEqual((app.motion.theme, app.motion.next_form, app.motion.background), ("oracle", "dragon", "embers"))
                await pilot.press("l")
                self.assertEqual((saved.load_theme(), *saved.load_scene()), saved.LOOKS["actualic"])
                app.eye.shown_at -= 10
                app.eye.captions()
                self.assertFalse(app.eye.query_one("#eye-keys").display)  # nothing but the eye
                await pilot.press("escape")
                await pilot.pause(0.2)
            self.assertFalse(app.is_running)

        asyncio.run(run())

    def test_studio_opens_the_eye_from_its_start_screen(self):
        from ecosystem.__main__ import ROOT
        from ecosystem.studio.launch import build
        from management.control_centre.eye_screen import EyeScreen

        async def run():
            app = build(root=ROOT, reduced_motion=True)
            async with app.run_test(size=(140, 44)) as pilot:
                await pilot.pause()
                await pilot.press("h")
                await pilot.pause()
                self.assertIsInstance(app.screen, EyeScreen)
                await pilot.press("3")  # a room key behind it
                self.assertEqual(app.room.key, "home")
                await pilot.press("escape")
                await pilot.pause()
                self.assertNotIsInstance(app.screen, EyeScreen)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
