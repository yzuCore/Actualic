from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from PIL import Image

from core.command_ui import BriefUsageError
from database.storage import _connection
from tests.fixtures import CommunityCase
from tests.test_fun_extras import avatar
from utilities import quotes


def person(number, name="Alex", **permissions):
    picture = Mock()
    picture.replace.return_value.read = AsyncMock(return_value=avatar())
    guild_permissions = discord.Permissions(**permissions)
    return NS(id=number, display_name=name, name=name.lower(), display_avatar=picture, guild_permissions=guild_permissions,
              guild=NS(owner_id=99))


class QuoteTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.cog = quotes.Quotes(self.bot, self.root)
        self.ctx = NS(guild=self.guild, author=person(1, "Maker"), send=AsyncMock(), message=NS(reference=None), clean_prefix=".")

    def test_the_longest_quotes_fit_in_every_style(self):
        for text in ("word " * 100, "w" * quotes.MOST, "hi"):
            for style in ({}, {"light": True, "flip": True}, {"colour": True}):
                with self.subTest(text=text[:5], style=style), Image.open(quotes.draw_quote(avatar(), text, "Mocha", "mocha", **style)) as image:
                    self.assertEqual(image.size, (1200, 630))

    def test_flipping_moves_the_avatar_and_light_changes_the_background(self):
        with Image.open(quotes.draw_quote(avatar("#ffffff"), "hi", "M", "m")) as plain, \
                Image.open(quotes.draw_quote(avatar("#000000"), "hi", "M", "m", light=True, flip=True)) as other:
            self.assertEqual((plain.getpixel((3, 5)), plain.getpixel((1190, 5))), ((255, 255, 255), (0, 0, 0)))
            self.assertLess(max(other.getpixel((1195, 5))), 10)
            self.assertGreater(min(other.getpixel((3, 5))), 230)

    async def quote(self, text="", source=None):
        with patch.object(quotes, "reply_message", AsyncMock(return_value=source)), \
                patch.object(quotes, "draw_quote", Mock(return_value=BytesIO(b"png"))) as draw:
            await self.cog.quote.callback(self.cog, self.ctx, text=text)
        self.assertNotIn("view", self.ctx.send.await_args.kwargs)
        return draw.call_args.args[1:], draw.call_args.kwargs

    async def test_a_reply_quotes_its_author_and_typed_words_are_always_your_own(self):
        source = NS(author=person(2, "Sam"), clean_content="hello there")
        self.assertEqual((await self.quote(source=source))[0], ("hello there", "Sam", "sam"))
        self.assertEqual((await self.quote("I said this", source))[0], ("I said this", "Maker", "maker"))

    async def test_it_explains_what_it_needs(self):
        for text, source, reason in (("", None, "Reply to a message"), ("🍕", None, "no text"), ("a" * 501, None, "too long")):
            with self.subTest(reason=reason), self.assertRaisesRegex(BriefUsageError, reason):
                await self.quote(text, source)

    async def test_settings_are_remembered_and_change_the_next_picture(self):
        async def settings(choices=""):
            await self.cog.quotesettings.callback(self.cog, self.ctx, choices=choices)
            return self.ctx.send.await_args.kwargs["embed"].description
        self.assertEqual((await self.quote("hi"))[1], {})
        self.assertIn("Black and white, on the left", await settings())
        self.assertIn("In colour, on the right", await settings("Colour right"))
        self.assertIn("Light", await settings("light"))
        self.assertEqual((await self.quote("hi"))[1], {"colour": True, "flip": True, "light": True})
        await settings("grey left")
        self.assertEqual(quotes.load_style(self.root, 1), {"light": True})
        self.assertEqual(quotes.load_style(self.root, 2), {})
        for wrong in ("purple", "colour reset"):
            with self.subTest(wrong=wrong), self.assertRaises(BriefUsageError):
                await settings(wrong)
        await settings("reset")
        self.assertEqual(quotes.load_style(self.root, 1), {})

    async def test_settings_are_exported_and_erased_with_a_profile(self):
        quotes.change_style(self.root, 1, {"light": True})
        with _connection(self.root) as db:
            self.assertEqual(quotes.saved_style(db, 1), {"light": True})
            quotes.forget_member(db, 1)
            self.assertEqual(quotes.saved_style(db, 1), {})
        self.assertIs(quotes.MODULE.forget_member, quotes.forget_member)

    async def test_the_apps_menu_answers_only_the_person_who_used_it(self):
        message = NS(channel=NS(id=5), author=person(2, "Sam"), clean_content="hello")
        interaction = NS(channel_id=5, user=person(1), response=NS(defer=AsyncMock(), is_done=lambda: True), followup=NS(send=AsyncMock()))
        await self.cog.quote_menu(interaction, message)
        self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])
        self.assertIn("file", interaction.followup.send.await_args.kwargs)
