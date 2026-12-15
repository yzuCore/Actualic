"""Image filters, captions and text effects."""
import unittest
from io import BytesIO

from PIL import Image

from utilities.message_effects import render_image, transform_text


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
