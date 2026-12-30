import unittest
from importlib.util import find_spec
from io import BytesIO
from types import SimpleNamespace

from unittest.mock import patch

import discord
from PIL import Image, ImageDraw, ImageStat

from core.command_ui import BriefUsageError
from utilities import billboard, linked_images, picture_effects

from utilities.message_effects import (
    CaptionNotFound, MessageEffects, caption_bar, install_effects, make_gif, remove_caption, render_image, render_picture, transform_text,
)


def png(image):
    raw = BytesIO()
    image.save(raw, format="PNG")
    return raw.getvalue()


def colourful(width, height, shift=0):
    image = Image.new("RGB", (width, height))
    image.putdata([((x * 7 + shift) % 256, (y * 5 + x) % 256, (x * y + shift) % 256)
                   for y in range(height) for x in range(width)])
    return image


def shut_in_gaps(image):
    image = image.convert("L").point(lambda value: 0 if value < 128 else 255)
    ImageDraw.floodfill(image, (0, 0), 0)
    gaps = 0
    while box := image.getbbox():
        row = image.crop((0, box[1], image.width, box[1] + 1))
        ImageDraw.floodfill(image, (row.getbbox()[0], box[1]), 0)
        gaps += 1
    return gaps


def with_bottom_caption(picture, text="me when the gif"):
    canvas = Image.new("RGB", (picture.width, picture.height + 60), "white")
    canvas.paste(picture, (0, 0))
    ImageDraw.Draw(canvas).text((20, picture.height + 15), text, fill="black", font_size=28)
    return canvas


class MessageEffectTests(unittest.IsolatedAsyncioTestCase):
    def test_image_processing_bounds_and_clean_output(self):
        raw = BytesIO()
        Image.new("RGB", (40, 60), (10, 40, 90)).save(raw, format="PNG")
        image = Image.open(render_image(raw.getvalue(), "invert")[0])
        self.assertEqual(image.getpixel((0, 0)), (245, 215, 165))
        self.assertNotIn("exif", image.info)
        self.assertGreater(Image.open(render_image(raw.getvalue(), "caption", "A caption")[0]).height, 60)
        with self.assertRaises(OSError):
            render_image(b"not an image", "pixelate")
        self.assertEqual(transform_text("mock", "ABC 123 DEF"), "aBc 123 DeF")

    def test_caption_is_a_white_bar_with_black_text_above_the_image(self):
        for size in ((40, 60), (1200, 300), (30, 900)):
            raw = BytesIO()
            Image.new("RGB", size, (200, 30, 30)).save(raw, format="PNG")
            for text in ("when the bot works", "x" * 160, "W " * 80):
                image = Image.open(render_image(raw.getvalue(), "caption", text)[0]).convert("RGB")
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
            captioned = render_image(png(picture), "caption", text)[0].getvalue()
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
                                     read=lambda: _value(render_image(png(colourful(500, 200)), "caption", "hi")[0].getvalue()))

        async def send(**kwargs):
            sent.update(kwargs)

        ctx = SimpleNamespace(message=SimpleNamespace(attachments=[attachment]), send=send)
        cog = MessageEffects.__new__(MessageEffects)
        cog.image_slots = __import__("asyncio").Semaphore(2)
        await cog.plain_file(ctx, remove_caption)
        self.assertEqual(Image.open(sent["file"].fp).size, (500, 200))

    def test_every_effect_keeps_a_gif_moving(self):
        frames = [colourful(200, 120, shift) for shift in (0, 60, 120)]
        raw = BytesIO()
        frames[0].save(raw, format="GIF", save_all=True, append_images=frames[1:], duration=[50, 80, 120], loop=0)
        for effect in ("caption", "deepfry", "pixelate", "invert"):
            output, name = render_image(raw.getvalue(), effect, "e")
            result = Image.open(output)
            with self.subTest(effect=effect):
                self.assertEqual((name, result.n_frames), ("actualic-effect.gif", 3))
                self.assertEqual(result.width, 320 if effect == "caption" else 200)
                self.assertEqual(result.info["duration"], 50)

    def test_big_gifs_are_made_smaller_instead_of_refused(self):
        frames = [Image.new("RGB", (900, 600), (index * 8, 0, 90)) for index in range(12)]
        raw = BytesIO()
        frames[0].save(raw, format="GIF", save_all=True, append_images=frames[1:])
        self.assertEqual(Image.open(render_image(raw.getvalue(), "invert")[0]).size, (480, 320))

    def test_caption_letters_stay_open_instead_of_closing_into_circles(self):
        for text, gaps in (("e", 1), ("a", 1), ("c", 0), ("s", 0), ("8", 2)):
            for width in (320, 480, 900):
                with self.subTest(text=text, width=width):
                    self.assertEqual(shut_in_gaps(caption_bar(text, width)), gaps)

    async def test_uwuify_is_plain_text_and_leaves_links_alone(self):
        sent = {}

        async def send(content=None, **kwargs):
            sent.update(kwargs, content=content)

        ctx = SimpleNamespace(send=send)
        await MessageEffects.text_effect(SimpleNamespace(), ctx, "uwuify", "really nice https://example.com/really <@123>")
        self.assertEqual(sent["content"], "weawwy nyice https://example.com/really <@123> uwu")
        self.assertNotIn("embed", sent)
        self.assertFalse(sent["allowed_mentions"].users)


