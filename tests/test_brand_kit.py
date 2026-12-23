import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "web" / "brand"
ASSETS = BRAND / "assets"
HAS_IMAGING = all(importlib.util.find_spec(name) for name in ("numpy", "PIL"))


def load_builder():
    spec = importlib.util.spec_from_file_location("actualic_build_brand", BRAND / "tools" / "build_brand.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def layout():
    return json.loads((ASSETS / "logo-layout.json").read_text(encoding="utf-8"))


class GeneratedStylesheetTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow is not installed")
    def test_logo_css_is_generated_from_the_committed_layout(self):
        builder = load_builder()
        expected = builder.logo_css(layout())
        self.assertEqual((BRAND / "logo.css").read_text(encoding="utf-8"), expected)

    def test_tokens_document_the_generator_timings(self):
        source = (BRAND / "tools" / "build_brand.py").read_text(encoding="utf-8")
        match = re.search(r"^ENTER, REVEAL, HOLD, RETRACT, REST = ([\d, ]+)$", source, re.MULTILINE)
        self.assertIsNotNone(match)
        enter, reveal, hold, retract, rest = (int(value) for value in match.group(1).split(","))
        self.assertEqual((enter, reveal, hold, retract, rest), (400, 900, 1800, 900, 600))

        tokens = (BRAND / "tokens.css").read_text(encoding="utf-8")
        for name, value in {
            "enter": enter,
            "reveal": reveal,
            "hold": hold,
            "retract": retract,
            "rest": rest,
        }.items():
            self.assertIn(f"--ac-logo-{name}: {value}ms;", tokens)

        css = (BRAND / "logo.css").read_text(encoding="utf-8")
        self.assertIn(f"{reveal + hold + retract + rest}ms", css)
        self.assertIn(f"{enter}ms", css)

    def test_every_letter_has_a_layer_and_a_retract_keyframe(self):
        css = (BRAND / "logo.css").read_text(encoding="utf-8")
        data = layout()
        for theme in ("dark", "light"):
            self.assertEqual(len(data[theme]["letters"]), 7)
            self.assertEqual(len(data[theme]["letter_colours"]), 7)
        for index in range(1, 8):
            self.assertIn(f".ac-logo__clip--{index}", css)
            self.assertIn(f".ac-logo__glyph--{index}", css)
            self.assertIn(f"@keyframes ac-logo-cycle-{index}", css)

    def test_motion_stops_when_reduced_motion_is_requested(self):
        for name in ("logo.css", "loader.css", "tokens.css", "base.css"):
            with self.subTest(name=name):
                css = (BRAND / name).read_text(encoding="utf-8")
                block = css.split("@media (prefers-reduced-motion: reduce)", 1)
                self.assertEqual(len(block), 2, f"{name} has no reduced-motion rules")
        logo = (BRAND / "logo.css").read_text(encoding="utf-8")
        reduced = logo.split("@media (prefers-reduced-motion: reduce)", 1)[1]
        self.assertIn("animation: none", reduced)

    def test_light_theme_uses_the_light_wordmark(self):
        css = (BRAND / "logo.css").read_text(encoding="utf-8")
        self.assertIn("actualic-logo-layers-dark.png", css)
        self.assertIn("actualic-logo-layers-light.png", css)
        self.assertIn(':root[data-theme="light"] .ac-logo:not(.ac-logo--on-dark)', css)
        self.assertIn(".ac-logo.ac-logo--on-light", css)


@unittest.skipUnless(HAS_IMAGING, "Pillow and NumPy are not installed")
class AssetTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from PIL import Image

        self.np = np
        self.Image = Image

    def rgba(self, name):
        with self.Image.open(ASSETS / name) as image:
            return self.np.asarray(image.convert("RGBA")).astype(self.np.int64)

    def test_layers_stack_exactly_into_the_wordmark(self):
        np = self.np
        for theme in ("dark", "light"):
            with self.subTest(theme=theme):
                wordmark = self.rgba(f"actualic-wordmark-{theme}.png")
                layers = self.rgba(f"actualic-logo-layers-{theme}.png")
                height, width = wordmark.shape[:2]
                self.assertEqual(layers.shape[:2], (height * 8, width))
                parts = layers.reshape(8, height, width, 4)
                owners = (parts[..., 3] > 0).sum(axis=0)
                self.assertLessEqual(int(owners.max()), 1, "a pixel belongs to more than one layer")
                np.testing.assert_array_equal(parts.sum(axis=0), wordmark)
                data = layout()[theme]
                self.assertEqual((data["width"], data["height"]), (width, height))

    def test_wordmarks_match_the_supplied_artwork(self):
        np = self.np
        builder = load_builder()
        for theme, (file, background) in builder.WORDMARKS.items():
            with self.subTest(theme=theme):
                with self.Image.open(BRAND / "source" / file) as image:
                    source = np.asarray(image.convert("RGB")).astype(float)
                wordmark = self.rgba(f"actualic-wordmark-{theme}.png").astype(float)
                height, width = wordmark.shape[:2]
                base = 0.0 if background == "black" else 255.0
                alpha = wordmark[..., 3:] / 255
                composite = wordmark[..., :3] * alpha + base * (1 - alpha)
                best = min(
                    (np.abs(composite - source[y : y + height, x : x + width]).mean(), x, y)
                    for y in range(source.shape[0] - height + 1)
                    for x in range(source.shape[1] - width + 1)
                )
                error, x, y = best
                difference = np.abs(composite - source[y : y + height, x : x + width])
                self.assertLess(error, 1.5)
                self.assertLessEqual(np.percentile(difference, 99), 16)
                self.assertLessEqual(difference.max(), 32)

    def test_transparent_pixels_carry_no_colour(self):
        for name in (
            "actualic-wordmark-dark.png",
            "actualic-wordmark-light.png",
            "actualic-logo-layers-dark.png",
            "actualic-logo-layers-light.png",
        ):
            with self.subTest(name=name):
                pixels = self.rgba(name)
                clear = pixels[..., 3] == 0
                self.assertEqual(int(pixels[clear][:, :3].max(initial=0)), 0)

    def test_icons_have_the_expected_sizes(self):
        expected = {
            "favicon-32.png": (32, 32),
            "apple-touch-icon.png": (180, 180),
            "icon-192.png": (192, 192),
            "icon-512.png": (512, 512),
            "icon-maskable-512.png": (512, 512),
            "actualic-mark.png": (1024, 1024),
            "actualic-mark-256.png": (256, 256),
            "og-image.png": (1200, 630),
        }
        for name, size in expected.items():
            with self.subTest(name=name), self.Image.open(ASSETS / name) as image:
                self.assertEqual(image.size, size)
        with self.Image.open(ASSETS / "favicon.ico") as icon:
            self.assertEqual(set(icon.info["sizes"]), {(16, 16), (32, 32), (48, 48)})

    def test_apple_and_maskable_icons_are_opaque(self):
        for name in ("apple-touch-icon.png", "icon-maskable-512.png", "og-image.png"):
            with self.subTest(name=name):
                pixels = self.rgba(name)
                self.assertEqual(int(pixels[..., 3].min()), 255)


class ContentSecurityPolicyTests(unittest.TestCase):
    FILES = sorted(
        path
        for path in BRAND.rglob("*")
        if path.suffix in {".html", ".css", ".js"} and "tools" not in path.parts
    )

    def test_kit_has_web_files(self):
        names = {path.name for path in self.FILES}
        self.assertTrue({"tokens.css", "base.css", "logo.css", "loader.css", "logo.js", "index.html"} <= names)

    def test_brand_files_load_nothing_from_other_sites(self):
        for path in self.FILES:
            with self.subTest(path=path.relative_to(BRAND).as_posix()):
                text = path.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"(?i)\b(?:https?:)?//[a-z0-9.-]+\.[a-z]{2,}")
                self.assertNotRegex(text, r"(?i)@import|@font-face")

    def test_html_has_no_inline_scripts_styles_or_handlers(self):
        for path in self.FILES:
            if path.suffix != ".html":
                continue
            with self.subTest(path=path.relative_to(BRAND).as_posix()):
                html = path.read_text(encoding="utf-8")
                self.assertNotRegex(html, r"(?i)<style\b")
                self.assertNotRegex(html, r"(?i)\sstyle\s*=")
                self.assertNotRegex(html, r"(?i)\son[a-z]+\s*=")
                self.assertNotRegex(html, r"(?i)javascript:")
                for match in re.finditer(r"(?is)<script\b([^>]*)>(.*?)</script>", html):
                    self.assertIn("src=", match.group(1))
                    self.assertEqual(match.group(2).strip(), "")


if __name__ == "__main__":
    unittest.main()
