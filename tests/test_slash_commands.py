import asyncio
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from inspect import Parameter
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands
from discord.ext.commands.view import StringView

with contextlib.redirect_stdout(io.StringIO()):
    import bot as app
from core import slash_commands as slash
from core.command_ui import BriefUsageError, public_command

NUMBER = 123456789012345678
ROOT = Path(__file__).resolve().parents[1]
OWN = "ACTUALIC_SLASH_TESTS"


class OwnProcess(unittest.TestCase):
    def test_slash_commands_in_a_process_of_their_own(self):
        done = subprocess.run([sys.executable, "-B", "-m", "unittest", "tests.test_slash_commands"], cwd=ROOT, text=True,
                              env={**os.environ, OWN: "1"}, capture_output=True, encoding="utf-8", timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        self.assertIn("Ran 12 tests", done.stderr)


def load_tests(loader, tests, pattern):
    if os.environ.get(OWN):
        return unittest.TestSuite(loader.loadTestsFromTestCase(kind) for kind in (ReadingTests, ListTests, RunTests))
    return loader.loadTestsFromTestCase(OwnProcess)


def setUpModule():
    if not os.environ.get(OWN):
        return
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        asyncio.run(app.bot.setup_features(Path(folder), offline=True))


def typed_commands():
    return [command for command in app.bot.walk_commands() if public_command(command)]


def picked(kind):
    if kind is discord.User:
        return Mock(spec=discord.Member, id=NUMBER)
    if kind is discord.Role or getattr(kind, "__args__", None):
        return Mock(spec=discord.Role, id=NUMBER)
    if kind is discord.TextChannel:
        return NS(id=NUMBER, type=discord.ChannelType.text)
    if kind is discord.CategoryChannel:
        return NS(id=NUMBER, type=discord.ChannelType.category)
    return {bool: True, int: 7}.get(kind, 'two "words" here')


async def read(command, text):
    ctx = NS(message=NS(attachments=[]), view=StringView(text), bot=app.bot, guild=None)
    root = command.root_parent or command
    ctx.view.skip_string(root.name)
    found = root
    if isinstance(root, commands.Group):
        before = ctx.view.index
        ctx.view.skip_ws()
        found = root.all_commands.get(ctx.view.get_word()) or root
        if found is root:
            ctx.view.index = before
    with patch("discord.ext.commands.core.run_converters", AsyncMock(side_effect=lambda ctx, kind, value, param: value)):
        await found._parse_arguments(ctx)
    return found, [*ctx.args[2 if found.cog else 1:], *ctx.kwargs.values()]


class ReadingTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_answer_reaches_its_own_option(self):
        checked = 0
        for command in typed_commands():
            if getattr(command, "app_command", None):
                continue
            checked += 1
            params = list(command.clean_params.values())
            given = {param.name: picked(slash.option_type(param)) for param in params}
            with self.subTest(command=command.qualified_name):
                found, answers = await read(command, slash.typed(command, params, given))
                self.assertIs(found, command)
                expected = [str(slash.written(param, given[param.name])) for param in params]
                if params and params[-1].kind is Parameter.VAR_POSITIONAL:
                    self.assertEqual(answers[:len(params) - 1], [plain(text) for text in expected[:-1]])
                else:
                    self.assertEqual([str(answer) for answer in answers], [plain(text) for text in expected])
        self.assertGreater(checked, 450)

    async def test_text_cannot_spill_into_the_next_option(self):
        command = app.bot.get_command("panic set")
        params = list(command.clean_params.values())
        _, answers = await read(command, slash.typed(command, params, {"action": 'hide" on', "value": "off"}))
        self.assertEqual(answers, ['hide" on', "off"])

    def test_a_gap_asks_for_the_missing_answer(self):
        command = app.bot.get_command("mute")
        params = list(command.clean_params.values())
        with self.assertRaisesRegex(BriefUsageError, "duration"):
            slash.typed(command, params, {"member": picked(discord.User), "reason": "Spam"})


def plain(text):
    return text[1:-1].replace('\\"', '"') if text.startswith('"') else text


class ListTests(unittest.TestCase):
    def test_every_typed_command_has_a_slash_version(self):
        missing = {command.qualified_name for command in typed_commands()} - set(slash.PATHS)
        self.assertEqual(missing, slash.SKIPPED)

    def test_every_listed_path_is_a_real_slash_command(self):
        real = {command.qualified_name for command in app.bot.tree.walk_commands()}
        self.assertEqual(set(slash.PATHS.values()) - real, set())

    def test_staff_groups_are_hidden_from_everyone_else(self):
        for command in app.bot.tree.get_commands(type=discord.AppCommandType.chat_input):
            if command.extras.get("typed"):
                hidden = bool(command.default_permissions and command.default_permissions.manage_messages)
                self.assertEqual(hidden, command.name in slash.STAFF, command.name)


class RunTests(unittest.IsolatedAsyncioTestCase):
    def interaction(self):
        channel = Mock(spec=discord.TextChannel, id=5, guild=NS(id=1, me=NS(id=2)))
        user = Mock(spec=discord.Member, id=NUMBER)
        return NS(client=Mock(), id=NUMBER, data={"type": 1}, message=None, channel=channel, channel_id=5, guild_id=1, user=user,
                  namespace=[], command=NS(name="ping"), _state=Mock(), command_failed=False, is_expired=lambda: False,
                  response=NS(defer=AsyncMock(), send_message=AsyncMock(), is_done=lambda: True), followup=NS(send=AsyncMock()),
                  app_permissions=discord.Permissions.all(), context=NS(dm_channel=False))

    async def run_as(self, name, given, *, stopped=False, invoke=None):
        interaction, command = self.interaction(), app.bot.get_command(name)
        ctx = app.ActualicContext(message=Mock(spec=discord.Message), bot=app.bot, view=StringView(""), interaction=interaction)
        ctx.message = object.__new__(discord.Message)
        ctx.send = AsyncMock()
        interaction.client = NS(get_guild=lambda _: object(), get_context=AsyncMock(return_value=ctx),
                                invoke=AsyncMock(side_effect=invoke), community=NS(guild_prefix=lambda _: "!"))
        with (patch.object(slash, "filtered", AsyncMock(return_value=stopped)),
              patch.object(slash, "scanned", AsyncMock(return_value=False))):
            await slash.run(interaction, command, list(command.clean_params.values()), given)
        return interaction, ctx

    async def test_it_runs_the_first_command_as_if_typed(self):
        interaction, ctx = await self.run_as("panic set", {"action": "hide", "value": "on"})
        self.assertEqual((ctx.command.name, ctx.invoked_with), ("panic", "panic"))
        self.assertEqual(ctx.message.content, '!panic set "hide" "on"')
        self.assertEqual(ctx.view.buffer[ctx.view.index:], ' set "hide" "on"')
        interaction.client.invoke.assert_awaited_once_with(ctx)

    async def test_filtered_words_never_reach_the_command(self):
        interaction, ctx = await self.run_as("mock", {"text": "something blocked"}, stopped=True)
        interaction.client.invoke.assert_not_awaited()
        self.assertIn("filters", ctx.send.await_args.kwargs["embed"].description)

    async def test_a_command_that_says_nothing_still_gets_an_answer(self):
        def done(ctx):
            ctx.args = [ctx]

        _, ctx = await self.run_as("ping", {}, invoke=done)
        self.assertEqual(ctx.send.await_args.args, ("✅ Done.",))
        _, ctx = await self.run_as("ping", {})
        self.assertIn("can’t use this", ctx.send.await_args.kwargs["embed"].title)

    async def test_what_went_wrong_is_the_only_answer(self):
        def fail(ctx):
            ctx.args, ctx.command_failed = [ctx], True

            async def explain():
                await asyncio.sleep(0.05)
                ctx.answered = True

            tasks.append(asyncio.create_task(explain()))

        tasks = []
        _, ctx = await self.run_as("ping", {}, invoke=fail)
        ctx.send.assert_not_awaited()

    async def test_nothing_is_deleted_or_reacted_to(self):
        _, ctx = await self.run_as("ping", {})
        self.assertIsNone(await ctx.message.delete())
        self.assertIsNone(await ctx.message.add_reaction("🍊"))

    async def test_servers_without_the_bot_are_told_to_add_it(self):
        interaction = self.interaction()
        interaction.client = NS(get_guild=lambda _: None)
        await slash.run(interaction, app.bot.get_command("ping"), [], {})
        self.assertIn("Add Actualic", interaction.response.send_message.await_args.args[0])
        interaction.response.defer.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
