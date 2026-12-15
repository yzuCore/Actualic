"""Colour themes for the Control Centre eye."""
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from management.control_centre.eye_preferences import THEMES, load_theme, next_theme, save_theme, select_theme


class ThemePreferencesTests(unittest.TestCase):
    def test_selection_is_local_atomic_and_recovers_from_bad_data(self):
        with TemporaryDirectory() as folder:
            preference = Path(folder) / "nested" / "theme"
            with patch.dict("os.environ", ACTUALIC_EYE_PREFERENCES=str(preference)):
                self.assertEqual(load_theme(), "original")
                save_theme("oracle")
                self.assertEqual(list(preference.parent.iterdir()), [preference])
                self.assertEqual(load_theme(), "oracle")
                self.assertNotEqual(select_theme("random", "oracle"), "oracle")
                self.assertEqual(next_theme(THEMES[-1]), "original")
                self.assertEqual(select_theme("reset", "oracle"), "original")
                with self.assertRaises(ValueError):
                    select_theme("unknown", "oracle")
                preference.write_bytes(b"\xff")
                self.assertEqual(load_theme(), "original")


@unittest.skipUnless(find_spec("numpy"), "requires the optional console renderer")
class ThemeRendererTests(unittest.TestCase):
    def test_each_theme_has_a_distinct_shape_and_static_reduced_motion(self):
        from management.control_centre.eye import Look, render

        imagery = set()
        for name in THEMES:
            with self.subTest(name=name):
                look = Look(theme=name, still=True)
                frame = render(80, 30, look)
                self.assertEqual(frame.chars.shape, (30, 80))
                self.assertEqual(frame.chars.tobytes(), render(80, 30, look, 1.8).chars.tobytes())
                image = frame.chars[7:24, 24:56].tobytes()
                self.assertNotIn(image, imagery)
                imagery.add(image)
                if name != "original":
                    active = replace(look, still=False)
                    self.assertNotEqual(image, render(80, 30, active, 1.8).chars[7:24, 24:56].tobytes())
                self.assertFalse((render(80, 30, replace(look, openness=0)).chars == frame.chars).all())

    def test_transition_starts_and_ends_on_exact_frames(self):
        from management.control_centre.animator import Animator
        from management.control_centre.eye import Look, render

        motion = Animator(seed=3)
        motion.set_theme("sentinel")
        look = motion.look()
        self.assertEqual(look.theme_mix, 0)
        source = render(70, 25, look)
        previous = render(70, 25, replace(look, theme="original", theme_mix=1))
        self.assertEqual(source.rgb.tobytes(), previous.rgb.tobytes())
        motion.update(0.22)
        self.assertGreater(motion.look().theme_mix, 0)
        self.assertLess(motion.look().theme_mix, 1)
        mixed = motion.look().theme_mix
        motion.set_theme("original")
        self.assertAlmostEqual(motion.look().theme_mix, 1 - mixed)
        motion.reduced_motion = True
        self.assertEqual(motion.look().theme_mix, 1)
        default = render(70, 25, Look(), 0.75)
        explicit = render(70, 25, Look(theme="original"), 0.75)
        self.assertEqual(default.chars.tobytes(), explicit.chars.tobytes())
        self.assertEqual(default.rgb.tobytes(), explicit.rgb.tobytes())

    def test_themes_keep_the_status_tint_and_gaze(self):
        from management.control_centre.eye import Look, render

        for name in THEMES:
            with self.subTest(name=name):
                look = Look(theme=name, iris=(0.85, 0.20, 0.22), accent=(0.90, 0.20, 0.20))
                red = render(70, 26, look)
                moved = render(70, 26, replace(look, gaze_x=0.5))
                green = render(70, 26, replace(look, iris=(0.20, 0.85, 0.22), accent=(0.20, 0.90, 0.22)))
                self.assertNotEqual(red.rgb.tobytes(), moved.rgb.tobytes())
                self.assertNotEqual(red.rgb.tobytes(), green.rgb.tobytes())
