"""Fun commands: pictures, scores, counters, the shared vape and server families."""
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from PIL import Image

from community import families
from core.command_ui import BriefUsageError
from database.storage import _connection
from tests.fixtures import CommunityCase
from utilities import fun_commands as fun
from utilities.fun_images import drawable, petpet, quote_picture, ship_card, swatches
from utilities.message_effects import transform_text


def avatar(colour="#4477cc"):
    output = BytesIO()
    Image.new("RGB", (64, 64), colour).save(output, "PNG")
    return output.getvalue()


def person(number, name="Alex", bot=False):
    return NS(id=number, display_name=name, name=name.lower(), bot=bot, mention=f"<@{number}>")


class PictureTests(CommunityCase):
    def test_pictures_open_at_the_right_size(self):
        with Image.open(petpet(avatar())) as gif:
            self.assertEqual((gif.format, gif.n_frames, gif.info["loop"]), ("GIF", 5, 0))
        for score in (0, 1, 50, 100):
            with Image.open(ship_card(avatar(), avatar("#aa3355"), score)) as image:
                self.assertEqual(image.size, (760, 300))
        with Image.open(swatches([0, 0xFFFFFF, 0x3366FF, 0xFFCC00])) as image:
            self.assertEqual(image.size, (800, 200))

    def test_longest_quotes_fit_including_one_huge_word(self):
        for text in ("word " * 60, "w" * 300, "hi"):
            with Image.open(quote_picture(avatar(), text[:300], "Mocha", "mocha")) as image:
                self.assertEqual(image.size, (1200, 630))

    def test_emojis_the_font_cannot_draw_are_left_out(self):
        self.assertEqual(drawable("pizza 🍕 <:kek:123456789012345678>"), "pizza :kek:")
        self.assertEqual(drawable("🍕"), "")

    def test_text_effects_keep_links_and_mentions_working(self):
        for kind in ("reverse", "zalgo"):
            self.assertIn("https://example.com/a", transform_text(kind, "look https://example.com/a"))
            self.assertIn("<@123>", transform_text(kind, "hi <@123>"))
        self.assertEqual(transform_text("reverse", "abc"), "cba")
        self.assertLessEqual(len(transform_text("zalgo", "a" * 1000)), 2000)


class FunTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.cog = fun.FunCommands(self.bot, self.root)
        self.ctx = NS(guild=self.guild, author=person(1), clean_prefix="?", send=AsyncMock())

    def test_scores_never_change_and_ignore_order(self):
        scores = [fun.percent("ship", *sorted(pair)) for pair in ((1, 2), (2, 1))]
        self.assertEqual(*scores)
        self.assertTrue(all(0 <= fun.percent("x", n) <= 100 and fun.ship_verdict(n) for n in range(101)))
        self.assertEqual(fun.ship_name("Mocha", "Alex"), "Mocex")

    async def test_bonks_are_counted_per_pair(self):
        for _ in range(2):
            await self.cog.act(self.ctx, "bonk", person(2, "Sam"))
        self.assertIn("2 times", self.ctx.send.await_args.kwargs["embed"].description)
        self.assertIsNone(self.ctx.send.await_args.kwargs["embed"].title)
        await self.cog.act(self.ctx, "hug", person(2, "Sam"))
        self.assertIn("for the first time", self.ctx.send.await_args.kwargs["embed"].description)
        await self.cog.act(self.ctx, "slap", self.ctx.author)
        self.assertIn("themselves", self.ctx.send.await_args.kwargs["embed"].description)

    def test_vape_can_only_be_stolen_after_a_wait(self):
        here = lambda member: True  # noqa: E731
        self.assertIsNone(fun.take_vape(self.root, 9, 1, here, 1000))
        with self.assertRaises(BriefUsageError):
            fun.take_vape(self.root, 9, 1, here, 1100)
        with self.assertRaises(BriefUsageError):
            fun.take_vape(self.root, 9, 2, here, 1010)
        self.assertEqual(fun.take_vape(self.root, 9, 2, here, 1030), 1)
        self.assertEqual(fun.take_vape(self.root, 9, 3, lambda member: False, 1031), 2)
        self.assertIsNone(fun.puff(self.root, 9, 1))
        self.assertFalse(fun.set_flavour(self.root, 9, 1, "mint"))
        self.assertTrue(fun.set_flavour(self.root, 9, 3, "mint"))
        fun.puff(self.root, 9, 3)
        self.assertEqual(fun.puff(self.root, 9, 3), ("mint", 2, 2))
        self.assertEqual(fun.top_vapers(self.root, 9), [(3, 2)])

    def test_member_and_server_data_can_be_erased(self):
        fun.count_action(self.root, 9, "hug", 1, 2)
        fun.count_action(self.root, 9, "hug", 2, 3)
        fun.take_vape(self.root, 9, 1, lambda member: True, 1000)
        fun.puff(self.root, 9, 1)
        with _connection(self.root) as db:
            fun.forget_member(db, 1)
            self.assertEqual(db.execute("SELECT actor,target FROM fun_counts").fetchall(), [(2, 3)])
        self.assertEqual(fun.vape_state(self.root, 9)[0], None)
        self.assertEqual(fun.top_vapers(self.root, 9), [])
        fun.forget_guild(self.root, 9)
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM fun_counts").fetchone()[0], 0)

    async def test_quotepic_needs_a_reply_with_text(self):
        self.ctx.message = NS(reference=None)
        with self.assertRaises(BriefUsageError):
            await fun.FunCommands.quotepic.callback(self.cog, self.ctx)


