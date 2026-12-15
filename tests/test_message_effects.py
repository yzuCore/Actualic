"""Image filters, captions and text effects."""
import unittest
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from utilities.message_effects import MessageEffects, render_image, transform_text


class MessageEffectTests(unittest.IsolatedAsyncioTestCase):
    def test_image_processing_bounds_and_clean_output(self):
        raw = BytesIO()
        Image.new("RGB", (40, 60), (10, 40, 90)).save(raw, format="PNG")
        image = Image.open(render_image(raw.getvalue(), "invert"))
        self.assertEqual(image.getpixel((0, 0)), (245, 215, 165))
        self.assertNotIn("exif", image.info)
        self.assertGreater(Image.open(render_image(raw.getvalue(), "caption", "A caption")).height, 60)
        with self.assertRaises(OSError):
            render_image(b"not an image", "pixelate")
        self.assertEqual(transform_text("mock", "ABC 123 DEF"), "aBc 123 DeF")

    def test_caption_is_a_white_bar_with_black_text_above_the_image(self):
        for size in ((40, 60), (1200, 300), (30, 900)):
            raw = BytesIO()
            Image.new("RGB", size, (200, 30, 30)).save(raw, format="PNG")
            for text in ("when the bot works", "x" * 160, "W " * 80):
                image = Image.open(render_image(raw.getvalue(), "caption", text)).convert("RGB")
                with self.subTest(size=size, text=text[:8]):
                    red = next(y for y in range(image.height) if image.getpixel((image.width // 2, y))[1] < 60
                               and image.getpixel((image.width // 2, y))[0] > 150)
                    bar = image.crop((0, 0, image.width, red))
                    self.assertGreater(red, 30)
                    self.assertEqual(bar.getpixel((0, 0)), (255, 255, 255))
                    self.assertLess(min(bar.convert("L").tobytes()), 10)
                    edges = [bar.getpixel((x, y)) for x in (1, image.width - 2) for y in range(red)]
                    self.assertTrue(all(pixel == (255, 255, 255) for pixel in edges), "text touches the edge")

    async def test_uwuify_is_plain_text_and_leaves_links_alone(self):
        sent = {}

        async def send(content=None, **kwargs):
            sent.update(kwargs, content=content)

        ctx = SimpleNamespace(send=send)
        await MessageEffects.text_effect(SimpleNamespace(), ctx, "uwuify", "really nice https://example.com/really <@123>")
        self.assertEqual(sent["content"], "weawwy nyice https://example.com/really <@123> uwu")
        self.assertNotIn("embed", sent)
        self.assertFalse(sent["allowed_mentions"].users)
