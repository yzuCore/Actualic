"""Simple commands answer in few words, but never look bare."""
import ast
import re
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

import bot as app
from community.suggestions import suggestion_card
from core import application_emojis as icons, theme
from core.command_ui import ActualicContext, card
from tests.fixtures import PROJECT, context
from utilities.community_commands import CommunityCommands

# Words that belong in the code, not in a reply. Someone reading Discord shouldn't need to know them.
JARGON = re.compile(r"gateway|heartbeat|listening index|containment|audit threshold|phishing feed|websocket", re.I)
CREDITS = re.compile(r"^(asked|flipped|requested|rolled|picked) (by|from)\b", re.I)


def words(node):
    """The fixed text inside a string or f-string."""
    return " ".join(item.value for item in ast.walk(node) if isinstance(item, ast.Constant) and isinstance(item.value, str))


class ShortReplyTests(unittest.IsolatedAsyncioTestCase):
    async def reply(self, name, **options):
        ctx = context()
        command = app.bot.get_command(name)
        args = (ctx,) if command.cog is None else (command.cog, ctx)
        await command.callback(*args, **options)
        return ctx.send.await_args.kwargs["embed"]

    def only(self, embed, text):
        self.assertEqual(embed.description, text)
        self.assertEqual((embed.title, embed.footer.text, embed.author.name, embed.fields), (None, None, None, []))

    async def test_ping_is_only_pong_and_the_number(self):
        with patch.object(type(app.bot), "latency", 0.101):
            self.only(await self.reply("ping"), "🏓 Pong! 101ms")

    async def test_choose_is_only_the_chosen_option(self):
        with patch("utilities.utility_features.random.choice", side_effect=lambda options: options[0]):
            self.only(await self.reply("choose", options="pizza | pasta"), "## 👉 pizza")

    async def test_coinflip_is_only_the_side(self):
        ctx, cog = context(), CommunityCommands()
        with patch("utilities.community_commands.random.choice", return_value="Heads"):
            await cog.coinflip.callback(cog, ctx)
        self.only(ctx.send.await_args.kwargs["embed"], "## 🪙 Heads")

    async def test_eightball_has_the_question_and_answer_only(self):
        ctx, cog = context(), CommunityCommands()
        await cog.eightball.callback(cog, ctx, question="Will it rain?")
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertRegex(embed.description, r"^> Will it rain\?\n### 🎱 .+$")
        self.assertEqual((embed.title, embed.footer.text), (None, None))

    def test_open_suggestions_leave_the_votes_to_the_buttons(self):
        embed = suggestion_card({"number": 1, "text": "Idea", "status": "open", "note": "", "up": 7, "down": 2}, "Ana")
        self.assertEqual([field.name for field in embed.fields], ["From"])
        self.assertIsNone(embed.footer.text)