def embed(kind, **parts):
    return discord.Embed.from_dict({"type": kind, **parts})


def posted(*embeds, content="", attachments=(), forwarded=()):
    return SimpleNamespace(embeds=list(embeds), content=content, attachments=list(attachments), message_snapshots=list(forwarded))


PROXY = "https://images-ext-1.discordapp.net/external/abc/https/example.com/cat.png"


class LinkedImageTests(unittest.IsolatedAsyncioTestCase):
    def test_picker_gifs_and_linked_pictures_are_found(self):
        tenor = "https://tenor.com/view/cat-dance-gif-123"
        giphy_file = "https://media2.giphy.com/media/v1.abc/xyz/giphy.gif"
        klipy_file = "https://static2.klipy.com/ii/aa/3f/1e/pkKes7jy.webp"
        still = {"url": "https://media.tenor.com/abc/cat.png", "proxy_url": PROXY}
        for name, message, wanted in (
            ("tenor", posted(embed("gifv", url=tenor, thumbnail=still)), tenor),
            ("link before its preview loads", posted(content=f"look {tenor}"), tenor),
            ("giphy file", posted(embed("image", url=giphy_file)), giphy_file),
            ("klipy", posted(embed("gifv", url="https://klipy.com/gifs/cat", thumbnail={"url": klipy_file, "proxy_url": PROXY})), klipy_file),
            ("any site", posted(embed("image", url="https://example.com/cat.png", thumbnail={"url": "https://example.com/cat.png", "proxy_url": PROXY})), PROXY),
            ("forwarded", posted(forwarded=[posted(embed("gifv", url=tenor))]), tenor),
            ("text only", posted(content="hello"), None),
            ("still of an unknown gif", posted(embed("gifv", url="https://example.com/a", thumbnail=still)), None),
        ):
            with self.subTest(name=name):
                self.assertEqual(linked_images.find(message), (None, [wanted] if wanted else []))

    def test_attached_files_come_first(self):
        file = SimpleNamespace(content_type="image/gif")
        message = posted(content="https://tenor.com/view/a-1", attachments=[SimpleNamespace(content_type="video/mp4"), file])
        self.assertEqual(linked_images.find(message), (file, []))
        self.assertEqual(linked_images.find(posted(forwarded=[posted(attachments=[file])])), (file, []))
        self.assertEqual(linked_images.find(None), (None, []))

    async def test_an_expired_discord_link_uses_the_copy_discord_renewed(self):
        file = "https://cdn.discordapp.com/attachments/1/2/cat.gif"
        old, new = f"{file}?ex=65d903de&is=65c68ede&hm=aa&", f"{file}?ex=7fffffff&is=65c68ede&hm=bb&"
        asked = []

        async def download(url):
            asked.append(url)
            if url != new:
                raise linked_images.Unavailable("gone")
            return b"GIF"

        renewed = posted(embed("image", url=old, thumbnail={"url": new, "proxy_url": PROXY}), content=old)
        early = posted(content=old)
        early.fetch = lambda: _value(renewed)
        with patch("utilities.linked_images.download", download):
            for name, message, tried in (("renewed", renewed, [new]), ("no preview yet", early, [old, new])):
                asked.clear()
                with self.subTest(name=name):
                    self.assertEqual(await linked_images.read(message), b"GIF")
                    self.assertEqual(asked, tried)
            for link in (old, file):
                with self.subTest(link=link), self.assertRaisesRegex(BriefUsageError, "Discord link has expired"):
                    await linked_images.read(posted(content=link))
        self.assertFalse(linked_images.expired("https://cdn.discordapp.com/emojis/1.gif"))

    def test_only_the_gif_sites_and_discord_are_allowed(self):
        for url in ("http://media.tenor.com/a.gif", "https://media.tenor.com.evil.example/a.gif", "https://user@media.tenor.com/a.gif",
                    "https://media.tenor.com:8443/a.gif", "https://127.0.0.1/a.gif", "https://eviltenor.com/a.gif",
                    "https://example.com/media.tenor.com/a.gif", "https://[bad/a.gif", None):
            with self.subTest(url=url):
                self.assertFalse(linked_images.is_file(url) or linked_images.is_page(url))

    async def test_redirects_are_checked_and_size_is_capped(self):
        class Reply:
            def __init__(self, status, body=b"", to=""):
                self.status, self.headers = status, {"Location": to}
                self.content = SimpleNamespace(iter_chunked=lambda size: self.chunks(body))

            async def chunks(self, body):
                yield body

            async def __aenter__(self):
                return self

            async def __aexit__(self, *error):
                return False

        asked = []

        def session(replies):
            return SimpleNamespace(get=lambda url, allow_redirects: asked.append((url, allow_redirects)) or replies[url])

        start = "https://media.tenor.com/a.gif"
        for replies, limit in (({start: Reply(302, to="https://127.0.0.1/secret")}, 99), ({start: Reply(302, to=start)}, 99),
                               ({start: Reply(404)}, 99), ({start: Reply(200, b"x" * 100)}, 99)):
            asked.clear()
            with self.assertRaises(BriefUsageError):
                await linked_images.fetch(session(replies), start, linked_images.is_file, limit)
            self.assertEqual({url for url, _ in asked}, {start})
            self.assertLessEqual(len(asked), 4)
            self.assertFalse(any(follow for _, follow in asked))
        moved = "https://media1.tenor.com/b.gif"
        self.assertEqual(await linked_images.fetch(session({start: Reply(301, to=moved), moved: Reply(200, b"GIF")}), start,
                                                   linked_images.is_file, 99), (moved, b"GIF"))

    def test_the_gif_is_read_from_a_page_whatever_order_its_tags_use(self):
        gif = "https://media1.tenor.com/m/abcAAAAC/cat.gif"
        for tag in (f'<meta class="dynamic" property="og:image" content="{gif}">', f'<meta content="{gif}" property="og:image"/>'):
            page = f'<meta property="og:image" content="https://media0.giphy.com/a/giphy.webp"/>{tag}'
            self.assertEqual(linked_images.gif_on(page), gif)
        self.assertIsNone(linked_images.gif_on('<meta property="og:image" content="https://example.com/a.gif">'))

    async def test_commands_take_a_picker_gif_and_explain_what_they_need(self):
        cog = MessageEffects.__new__(MessageEffects)
        cog.image_slots = __import__("asyncio").Semaphore(2)
        sent = {}

        async def send(**kwargs):
            sent.update(kwargs)

        reply = posted(embed("gifv", url="https://tenor.com/view/cat-1"))
        ctx = SimpleNamespace(message=posted(), send=send)
        with patch("utilities.message_effects.reply_message", lambda ctx: _value(reply)), \
                patch("utilities.linked_images.download", lambda url: _value(png(colourful(500, 200)))):
            await cog.image_effect(ctx, "caption", "e")
            self.assertGreater(Image.open(sent["file"].fp).height, 200)
            await cog.image_effect(ctx, "invert")
            self.assertEqual((sent["file"].filename, "embed" in sent), ("actualic-effect.png", False))
            reply = posted(content="no picture")
            with self.assertRaisesRegex(BriefUsageError, "GIF picker"):
                await cog.plain_file(ctx, remove_caption)
            reply = posted(embed("gifv", url="https://klipy.com/gifs/cat"))
            with self.assertRaisesRegex(BriefUsageError, "Download it"):
                await cog.plain_file(ctx, remove_caption)


