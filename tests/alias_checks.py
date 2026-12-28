import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import discord
from discord.ext import commands

import bot as app
from community.settings import Community
from core import aliases
from core.aliases import SECTION, other_names
from core.help_ui import search_help_pages

BUILT_IN = {
    "disconnect": ("leave", "dc"), "quarantine": ("jail",), "quarantine release": ("unjail",), "play": ("p",), "join": ("connect",),
    "volume": ("vol",), "skip": ("next",), "clearqueue": ("cq",), "avatar": ("av", "pfp"), "userinfo": ("whois",),
    "serverinfo": ("si",), "channelinfo": ("ci",), "roleinfo": ("ri",), "timeoutlist": ("mutelist",), "purge": ("clear",),
    "help": ("cmds", "commands"), "voice permit": ("voice allow",), "voice disconnect": ("voice kick",), "download": ("dl",),
}


class BuiltInTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_built_in_alias_works_and_is_shown_in_help(self):
        with tempfile.TemporaryDirectory() as folder:
            await app.bot.setup_features(Path(folder), offline=True)
            ctx = NS(clean_prefix="?", guild=None, bot=app.bot)
            for name, others in BUILT_IN.items():
                command = app.bot.get_command(name)
                for other in others:
                    with self.subTest(alias=other):
                        self.assertIs(aliases.find(app.bot, None, other), command)
                        self.assertIn(other, other_names(command))
                        page, = search_help_pages(ctx, app.bot, other)
                        self.assertEqual(page.title, f"?{name}")
                        self.assertIn(f"`?{other}`", next(f.value for f in page.fields if f.name == "Also works"))
            taken = [name for command in app.bot.commands for name in (command.name, *command.aliases)]
            self.assertFalse(set(aliases.SHORTCUTS) & set(taken))
            for target in aliases.SHORTCUTS.values():
                self.assertTrue(aliases.approved(app.bot.get_command(target)))

    async def test_the_real_bot_runs_unjail_as_the_release_command(self):
        with tempfile.TemporaryDirectory() as folder:
            await app.bot.setup_features(Path(folder), offline=True)
            app.bot.community = Community(Path(folder))
            member = mock.Mock(spec=discord.Member, id=5, bot=False, guild_permissions=discord.Permissions(manage_guild=True))
            channel = mock.Mock(permissions_for=lambda _: member.guild_permissions)
            message = mock.Mock(content="?unjail @someone", author=member, channel=channel, _state=app.bot._connection, attachments=[],
                                guild=NS(id=10, owner_id=1, me=NS(id=99, display_name="Actualic")))
            with mock.patch.object(app.bot._connection, "user", NS(id=99)):
                ctx = await app.bot.get_context(message)
            self.assertEqual(ctx.command.qualified_name, "quarantine")
            with self.assertRaises(commands.MissingPermissions):
                await ctx.command.invoke(ctx)
            self.assertEqual(ctx.command.qualified_name, "quarantine release")

    async def test_help_shows_a_servers_own_names(self):
        with tempfile.TemporaryDirectory() as folder:
            await app.bot.setup_features(Path(folder), offline=True)
            app.bot.community = Community(Path(folder))
            await app.bot.community.change_entries(10, SECTION, set_values={"gone": "disconnect"})
            page, = search_help_pages(NS(clean_prefix="?", guild=NS(id=10), bot=app.bot), app.bot, "?gone")
            self.assertEqual(page.title, "?disconnect")
            self.assertEqual(next(f.value for f in page.fields if f.name == "In this server"), "`?gone`")


if __name__ == "__main__":
    unittest.main()
