import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord

import bot as botmod
from core import command_ui as ui, help_ui, theme
from core.application_emojis import ACCENTS
from core.command_input import owner_only
from core.help_catalogue import CATEGORIES, RUNNABLE, TOPICS
from core.help_search import ALSO
from tests.fixtures import context, menu_text


class HelpMenuTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        await botmod.bot.setup_features(Path(folder.name), offline=True)

    async def test_every_command_can_be_opened_without_typing_its_name(self):
        view, reached = help_ui.HelpLayout(context(), botmod.bot), set()

        def options():
            return [option.value for item in view.walk_children() if isinstance(item, discord.ui.Select)
                    and item.placeholder.startswith("Pick a") for option in item.options]

        for view.category in CATEGORIES:
            for view.page in range(len(view.pages())):
                view.command = None
                view.rebuild()
                waiting = options()
                while waiting:
                    name = waiting.pop()
                    reached.add(name)
                    view.command = botmod.bot.get_command(name)
                    view.rebuild()
                    waiting += options()
        self.assertEqual({c.qualified_name for c in botmod.bot.walk_commands() if ui.public_command(c)}, reached)

    async def test_topics_name_real_commands_and_leave_nobody_pressing_arrows(self):
        for category, topics in TOPICS.items():
            named = [name for names in topics.values() for name in names]
            pages = help_ui.pages_of(botmod.bot, category)
            with self.subTest(category=category):
                self.assertEqual(len(named), len(set(named)))
                self.assertLessEqual(set(named), CATEGORIES[category])
                self.assertEqual([topic for topic, _ in pages], list(topics))
                self.assertLessEqual(len(pages), 5)
                self.assertLessEqual(max(len(found) for _, found in pages), 25)
        for category in CATEGORIES.keys() - TOPICS.keys():
            self.assertEqual(len(help_ui.pages_of(botmod.bot, category)), 1, category)

    async def test_the_front_page_has_the_total_the_status_line_uses(self):
        total = sum(map(ui.public_command, botmod.bot.walk_commands()))
        self.assertIn(f"**{total:,}** commands", menu_text(help_ui.HelpLayout(context(), botmod.bot)))

    async def test_the_run_button_only_starts_safe_commands_and_goes_through_every_check(self):
        for name in RUNNABLE:
            command = botmod.bot.get_command(name)
            with self.subTest(command=name):
                self.assertFalse(owner_only(command))
                self.assertFalse(any(option.required for option in command.clean_params.values()))
                self.assertNotIn(help_ui.category_of(command), {"Moderation", "Staff & safety"})
        ctx = context()
        ctx.prefix, ctx.interaction = "!", None
        ctx.message = NS(content="!help ping", attachments=["a picture"], reference="a reply")
        self.assertTrue(help_ui.can_run(ctx, botmod.bot.get_command("ping")))
        self.assertFalse(help_ui.can_run(ctx, botmod.bot.get_command("ban")))
        ctx.bot = NS(get_context=AsyncMock(return_value="a new context"), invoke=AsyncMock())
        await help_ui.run_from_help(ctx, botmod.bot.get_command("ping"))
        message = ctx.bot.get_context.await_args.args[0]
        self.assertEqual((message.content, message.attachments, message.reference), ("!ping", [], None))
        ctx.bot.invoke.assert_awaited_once_with("a new context")
        self.assertEqual(ctx.message.content, "!help ping")

    async def test_every_page_has_a_colour_and_small_owner_notes(self):
        view = help_ui.HelpLayout(context(), botmod.bot)
        self.assertEqual(view.children[0].accent_colour, theme.BRAND)
        self.assertEqual([option.value for option in help_ui.help_options(None)][:2], ["Getting started", "All commands"])
        for view.category in ("Moderation", "Server tools", "Staff & safety"):
            for view.page in range(len(view.pages())):
                view.rebuild()
                for line in menu_text(view).splitlines():
                    self.assertTrue("Owner only" not in line or line.startswith("-# "), line)
        self.assertEqual(view.children[0].accent_colour, ACCENTS["security_panic"])

    async def test_back_returns_to_the_page_a_command_came_from(self):
        view = help_ui.HelpLayout(context(), botmod.bot, query="petpet")
        back = next(item for item in view.walk_children() if getattr(item, "label", None) == "Back to Fun")
        await back.callback(NS(response=NS(edit_message=AsyncMock())))
        self.assertIn("### Pictures", menu_text(view))

    async def test_search_understands_what_someone_wants_to_do(self):
        ctx = context()
        for words, wanted in {
            "stop people spamming": "automod", "make a poll": "poll", "remove messages": "purge", "set a reminder": "remind",
            "welcome new members": "greeting", "stop nukes": "antinuke", "reaction roles": "rolepanel", "tickets": "ticketpanel",
            "see deleted messages": "snipe", "last.fm login": "fmlogin", "repeat the same song": "loop", "get married": "marry",
            "qoute": "quote", "giveway": "giveaway", "scam links": "scam", "private voice channels": "voice",
        }.items():
            with self.subTest(words=words):
                found = [command.qualified_name for command in help_ui.search_commands(ctx, botmod.bot, words)]
                self.assertIn(wanted, found[:3])
        self.assertEqual(help_ui.search_commands(ctx, botmod.bot, "zzzz"), [])
        for name in ("purge", "birthday remove", "unjail"):
            self.assertEqual(len(help_ui.search_commands(ctx, botmod.bot, name)), 1, name)

    async def test_the_everyday_words_belong_to_real_commands(self):
        for name in (*ALSO, *help_ui.FRONT_PAGE, *help_ui.STAFF_PAGE):
            command = botmod.bot.get_command(name)
            self.assertTrue(command and ui.public_command(command) and command.qualified_name == name, name)

    async def test_slash_help_offers_commands_for_what_someone_wants_to_do(self):
        self.assertIn("automod", [choice.value for choice in help_ui.help_suggestions(botmod.bot, "stop people spamming")])

    async def test_staff_see_what_runs_the_server_first(self):
        ctx = context()
        ctx.bot = botmod.bot
        for staff in (False, True):
            ctx.author.guild_permissions = discord.Permissions(manage_guild=staff)
            view = help_ui.HelpLayout(ctx, botmod.bot)
            page = menu_text(view)
            self.assertEqual("Run your server" in page, staff)
            self.assertIn("play`", page)
            menu = next(item for item in view.walk_children() if getattr(item, "placeholder", "") == "Pick a command to open")
            menu._values = ["play"]
            await menu.callback(NS(response=NS(edit_message=AsyncMock())))
            self.assertIn("Related", menu_text(view))

    async def test_related_commands_are_the_nearest_in_their_topic(self):
        self.assertEqual(help_ui.related(botmod.bot.get_command("ban")), ["unban", "kick", "mute", "unmute"])
        self.assertEqual(help_ui.related(botmod.bot.get_command("ping")).count("ping"), 0)


if __name__ == "__main__":
    unittest.main()
