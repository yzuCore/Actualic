import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from community.settings import Community
from core import aliases
from core.aliases import LIMIT, SECTION, Aliases, server_aliases
from core.command_ui import ActualicContext, UsageError


class PretendBot(commands.Bot):
    async def get_context(self, origin, /, *, cls=ActualicContext):
        return aliases.apply(await super().get_context(origin, cls=cls))


class AliasTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bot = self.bot = PretendBot(command_prefix="?", case_insensitive=True, help_command=None, intents=discord.Intents.none())
        bot.community, bot.ran = Community(Path(tmp.name)), []
        bot._connection.user = NS(id=99, display_name="Actualic")

        @bot.command(aliases=["leave"])
        @commands.cooldown(1, 60, commands.BucketType.user)
        async def disconnect(ctx, *, rest=""):
            bot.ran.append(("disconnect", rest))

        @bot.command()
        @commands.has_guild_permissions(ban_members=True)
        async def ban(ctx, *, rest=""):
            bot.ran.append(("ban", rest))

        @bot.group(invoke_without_command=True, case_insensitive=True)
        async def quarantine(ctx, *, rest=""):
            bot.ran.append(("quarantine", rest))

        @quarantine.command(name="release")
        @commands.has_guild_permissions(administrator=True)
        async def release(ctx, *, rest=""):
            bot.ran.append(("quarantine release", rest))

        @bot.command()
        @commands.is_owner()
        async def maintenance(ctx):
            bot.ran.append(("maintenance", ""))

        @bot.command(hidden=True)
        async def eval(ctx):
            bot.ran.append(("eval", ""))

        self.cog = Aliases(bot)
        await bot.add_cog(self.cog)

    async def type(self, text, guild=10, user=5, **perms):
        permissions = discord.Permissions(**perms)
        author = mock.Mock(spec=discord.Member, id=user, bot=False, guild_permissions=permissions)
        place = NS(id=guild, owner_id=1, me=NS(id=99, display_name="Actualic", guild_permissions=discord.Permissions.all())) if guild else None
        message = mock.Mock(content=text, author=author, guild=place, _state=self.bot._connection, attachments=[],
                            edited_at=None, created_at=discord.utils.utcnow())
        ctx = await self.bot.get_context(message)
        ctx.send = AsyncMock()
        if ctx.command is None:
            return None
        await ctx.command.invoke(ctx)
        return ctx.send.await_args.kwargs["embed"].description if ctx.send.await_args else ctx

    async def add(self, text, **options):
        return await self.type(f"?alias add {text}", administrator=True, **options)

    async def test_an_alias_runs_the_command_with_what_follows_it(self):
        self.assertIn("`?gone` now runs `?disconnect`", await self.add("gone disconnect"))
        await self.add("cell ?Quarantine  RELEASE")
        await self.type("?GONE now please")
        await self.type("?cell @someone  now", administrator=True)
        self.assertEqual(self.bot.ran, [("disconnect", "now please"), ("quarantine release", "@someone  now")])

    async def test_a_group_alias_still_reaches_its_subcommands(self):
        await self.add("cage quarantine")
        await self.type("?cage release @someone", administrator=True)
        await self.type("?cage @someone")
        self.assertEqual(self.bot.ran, [("quarantine release", "@someone"), ("quarantine", "@someone")])

    async def test_permissions_and_cooldowns_belong_to_the_command(self):
        await self.add("gone disconnect")
        await self.add("yeet ban")
        await self.add("free quarantine release")
        for text in ("?yeet @someone", "?free @someone", "?unjail @someone"):
            with self.subTest(text=text), self.assertRaises(commands.MissingPermissions):
                await self.type(text)
        await self.type("?disconnect")
        with self.assertRaises(commands.CommandOnCooldown):
            await self.type("?gone")
        self.assertEqual(self.bot.ran, [("disconnect", "")])

    async def test_only_administrators_change_aliases_and_anyone_can_look(self):
        for text in ("?alias add gone disconnect", "?alias remove gone"):
            with self.subTest(text=text), self.assertRaises(commands.MissingPermissions):
                await self.type(text, manage_guild=True)
        self.assertIn("hasn't added any", await self.type("?alias list"))

    async def test_each_server_has_its_own(self):
        await self.add("gone disconnect")
        self.assertIsNone(await self.type("?gone", guild=11))
        self.assertIsNone(await self.type("?gone", guild=None))
        await self.add("gone ban", guild=11)
        self.assertEqual(server_aliases(self.bot, 10), {"gone": "disconnect"})
        self.assertEqual(server_aliases(self.bot, 11), {"gone": "ban"})

    async def test_names_already_in_use_are_explained(self):
        await self.add("gone disconnect")
        for text, words in (("leave disconnect", "already runs `?disconnect`, so there's nothing to add"),
                            ("gone leave", "already runs `?disconnect`, so there's nothing to add"),
                            ("unjail quarantine release", "nothing to add"), ("unjail ban", "Actualic's name for `?quarantine release`"),
                            ("gone ban", "Remove it first with `?alias remove gone`"), ("ban disconnect", "already Actualic's name"),
                            ("leave ban", "already Actualic's name for `?disconnect`")):
            with self.subTest(text=text), self.assertRaises(UsageError) as caught:
                await self.add(text)
            self.assertIn(words, str(caught.exception))
        self.assertEqual(server_aliases(self.bot, 10), {"gone": "disconnect"})

    async def test_only_approved_commands_and_plain_names(self):
        for text, words in (("up maintenance", "can't have an alias"), ("run eval", "can't have an alias"), ("a alias add", "can't have an alias"),
                            ("x nothing", "no command called"), ("bye disconnect now", "leave out anything after it"),
                            ("b@d disconnect", "letters, numbers"), ("a" * 25 + " disconnect", "letters, numbers"), ("`x` disconnect", "letters, numbers")):
            with self.subTest(text=text), self.assertRaises(UsageError) as caught:
                await self.add(text)
            self.assertIn(words, str(caught.exception))
        self.assertEqual(server_aliases(self.bot, 10), {})

    async def test_an_alias_to_an_alias_points_at_the_command(self):
        await self.add("gone disconnect")
        await self.add("bye gone")
        await self.add("free unjail")
        await self.type("?alias remove gone", administrator=True)
        self.assertEqual(server_aliases(self.bot, 10), {"bye": "disconnect", "free": "quarantine release"})

    async def test_removed_aliases_stop_working_and_leave_the_list(self):
        await self.add("gone disconnect")
        self.assertIn("`?gone` → `?disconnect`", await self.type("?alias"))
        self.assertIn("is gone", await self.type("?alias remove ?gone", administrator=True))
        self.assertIsNone(await self.type("?gone"))
        await self.add("bye leave")
        self.assertEqual(server_aliases(self.bot, 10), {"bye": "disconnect"})
        for name, words in (("gone", "no alias called"), ("leave", "Actualic's own names"), ("unjail", "Actualic's own names")):
            with self.subTest(name=name), self.assertRaises(UsageError) as caught:
                await self.type(f"?alias remove {name}", administrator=True)
            self.assertIn(words, str(caught.exception))

    async def test_a_full_list_fits_and_stops_there(self):
        saved = {f"{n:02d}" + "x" * 22: "quarantine release" for n in range(LIMIT)}
        await self.bot.community.change_entries(10, SECTION, set_values=saved)
        text = await self.type("?alias list", administrator=True)
        self.assertEqual(text.count("→"), LIMIT)
        with self.assertRaisesRegex(UsageError, f"already has {LIMIT}"):
            await self.add("extra ban")

    async def test_old_or_damaged_entries_do_nothing(self):
        await self.bot.community.change_entries(10, SECTION, set_values={
            "old": "no such command", "leave": "ban", "up": "maintenance", "extra": "ban now", "loop": "loop", "n": 5, "bad name": "ban"})
        for text in ("?old", "?up", "?extra", "?loop", "?n", "?bad name"):
            with self.subTest(text=text):
                self.assertIsNone(await self.type(text, administrator=True))
        await self.type("?leave", administrator=True)
        self.assertEqual(self.bot.ran, [("disconnect", "")])
        listed = await self.type("?alias")
        self.assertIn("that command has gone", listed)
        self.assertIn("now one of Actualic's own names", listed)
        self.bot.community.change(10, **{SECTION: ["not", "a", "dict"]})
        self.assertEqual(server_aliases(self.bot, 10), {})

    async def test_a_servers_own_automation_command_wins(self):
        await self.add("gone disconnect")
        rules = [{"trigger": "command", "match": name} for name in ("leave", "gone", "unjail", "ban", "mine")]
        self.bot.staff_ops = NS(enabled=lambda guild, module: guild.id == 10, config=lambda guild: {"automation": {"rules": rules}})
        for text in ("?leave", "?gone", "?unjail @someone"):
            with self.subTest(text=text):
                self.assertIsNone(await self.type(text, administrator=True))
        await self.type("?ban", ban_members=True)
        await self.type("?leave", guild=11)
        self.assertEqual(self.bot.ran, [("ban", ""), ("disconnect", "")])
        with self.assertRaisesRegex(UsageError, "own automation command"):
            await self.add("mine disconnect")


class RealBotTests(unittest.TestCase):
    def test_built_in_aliases_and_help_in_the_real_bot(self):
        done = subprocess.run([sys.executable, "-B", "-m", "unittest", "tests.alias_checks"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", cwd=Path(__file__).resolve().parent.parent, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-4000:])
        self.assertIn("Ran 3 tests", done.stderr)


if __name__ == "__main__":
    unittest.main()