class PictureEffectTests(unittest.IsolatedAsyncioTestCase):
    def test_every_effect_works_on_a_picture_and_keeps_a_gif_moving(self):
        raw = BytesIO()
        frames = [colourful(200, 120, shift) for shift in (0, 60, 120)]
        frames[0].save(raw, format="GIF", save_all=True, append_images=frames[1:], duration=[50, 80, 120], loop=0)
        for effect in picture_effects.EFFECTS:
            words = "Hi | there" if effect == "motivate" else ""
            if effect == "magik" and not find_spec("numpy"):
                continue
            with self.subTest(effect=effect), patch.object(billboard, "installed", lambda: False):
                still = Image.open(render_picture(png(frames[0]), effect, words)[0])
                moving = Image.open(render_picture(raw.getvalue(), effect, words)[0])
                self.assertEqual(still.format, "GIF" if effect in ("spin", "rainbow", "speechbubble") else "PNG")
                self.assertEqual((moving.format, moving.n_frames), ("GIF", 3))
                self.assertNotEqual(still.convert("RGB").tobytes(), frames[0].tobytes())

    def test_scenes_show_the_picture_where_the_screen_is(self):
        red = Image.new("RGB", (300, 300), (250, 0, 0))
        for effect, inside, outside in (("billboard", ((110, 110), (680, 70), (680, 335), (110, 325)), ((60, 60), (730, 380))),
                                        ("motherboard", ((262, 142), (538, 418)), ((200, 80), (600, 480)))):
            image = picture_effects.placed([red], effect)[0]
            with self.subTest(effect=effect):
                self.assertTrue(all(image.getpixel(at) == (250, 0, 0) for at in inside))
                self.assertFalse(any(image.getpixel(at) == (250, 0, 0) for at in outside))

    @unittest.skipUnless(billboard.installed(), "the scene isn't in the public copy")
    def test_the_billboard_drives_past_with_the_picture_on_it(self):
        red, blue = (Image.new("RGB", (300, 300), colour) for colour in ((250, 0, 0), (0, 0, 250)))
        output, name = render_picture(png(red), "billboard")
        with Image.open(output) as gif:
            self.assertEqual((gif.format, gif.size, name), ("GIF", (400, 300), "actualic-effect.gif"))
            self.assertGreater(gif.n_frames, 30)
        frames, durations = picture_effects.apply("billboard", [red, blue], [50, 50])
        self.assertEqual((len(frames), sum(durations)), (41, 4100))
        for at, spot in ((12, (215, 190)), (13, (215, 190)), (32, (220, 150)), (33, (220, 150))):
            r, _, b = frames[at].getpixel(spot)
            self.assertGreater((b - r) if at % 2 else (r - b), 150, at)
        self.assertLess(max(frames[32].getpixel((20, 20))) - min(frames[32].getpixel((20, 20))), 80)

    def test_long_gifs_use_fewer_frames_but_last_as_long(self):
        frames, durations = picture_effects.thinned(list(range(100)), [40] * 100, 24)
        self.assertEqual((len(frames), len(durations), sum(durations), frames[0]), (24, 24, 4000, 0))

    def test_a_picture_becomes_a_gif_that_keeps_its_clear_parts(self):
        clear = Image.new("RGBA", (60, 40), (0, 0, 0, 0))
        clear.paste((250, 0, 0, 255), (20, 10, 40, 30))
        output, name = make_gif(png(clear))
        with Image.open(output) as gif:
            self.assertEqual((gif.format, gif.size, name), ("GIF", (60, 40), "actualic.gif"))
            shown = gif.convert("RGBA")
        self.assertEqual((shown.getpixel((0, 0))[3], shown.getpixel((30, 20))), (0, (250, 0, 0, 255)))
        raw = BytesIO()
        frames = [colourful(80, 60, shift) for shift in (0, 90)]
        frames[0].save(raw, format="WEBP", save_all=True, append_images=frames[1:], duration=[50, 90])
        with Image.open(make_gif(raw.getvalue())[0]) as gif:
            self.assertEqual((gif.format, gif.n_frames), ("GIF", 2))

    def test_a_stronger_blur_hides_more(self):
        raw = png(colourful(200, 120))
        spread = [ImageStat.Stat(Image.open(render_picture(raw, "blur", strength)[0]).convert("L")).stddev[0] for strength in ("1", "5", "10")]
        self.assertEqual(spread, sorted(spread, reverse=True))

    @unittest.skipUnless(find_spec("numpy"), "needs numpy")
    def test_a_plain_background_is_cut_out_and_a_busy_one_is_refused(self):
        from utilities import cutout

        picture = Image.new("RGB", (400, 300), "#fafafa")
        ImageDraw.Draw(picture).ellipse((100, 50, 300, 250), fill="#c04040")
        ImageDraw.Draw(picture).ellipse((180, 130, 220, 170), fill="#fafafa")
        with patch.object(cutout, "installed", lambda: False):
            result = Image.open(cutout.cut_out(png(picture))[0])
            self.assertEqual([result.getpixel(at)[3] for at in ((5, 5), (120, 150), (200, 150))], [0, 255, 255])
            with self.assertRaises(cutout.NothingToCut):
                cutout.cut_out(png(Image.effect_noise((200, 200), 90)))

    async def test_a_member_can_be_named_instead_of_attaching_a_picture(self):
        cog = MessageEffects.__new__(MessageEffects)
        cog.image_slots = __import__("asyncio").Semaphore(2)
        cog.registered, added = [], {}
        cog.bot = SimpleNamespace(add_command=lambda command: added.update({command.name: command}))
        install_effects(cog)
        sent = {}

        async def send(**kwargs):
            sent.update(kwargs)

        avatar = SimpleNamespace(with_size=lambda size: SimpleNamespace(read=lambda: _value(png(colourful(size, size)))))
        ctx = SimpleNamespace(message=posted(), send=send)
        with patch("discord.ext.commands.MemberConverter.convert", lambda self, ctx, text: _value(SimpleNamespace(display_avatar=avatar))):
            await added["billboard"].callback(ctx, text="@Alex")
            self.assertEqual(Image.open(sent["file"].fp).size, (400, 300) if billboard.installed() else picture_effects.SCENE)
            await added["blur"].callback(ctx, text="8 @Alex")
            self.assertEqual(Image.open(sent["file"].fp).size, (512, 512))
            await added["gif"].callback(ctx, text="@Alex")
            self.assertEqual(sent["file"].filename, "actualic.gif")
            with self.assertRaisesRegex(BriefUsageError, "1 to 10"):
                await added["blur"].callback(ctx, text="11 @Alex")
        with patch("utilities.picture_effects.magik", side_effect=picture_effects.NeedsNumpy), \
                patch("discord.ext.commands.MemberConverter.convert", lambda self, ctx, text: _value(SimpleNamespace(display_avatar=avatar))), \
                self.assertRaisesRegex(BriefUsageError, "numpy"):
            await added["magik"].callback(ctx, text="@Alex")


async def _value(value):
    return value
