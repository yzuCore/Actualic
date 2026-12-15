"""Error replies say what happened, what to do and how to type the command, in plain words."""
import ast
from pathlib import Path
import re
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

from discord.ext import commands

import bot as app
from core.clear_errors import plain_reason, problem_embed
from core.command_input import ServiceError, send_command_error
from core.command_ui import BriefUsageError, UsageError
from tests.fixtures import shown

ROOT = Path(__file__).resolve().parents[1]
CODE = "audio community core lastfm moderation security utilities".split()
TECHNICAL = re.compile(
    r"\b(arguments?|parameters?|invalid|module|KiB|MiB|cache|Lavalink|hierarchy|destination|revision|payload|"
    r"pagination|journal|delegated|configured|API key|native|effective|unambiguous)\b", re.I)
# Raised while starting or testing the bot, so only the person running it sees them.
FOR_OPERATORS = {"core/modules.py", "core/update_announcer.py", "core/badges.py"}


def error_messages():
    for path in [ROOT / "bot.py", *(file for folder in CODE for file in sorted((ROOT / folder).rglob("*.py")))]:
        name = path.relative_to(ROOT).as_posix()
        if name in FOR_OPERATORS:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and node.exc.args and ast.unparse(
                node.exc.func
            ) in {"UsageError", "BriefUsageError", "ServiceError", "LastFmError", "OwnerSettingsRequired"}:
                text = "".join(part.value for part in ast.walk(node.exc.args[0])
                               if isinstance(part, ast.Constant) and isinstance(part.value, str))
                yield f"{name}:{node.lineno}", text


class ErrorReplyTests(unittest.IsolatedAsyncioTestCase):
    async def reply(self, error, command=app.mute, prefix="!", **extra):
        ctx = NS(command=command, clean_prefix=prefix, send=AsyncMock(), **extra)
        await send_command_error(ctx, error)
        return shown(ctx.send)

    async def test_forgetting_the_member_says_who_and_shows_an_example(self):
        reply = await self.reply(commands.MissingRequiredArgument(app.mute.clean_params["member"]))
        self.assertIn("You didn't say who to mute.", reply)
        self.assertIn("`!mute @Member", reply)
        self.assertIn("`!help mute`", reply)
        self.assertNotIn("ACT-", reply)

    async def test_a_word_where_a_number_belongs_is_explained(self):
        purge = app.bot.get_command("purge")
        reply = await self.reply(commands.BadArgument("PRIVATE"), purge, current_parameter=purge.clean_params["amount"])
        self.assertIn("The **number of messages** has to be a whole number", reply)
        self.assertIn("`!purge 20`", reply)
        self.assertNotIn("PRIVATE", reply)

    async def test_example_is_left_out_when_typing_was_not_the_problem(self):
        self.assertNotIn("For example", await self.reply(UsageError("Music isn't working right now.")))
        self.assertNotIn("For example", await self.reply(BriefUsageError("Choose another member.")))
        self.assertIn("For example", await self.reply(UsageError("Choose a whole number from 1 to 5.")))

    async def test_only_real_faults_keep_a_reference_for_support(self):
        self.assertRegex(await self.reply(ServiceError("That song wouldn't play.")), r"send support this: `ACT-\w+-01` `[a-f0-9]{16}`")
        self.assertNotIn("send support this", await self.reply(commands.NoPrivateMessage()))

    async def test_example_uses_the_prefix_of_the_server(self):
        embed = problem_embed("That didn't work", "Run `?play` first.", command=app.kick, prefix=".", example=True)
        self.assertIn("Run `.play` first.", embed.description)
        self.assertIn("`.kick @Member", embed.description)


class PlainWordingTests(unittest.TestCase):
    def test_error_messages_avoid_technical_words(self):
        technical = [f"{place}: {text}" for place, text in error_messages() if TECHNICAL.search(text)]
        self.assertEqual(technical, [], "Say it in everyday words.")

    def test_python_error_text_is_never_shown(self):
        for broken in (lambda: int("abc"), lambda: {}["missing"], lambda: float("x")):
            with self.assertRaises((ValueError, KeyError)) as caught:
                broken()
            self.assertIn("Compare it with the example", plain_reason(caught.exception))
        self.assertEqual(plain_reason(ValueError("Choose alert or delete.")), "Choose alert or delete.")


if __name__ == "__main__":
    unittest.main()
