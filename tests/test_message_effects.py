"""Image filters, captions and text effects."""
import unittest
from io import BytesIO
from types import SimpleNamespace

from PIL import Image, ImageDraw

from utilities.message_effects import (
    CaptionNotFound, MessageEffects, remove_caption, render_image, transform_text,
)


def png(image):
    raw = BytesIO()
    image.save(raw, format="PNG")
    return raw.getvalue()


def colourful(width, height, shift=0):
    """A busy, colourful picture, so no row of it looks like a plain caption bar."""
    image = Image.new("RGB", (width, height))
    image.putdata([((x * 7 + shift) % 256, (y * 5 + x) % 256, (x * y + shift) % 256)
                   for y in range(height) for x in range(width)])
    return image


def with_bottom_caption(picture, text="me when the gif"):
    canvas = Image.new("RGB", (picture.width, picture.height + 60), "white")
    canvas.paste(picture, (0, 0))
    ImageDraw.Draw(canvas).text((20, picture.height + 15), text, fill="black", font_size=28)
    return canvas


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

    def test_uncaption_gives_back_the_picture_under_our_own_caption(self):
        picture = colourful(600, 300)
        for text in ("when the bot works", "W " * 80):
            captioned = render_image(png(picture), "caption", text).getvalue()
            output, name = remove_caption(captioned)
            with self.subTest(text=text[:8]):
                self.assertEqual(name, "actualic-uncaption.png")
                self.assertEqual(Image.open(output).convert("RGB").tobytes(), picture.tobytes())

    def test_uncaption_crops_a_bottom_caption_off_every_gif_frame(self):
        frames = [with_bottom_caption(colourful(320, 180, shift)) for shift in (0, 60, 120, 180)]
        raw = BytesIO()
        frames[0].save(raw, format="GIF", save_all=True, append_images=frames[1:], duration=[50, 80, 120, 200], loop=0)
        output, name = remove_caption(raw.getvalue())
        result = Image.open(output)
        self.assertEqual((name, result.size, result.n_frames), ("actualic-uncaption.gif", (320, 180), 4))
        durations = []
        for index in range(4):
            result.seek(index)
            durations.append(result.info["duration"])
        self.assertEqual(durations, [50, 80, 120, 200])

    def test_uncaption_leaves_pictures_without_a_caption_alone(self):
        drawing = Image.new("RGB", (400, 400), "white")
        ImageDraw.Draw(drawing).ellipse((60, 40, 340, 360), outline="black", width=6)
        border = Image.new("RGB", (400, 460), "white")
        border.paste(colourful(400, 400), (0, 60))
        for name, image in (("photo", colourful(400, 300)), ("drawing", drawing), ("blank", Image.new("RGB", (300, 300), "white")),
                            ("plain border", border)):
            with self.subTest(name=name), self.assertRaises(CaptionNotFound):
                remove_caption(png(image))

    def test_uncaption_refuses_gifs_with_too_many_frames(self):
        frames = [Image.new("RGB", (8, 8), (index % 2 * 255, 0, 0)) for index in range(301)]
        raw = BytesIO()
        frames[0].save(raw, format="GIF", save_all=True, append_images=frames[1:])
        with self.assertRaises(ValueError):
            remove_caption(raw.getvalue())

    async def test_uncaption_command_replies_with_the_cropped_file(self):
        sent = {}
        attachment = SimpleNamespace(content_type="image/png", size=10,
                                     read=lambda: _value(render_image(png(colourful(500, 200)), "caption", "hi").getvalue()))

        async def send(**kwargs):
            sent.update(kwargs)

        ctx = SimpleNamespace(message=SimpleNamespace(attachments=[attachment]), send=send)
        cog = MessageEffects.__new__(MessageEffects)
        cog.image_slots = __import__("asyncio").Semaphore(2)
        await cog.uncaption(ctx)
        self.assertEqual(Image.open(sent["file"].fp).size, (500, 200))

    async def test_uwuify_is_plain_text_and_leaves_links_alone(self):
        sent = {}

        async def send(content=None, **kwargs):
            sent.update(kwargs, content=content)

        ctx = SimpleNamespace(send=send)
        await MessageEffects.text_effect(SimpleNamespace(), ctx, "uwuify", "really nice https://example.com/really <@123>")
        self.assertEqual(sent["content"], "weawwy nyice https://example.com/really <@123> uwu")
        self.assertNotIn("embed", sent)
        self.assertFalse(sent["allowed_mentions"].users)


async def _value(value):
    return value