class FamilyTests(CommunityCase):
    def join(self, kind, a, b):
        return families.join_family(self.root, 9, kind, a, b)

    def tree(self):
        return families.run(self.root, lambda db: families.family(db, 9))

    def test_marriage_and_adoption_rules(self):
        self.assertIsNone(self.join("marriage", 2, 1))
        self.assertTrue(self.join("marriage", 1, 3))
        self.assertTrue(self.join("marriage", 3, 2))
        self.assertIsNone(self.join("adoption", 1, 10))
        self.assertIsNone(self.join("adoption", 2, 11))
        self.assertTrue(self.join("adoption", 3, 10))  # Already has a parent.
        self.assertTrue(self.join("adoption", 1, 2))  # Their spouse.
        self.assertTrue(self.join("marriage", 10, 11))  # Siblings.
        self.assertIsNone(self.join("adoption", 10, 20))
        self.assertTrue(self.join("adoption", 20, 1))  # Their grandparent.
        self.assertTrue(self.join("adoption", 20, 2))  # Their grandparent by marriage.
        tree = self.tree()
        self.assertEqual(set(tree.parents(11)), {1, 2})
        self.assertEqual(tree.siblings(10), [11])
        self.assertEqual(tree.ancestors(20), {10, 1, 2})
        text = families.tree_text(tree, 10, str)
        for expected in ("👪", "**10**", "20", "**Siblings** · 11"):
            self.assertIn(expected, text)

    def test_families_stop_at_ten_children(self):
        for child in range(100, 110):
            self.assertIsNone(self.join("adoption", 1, child))
        self.assertTrue(self.join("adoption", 1, 200))

    def test_leaving_and_erasing_removes_the_data(self):
        self.join("marriage", 5, 4)
        self.join("adoption", 4, 6)
        self.assertTrue(families.leave_family(self.root, 9, "marriage", 5, 4))
        self.assertFalse(families.leave_family(self.root, 9, "marriage", 5, 4))
        with _connection(self.root) as db:
            families.forget_member(db, 6)
        self.assertEqual(self.tree().parent, {})

    async def test_nothing_is_saved_until_the_other_person_accepts(self):
        cog = families.Families(self.bot, self.root)
        message = NS(edit=AsyncMock())
        guild = NS(id=9, get_member=lambda number: person(number))
        ctx = NS(guild=guild, author=person(1), clean_prefix="?", send=AsyncMock(return_value=message))
        await families.Families.marry.callback(cog, ctx, person(2, "Sam"))
        view = ctx.send.await_args.kwargs["view"]
        self.assertEqual([item.label for item in view.children], ["Accept", "Decline"])
        self.assertEqual(self.tree().spouse, {})
        stranger = NS(user=person(3), response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(stranger))
        interaction = NS(user=person(2), response=NS(edit_message=AsyncMock()))
        self.assertTrue(await view.interaction_check(interaction))
        await view.accept.callback(interaction)
        self.assertEqual(self.tree().spouse, {1: 2, 2: 1})

    async def test_bots_and_yourself_are_refused(self):
        cog = families.Families(self.bot, self.root)
        ctx = NS(guild=NS(id=9), author=person(1), clean_prefix="?", send=Mock())
        for target in (person(1), person(2, bot=True)):
            with self.assertRaises(BriefUsageError):
                await families.Families.adopt.callback(cog, ctx, target)
        ctx.send.assert_not_called()
