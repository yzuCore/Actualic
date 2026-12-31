import logging
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

from core import modules as m
from core.help_catalogue import CATEGORIES

ROOT = Path(__file__).resolve().parents[1]


class Thing(commands.Cog):
    def __init__(self, ctx, loaded=None):
        self.ctx, self.loaded = ctx, loaded

    async def cog_load(self):
        if self.loaded is not None:
            self.loaded.append(True)

    @commands.command(name="modtestping")
    async def ping(self, ctx):
        pass


class Broken(commands.Cog):
    def __init__(self, ctx):
        raise RuntimeError("no")


def module(name="thing", **kwargs):
    return m.Module(name=name, title=name.title(), **kwargs)


class ModuleTests(unittest.TestCase):
    def test_names_and_needs_are_checked(self):
        for bad in ("X", "a", "has space", "under_score"):
            with self.assertRaises(ValueError):
                module(bad)
        with self.assertRaises(ValueError):
            module(needs=("LASTFM_API_KEY",))
        thing = module(needs=("env:ACTUALIC_TEST_SETTING", "import:not_a_real_package_xyz", "import:json"))
        self.assertEqual(thing.missing({}), ["ACTUALIC_TEST_SETTING is not set",
                                             "the not_a_real_package_xyz package isn't installed"])
        self.assertEqual(thing.missing({"ACTUALIC_TEST_SETTING": "1"}),
                         ["the not_a_real_package_xyz package isn't installed"])

    def test_registry_checks_names_and_order(self):
        with self.assertRaisesRegex(ValueError, "Two modules"):
            m.Registry([module("one"), module("one")])
        with self.assertRaisesRegex(ValueError, "must load before"):
            m.Registry([module("two", requires=("one",)), module("one")])
        with self.assertLogs(m.LOG, "WARNING"):
            m.Registry([module("one")], config={"modules": {"disabled": ["typo"]}})

    def test_config_file_is_optional_and_checked(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(m.read_config(folder), {})
            (Path(folder) / "actualic.toml").write_text('[modules]\ndisabled = ["fortnite"]\n', encoding="utf-8")
            self.assertEqual(m.read_config(folder), {"modules": {"disabled": ["fortnite"]}})
            (Path(folder) / "actualic.toml").write_text("[modules\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "isn't valid TOML"):
                m.read_config(folder)

    def test_local_modules_load_and_broken_ones_are_skipped(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, body in (
                ("good", "from core.modules import Module\nMODULE = Module(name='local-good', title='Good')\n"),
                ("bad", "raise ImportError('broken')\n"),
            ):
                (root / "modules" / name).mkdir(parents=True)
                (root / "modules" / name / "__init__.py").write_text(body, encoding="utf-8")
            (root / "modules" / "notes").mkdir()
            sys.path.insert(0, folder)
            saved = {key: sys.modules.pop(key) for key in list(sys.modules) if key.split(".")[0] == "modules"}
            try:
                with self.assertLogs(m.LOG, "ERROR"):
                    found = m.local_modules(root)
            finally:
                sys.path.remove(folder)
                for key in [key for key in sys.modules if key.split(".")[0] == "modules"]:
                    del sys.modules[key]
                sys.modules.update(saved)
            self.assertEqual([module.name for module in found], ["local-good"])
            self.assertEqual(m.local_modules(root / "missing"), [])


class LoadingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
        self.addAsyncCleanup(self.bot.close)
        self.addCleanup(CATEGORIES["Utilities"].discard, "modtestping")

    async def test_cogs_load_with_context_and_file_their_commands(self):
        registry = m.Registry([module(category="Utilities", cogs=(Thing,))], config={"a": 1})
        await registry.setup_all(self.bot, "/tmp/runtime")
        cog = self.bot.get_cog("Thing")
        self.assertEqual((cog.ctx.bot, cog.ctx.runtime, cog.ctx.config), (self.bot, Path("/tmp/runtime"), {"a": 1}))
        self.assertIn("modtestping", CATEGORIES["Utilities"])
        self.assertEqual(registry.states["thing"], m.LOADED)
        await registry.setup_all(self.bot, "/tmp/runtime")
        self.assertEqual(len(self.bot.cogs), 1)

    async def test_off_skipped_and_dependent_modules(self):
        registry = m.Registry(
            [module("lastfm", needs=("env:ACTUALIC_TEST_UNSET",), cogs=(Thing,)),
             module("crowns", requires=("lastfm",), cogs=(Thing,)),
             module("fortnite", cogs=(Thing,))],
            config={"modules": {"disabled": ["fortnite"]}},
        )
        with patch.dict("os.environ", {}, clear=True), self.assertLogs(m.LOG, "INFO") as logs:
            await registry.setup_all(self.bot, ".")
        self.assertEqual(registry.states, {"lastfm": "ACTUALIC_TEST_UNSET is not set", "crowns": "needs lastfm",
                                           "fortnite": "off for this instance"})
        self.assertEqual(self.bot.cogs, {})
        self.assertIn("Lastfm: off, ACTUALIC_TEST_UNSET is not set.", "\n".join(logs.output))

    async def test_failures_stop_core_modules_but_not_optional_ones(self):
        with self.assertRaises(RuntimeError):
            await m.Registry([module(cogs=(Broken,))]).setup_all(self.bot, ".")
        registry = m.Registry([module(optional=True, cogs=(Thing, Broken))])
        with self.assertLogs(m.LOG, "ERROR"):
            await registry.setup_all(self.bot, ".")
        self.assertEqual(registry.states["thing"], "failed: RuntimeError")
        self.assertIsNone(self.bot.get_cog("Thing"))

    async def test_a_half_installed_optional_module_leaves_nothing_behind(self):
        async def listener(message):
            pass

        def half(ctx):
            @ctx.bot.command(name="modtesthalf")
            async def half_command(ctx):
                pass

            @ctx.bot.tree.command(name="modtesthalf", description="Half")
            async def half_slash(interaction):
                pass

            ctx.bot.add_listener(listener, "on_message")
            raise OSError("no disk")

        registry = m.Registry([module(optional=True, install=half), module("next", install=lambda ctx: None)])
        with self.assertLogs(m.LOG, "ERROR"):
            registry.install_all(self.bot, ".")
        self.assertEqual(registry.states, {"thing": "failed: OSError", "next": m.LOADED})
        self.assertIsNone(self.bot.get_command("modtesthalf"))
        self.assertIsNone(self.bot.tree.get_command("modtesthalf"))
        self.assertFalse(self.bot.extra_events.get("on_message"))
        with self.assertRaises(OSError):
            m.Registry([module(install=half)]).install_all(self.bot, ".")

    async def test_unknown_category_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "Unknown help category"):
            await m.Registry([module(category="Misc", cogs=(Thing,))]).setup_all(self.bot, ".")

    async def test_offline_tools_skip_background_work(self):
        loads = []
        make = lambda ctx: Thing(ctx, loads)
        await m.Registry([module("quiet", background=True, cogs=(make,))]).setup_all(self.bot, ".", offline=True)
        self.assertEqual(loads, [])
        await self.bot.remove_cog("Thing")
        await m.Registry([module("busy", cogs=(make,))]).setup_all(self.bot, ".", offline=True)
        self.assertEqual(loads, [True])

    def test_build_time_installs_get_a_context(self):
        seen = []
        registry = m.Registry([module("early", install=seen.append), module("plain")])
        registry.install_all(self.bot, ".")
        self.assertEqual([ctx.bot for ctx in seen], [self.bot])
        self.assertNotIn("plain", registry.states)


class BuiltinTests(unittest.TestCase):
    def test_uninstalled_parent_package_disables_a_dotted_dependency(self):
        module = m.Module("dotted", "Dotted", needs=("import:actualic_test_missing_parent.child",))
        self.assertIn("isn't installed", module.missing()[0])

    def test_builtin_modules_are_complete(self):
        manifest = set((ROOT / "management/source-manifest.txt").read_text(encoding="utf-8-sig").splitlines())
        modules = m.builtin_modules()
        self.assertEqual(len({module.name for module in modules}), len(modules))
        for module in modules:
            with self.subTest(module=module.name):
                if module.category is not None:
                    self.assertIn(module.category, CATEGORIES)
                self.assertTrue(module.files)
                for name in module.files:
                    self.assertTrue((ROOT / name).is_file(), name)
                    self.assertIn(name, manifest)
        for name in ("core/modules.py", "core/builtin_modules.py", "tests/test_modules.py"):
            self.assertIn(name, manifest)

    def test_the_bot_loads_its_modules(self):
        import bot as app

        names = [module.name for module in app.bot.module_registry.modules]
        self.assertIn("message-recovery", names)
        self.assertLess(names.index("suggestions"), names.index("saved-reasons"))
        self.assertLess(names.index("saved-reasons"), names.index("giveaways"))


    def test_the_bot_starts_with_every_leisure_feature_broken(self):
        script = textwrap.dedent("""
            import asyncio, dataclasses, logging, sys, tempfile
            from pathlib import Path
            from core import modules
            real = modules.builtin_modules
            def fail(ctx):
                raise RuntimeError("broken on purpose")
            def broken():
                return [dataclasses.replace(m, cogs=(fail,) if m.cogs else (), setup=fail if m.setup else None,
                                            install=fail if m.install else None) if m.optional else m for m in real()]
            modules.builtin_modules = broken
            logging.disable(logging.CRITICAL)
            import bot
            with tempfile.TemporaryDirectory() as folder:
                asyncio.run(bot.bot.setup_features(Path(folder), offline=True))
            states = bot.bot.module_registry.states
            failed = {name for name, state in states.items() if state != modules.LOADED}
            assert failed == {m.name for m in real() if m.optional}, failed
            assert len(failed) > 10
            for name in ("ban", "help", "antinuke", "privacy", "fm", "forgetprofile", "play"):
                assert bot.bot.get_command(name), name
        """)
        result = subprocess.run([sys.executable, "-B", "-W", "ignore", "-c", script], cwd=ROOT, capture_output=True, text=True,
                                encoding="utf-8", timeout=120, env={**os.environ, "PYTHON_DOTENV_DISABLED": "1"})
        self.assertEqual(result.returncode, 0, result.stderr[-1500:])

    def test_protection_and_privacy_features_must_load(self):
        optional = {module.name for module in m.builtin_modules() if module.optional}
        for module in m.builtin_modules():
            if module.files[0].startswith(("security/", "moderation/", "database/")) or module.forget_member:
                with self.subTest(module=module.name):
                    self.assertNotIn(module.name, optional - {"families", "fun-games", "fun-extras", "crowns", "birthdays", "economy"})

    def test_the_log_names_the_feature_that_failed_and_nothing_else(self):
        from management.monitor import SafeEvents

        def line(*args):
            return SafeEvents().format(logging.LogRecord("actualic.modules", logging.ERROR, "", 0, m.FAILED, args, None))

        self.assertTrue(line("Fortnite").endswith("Fortnite could not load; the bot carries on without it."))
        self.assertNotIn("secret", line("secret token"))


class PrivacyHookTests(unittest.IsolatedAsyncioTestCase):
    async def test_leaving_a_server_runs_every_forget_guild_hook(self):
        from community import privacy

        forgotten = []
        modules = (module("one", forget_guild=lambda root, guild: forgotten.append(("one", guild))),
                   module("two", forget_guild=lambda root, guild: forgotten.append(("two", guild)),
                          left_guild=lambda root, guild: forgotten.append(("two, members only", guild))),
                   module("three", forget_guild=lambda root, guild: forgotten.append(("three", guild))))
        remove = Mock()
        bot = NS(clear_snipes=Mock(), forget_snipe_policy=AsyncMock(), community=NS(state=NS(remove=remove)),
                 protection=NS(state=NS(remove=remove)), honeypot=NS(settings=NS(remove=remove)))
        with tempfile.TemporaryDirectory() as folder, patch.object(privacy, "RUNTIME", Path(folder)), \
                patch.object(privacy, "known_modules", lambda: modules), \
                patch.object(privacy, "_connection") as connection:
            connection.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = None
            await privacy.Privacy(bot).on_guild_remove(NS(id=10))
            self.assertEqual(forgotten, [("one", 10), ("two, members only", 10), ("three", 10)])
            remove.assert_not_called()
            await privacy.Privacy(bot).forget_server(NS(id=10))
        self.assertEqual(forgotten[3:], [("one", 10), ("two", 10), ("three", 10)])
        self.assertEqual(remove.call_count, 3)


class ComingBackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from community.retention import Retention

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.here = Path(folder.name), {}
        self.settings, self.personas = NS(forget_server=AsyncMock()), NS(restore=AsyncMock())
        store = NS(data={})
        self.saved = NS(data={"10": {}, "note": {}})
        self.bot = NS(get_guild=self.here.get, cogs={"One": self.settings, "Two": object()}, get_cog=lambda name: self.personas,
                      community=NS(state=self.saved), protection=NS(state=store), honeypot=NS(settings=store))
        self.cog = Retention(self.bot, self.root)

    def left(self):
        from community.retention import departures

        return departures(self.root)

    async def test_an_invite_back_stops_the_clock(self):
        guild = NS(id=10)
        self.assertFalse(await self.cog.returned(guild))
        await self.cog.on_guild_remove(guild)
        self.assertEqual(list(self.left()), [10])
        self.assertTrue(await self.cog.returned(guild))
        self.assertEqual(self.left(), {})
        self.settings.forget_server.assert_not_awaited()

    async def test_settings_go_after_ninety_days_and_a_failure_is_tried_again(self):
        from community import retention

        await self.cog.on_guild_remove(NS(id=10))
        await self.cog.settle()
        self.settings.forget_server.assert_not_awaited()
        retention.departures(self.root, "UPDATE departures SET left_at=left_at-?", 90 * 86400)
        self.settings.forget_server.side_effect = OSError
        with self.assertRaises(OSError):
            await self.cog.settle()
        self.assertEqual(list(self.left()), [10])
        self.settings.forget_server.side_effect = None
        self.saved.data.clear()
        await self.cog.settle()
        self.assertEqual(self.settings.forget_server.await_args.args[0].id, 10)
        self.assertEqual(self.left(), {})

    async def test_changes_while_offline_are_noticed_at_startup(self):
        await self.cog.settle()
        self.assertEqual(list(self.left()), [10])
        self.here[10] = NS(id=10)
        await self.cog.settle()
        self.assertEqual(self.left(), {})
        self.personas.restore.assert_awaited_once_with(self.here[10])


if __name__ == "__main__":
    unittest.main()