class SendTests(unittest.IsolatedAsyncioTestCase):
    async def send(self, embed, name="ping", responses=None, **options):
        ctx = object.__new__(ActualicContext)
        ctx.message = NS(author=NS(display_name="Mocha", guild=NS(name="Server", member_count=3)),
                         guild=NS(id=1, me=None), channel=NS())
        ctx.bot = NS(community=NS(enabled=lambda *_: responses is not None,
                                  config=lambda _: {"responses": responses or {}}))
        ctx.command = NS(name=name, qualified_name=name, extras={}, root_parent=None)
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as sent:
            await ctx.send(options.pop("content", None), embed=embed, **options)
        return sent.await_args.kwargs.get("embed") or sent.await_args.args[0]

    async def test_an_embed_without_a_title_is_sent_without_one(self):
        for name in ("ping", "stickymessage set", "purge"):
            sent = await self.send(discord.Embed(description="Done."), name)
            self.assertEqual((sent.title, sent.description), (None, "Done."))  # Its own icons aren't loaded in tests.

    async def test_a_field_without_a_name_is_not_given_one(self):
        embed = discord.Embed(description="Done.")
        embed.add_field(name="", value="More")
        self.assertEqual((await self.send(embed)).fields[0].name, "\u200b")

    async def test_a_servers_own_reply_still_works_on_untitled_cards(self):
        text = {"ping": {"text": "Pong: {result}", "style": "text"}}
        classic = card("Connection status", "**101 ms** to Discord")
        sent = await self.send(discord.Embed(description="101ms"), responses=text, classic=classic)
        self.assertEqual(sent, "Pong: **101 ms** to Discord")
        self.assertEqual((await self.send(discord.Embed(description="Not a result."), responses=text)).description,
                         "Not a result.")

    async def test_a_moderation_receipt_says_it_once(self):
        receipt = card("Banned", "Banned <@4>.")
        receipt.add_field(name="Member notification", value="Delivered")
        sent = await self.send(receipt, "ban")
        self.assertIsNone(sent.title)
        self.assertIn("Banned <@4>.", sent.description)
        self.assertEqual(sent.fields, [])

    async def test_finished_actions_get_one_tick_and_nothing_else_does(self):
        done = await self.send(discord.Embed(description="Deleted 50 messages.", colour=theme.SUCCESS), "purge")
        self.assertEqual(done.description, "✅ Deleted 50 messages.")
        for text in ("✅ Saved.", "🏓 Pong! 101ms", "> Will it rain?\n**Yes**"):
            self.assertEqual((await self.send(discord.Embed(description=text, colour=theme.SUCCESS))).description, text)
        for colour, mark in ((theme.PRIMARY, ""), (theme.NEUTRAL, ""), (theme.WARNING, "⚠️ "), (theme.ERROR, "❌ ")):
            sent = await self.send(discord.Embed(description="There was nothing to delete.", colour=colour), "purge")
            self.assertEqual(sent.description, mark + "There was nothing to delete.")

    async def test_other_one_liners_start_with_actualics_own_icon(self):
        with patch.object(icons, "_active", {"diag_uptime": "<:diag_uptime:1>", "reply_success": "<:reply_success:2>",
                                             "reply_info": "<:reply_info:3>", "starboard_featured": "<:starboard_featured:4>"}):
            self.assertEqual((await self.send(discord.Embed(description="#general"), "uptime")).description,
                             "<:diag_uptime:1> #general")
            # Nothing was deleted, so purge shows neither its usual tick nor a warning.
            nothing = await self.send(discord.Embed(description="There was nothing to delete."), "purge")
            self.assertEqual(nothing.description, "<:reply_info:3> There was nothing to delete.")
            done = await self.send(discord.Embed(description="Deleted 50 messages.", colour=theme.SUCCESS), "purge")
            self.assertEqual(done.description, "<:reply_success:2> Deleted 50 messages.")

    async def test_a_plain_confirmation_becomes_a_card(self):
        sent = await self.send(None, content="✅ Playlist renamed.")
        self.assertIsInstance(sent, discord.Embed)
        self.assertEqual((sent.title, sent.description), (None, "✅ Playlist renamed."))
        self.assertEqual(await self.send(None, content="There's nothing to snipe!"), "There's nothing to snipe!")

    async def test_a_servers_own_reply_never_gets_a_tick(self):
        text = {"ping": {"text": "Pong: {result}", "style": "embed"}}
        sent = await self.send(discord.Embed(description="101ms", colour=theme.SUCCESS), responses=text,
                               classic=card("Connection status", "101 ms"))
        self.assertEqual(sent.description, "Pong: 101 ms")


class WordingTests(unittest.TestCase):
    def test_cards_have_no_jargon_or_who_asked_footers(self):
        problems = []
        for folder in ("community", "core", "lastfm", "moderation", "security", "utilities"):
            for path in (PROJECT / folder).rglob("*.py"):
                for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                    if not isinstance(call, ast.Call):
                        continue
                    name = getattr(call.func, "attr", getattr(call.func, "id", ""))
                    if name not in {"card", "Embed", "field", "add_field", "set_footer", "set_author", "notice"}:
                        continue
                    text = " ".join(words(part) for part in [*call.args, *(item.value for item in call.keywords)])
                    if JARGON.search(text) or (name == "set_footer" and CREDITS.search(text)):
                        problems.append(f"{path.relative_to(PROJECT).as_posix()}:{call.lineno} {text[:90]}")
        self.assertEqual(problems, [])
