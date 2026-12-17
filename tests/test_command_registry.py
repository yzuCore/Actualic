"""Which commands exist, where they may be used, and how they start up."""
import ast
import json
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

import bot
import bot as botmod
from community.privacy import Privacy
from security.message_recovery import MessageRecovery
from tests.fixtures import TempFolderCase
from utilities import community_commands

ROOT = Path(__file__).resolve().parent.parent


class CommandRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_original_command_is_still_registered(self):
        original = Path(__file__).parent / "original_command_names.json"
        names = json.loads(original.read_text(encoding="utf-8"))
        had_cog = botmod.bot.get_cog("Community") is not None
        if not had_cog:
            await botmod.bot.add_cog(community_commands.CommunityCommands())
        try:
            self.assertEqual(
                [name for name in names if botmod.bot.get_command(name) is None], []
            )
        finally:
            if not had_cog:
                await botmod.bot.remove_cog("Community")
        self.assertGreaterEqual(len(botmod.bot.commands), 39)
        self.assertEqual(
            {cmd.name for cmd in botmod.bot.tree.get_commands()},
            {"enable_snipe", "disable_snipe", "fm", "fmlogin", "fmartist", "fmalbum", "fmreport", "help"},
        )

    def test_no_unsafe_execution_or_antinuke_handlers(self):
        tree = ast.parse((ROOT / "bot.py").read_text(encoding="utf-8"))
        self.assertFalse(
            any(
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id in {"eval", "exec", "compile", "__import__"}
                for n in ast.walk(tree)
            )
        )
        events = [
            n.name
            for n in tree.body
            if isinstance(n, ast.AsyncFunctionDef) and n.name.startswith("on_")
        ]
        self.assertEqual(
            set(events),
            {"on_ready", "on_message", "on_message_delete", "on_command_error"},
        )

    async def test_server_commands_are_refused_in_direct_messages_but_fm_is_not(self):
        ctx = NS(guild=None, command=NS(name="snipe", root_parent=None))
        with self.assertRaises(botmod.commands.NoPrivateMessage):
            await botmod.guild_context(ctx)
        ctx.command.name = "fm"
        self.assertTrue(await botmod.guild_context(ctx))

    async def test_slash_sync_failure_does_not_prevent_startup(self):
        client = botmod.ActualicBot(command_prefix="?", intents=discord.Intents.none())
        client.update_announcer = None
        with patch.object(
            client.tree,
            "sync",
            AsyncMock(
                side_effect=discord.HTTPException(
                    NS(status=503, reason="Unavailable"), "fixture"
                )
            ),
        ):
            async with client:
                await client.setup_hook()

    def test_nested_command_names_are_case_insensitive(self):
        self.assertIsNotNone(bot.bot.get_command("SECURITY SeTuP"))

    def test_no_command_runs_code_from_discord(self):
        for name in ("eval", "exec", "diagnostics"):
            self.assertIsNone(bot.bot.get_command(name), name)


class AppCommandPayloadTests(TempFolderCase):
    async def test_application_command_payload_has_valid_descriptions(self):
        async with commands.Bot(
            command_prefix="?", intents=discord.Intents.none()
        ) as bot:
            await bot.add_cog(Privacy(bot))
            cog = MessageRecovery(bot, self.root)
            await bot.add_cog(cog)
            commands_by_name = {
                command.name: command.to_dict(bot.tree)
                for command in bot.tree.get_commands()
            }
            self.assertIn("mydata", commands_by_name)
            self.assertIn("Save for channel recovery", commands_by_name)
            for command in commands_by_name.values():
                if command["type"] == 1:
                    self.assertTrue(
                        1 <= len(command["description"]) <= 100, command["name"]
                    )
            await bot.remove_cog("MessageRecovery")
