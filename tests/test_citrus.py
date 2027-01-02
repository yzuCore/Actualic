import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from citrus import engine

EXAMPLES = Path(__file__).resolve().parents[1] / "citrus" / "examples"
CONTEXT = {"args": [], "text": "", "prefix": ".", "author": {"id": "7", "name": "a", "display_name": "Ann", "mention": "@Ann"},
           "server": {"id": "1", "name": "S", "member_count": 3}, "channel": {"id": "2", "name": "general"}}


class ServerOwnerTests(unittest.TestCase):
    def run_example(self, guild):
        from utilities.citrus_scripts import context

        member = SimpleNamespace(id=5, name="sam", display_name="Sam", mention="<@5>")
        ctx = SimpleNamespace(guild=guild, channel=SimpleNamespace(id=2, name="general"), author=member, clean_prefix=".")
        source = (Path(engine.__file__).parent / "examples/owner.lua").read_text(encoding="utf-8")
        return engine.run_command(source, "owner.lua", "owner", context(ctx, "")).replies[0]

    def test_a_script_can_show_who_owns_the_server(self):
        guild = SimpleNamespace(id=1, name="S", member_count=2, owner_id=77, owner=None)
        self.assertEqual(self.run_example(guild)["description"], "👑 **S** is owned by <@77>")

    def test_a_missing_owner_is_explained_not_a_crash(self):
        self.assertIn("can't see who owns", self.run_example(SimpleNamespace(id=1, name="S", member_count=2))["text"])


def script(body, name="test"):
    return f'command {{ name = "{name}", run = function(ctx)\n{body}\nend }}'


def run(body, **kwargs):
    return engine.run_command(script(body), "test.lua", "test", dict(CONTEXT, **kwargs))


def finishes(function, seconds=15):
    outcome = {}
    thread = threading.Thread(target=lambda: outcome.setdefault("error", _catch(function)), daemon=True)
    thread.start()
    thread.join(seconds)
    return not thread.is_alive(), outcome.get("error")


def _catch(function):
    try:
        function()
    except engine.ScriptError as error:
        return str(error)
    return None


@unittest.skipUnless(engine.available(), "lupa isn't installed")
class WordTests(unittest.TestCase):
    def test_quoted_words_stay_together_and_apostrophes_are_ordinary(self):
        for text, words in ((" add  5 ", ["add", "5"]), ('say "hello there" now', ["say", "hello there", "now"]),
                            ("\u201chello there\u201d", ["hello there"]), ("don't say it's bob's", ["don't", "say", "it's", "bob's"]),
                            ('"unfinished quote', ['"unfinished', "quote"]), ('5" tall', ['5"', "tall"]),
                            (r"C:\new folder", [r"C:\new", "folder"]), ('set ""', ["set", ""]), ("", [])):
            with self.subTest(text=text):
                self.assertEqual(engine.split_words(text), words)


class SandboxTests(unittest.TestCase):
    def test_example_scripts_load_and_reply(self):
        names = {path.name: [c.name for c in engine.load_script(path.read_text(encoding="utf-8"), path.name)]
                 for path in EXAMPLES.glob("*.lua")}
        self.assertEqual(names["tally.lua"], ["tally", "tallyreset"])
        result = engine.run_command((EXAMPLES / "toss.lua").read_text(encoding="utf-8"), "toss.lua", "toss", CONTEXT)
        self.assertIn(result.replies[0]["title"], ("🪙 Heads", "🪙 Tails"))

    def test_stores_carry_values_between_runs(self):
        source = (EXAMPLES / "tally.lua").read_text(encoding="utf-8")
        first = engine.run_command(source, "tally.lua", "tally", dict(CONTEXT, args=["4"]))
        second = engine.run_command(source, "tally.lua", "tally", dict(CONTEXT, args=["3"]), first.store)
        self.assertEqual(second.store, {"total": 7})
        self.assertEqual(second.replies[0]["title"], "🍊 Tally: 7")
        streak = engine.run_command((EXAMPLES / "streak.lua").read_text(encoding="utf-8"), "streak.lua", "streak", CONTEXT)
        self.assertEqual(streak.user_store["streak"], 1)

    def test_scripts_cannot_reach_files_python_or_loaders(self):
        for name in ("io", "require", "load", "loadfile", "dofile", "debug", "package", "python", "coroutine",
                     "collectgarbage"):
            with self.subTest(name=name):
                self.assertEqual(run(f'ctx:reply(type({name}))').replies[0]["text"], "nil")
        self.assertEqual(run('ctx:reply(type(os.execute) .. type(os.remove) .. type(string.dump))').replies[0]["text"],
                         "nilnilnil")
        self.assertEqual(run('ctx:reply(type(("").dump))').replies[0]["text"], "nil")

    def test_endless_loops_are_stopped_even_inside_pcall(self):
        for body in ("while true do end",
                     "while true do pcall(function() while true do end end) end",
                     "local function f() return f() end f()"):
            with self.subTest(body=body):
                done, error = finishes(lambda: run(body))
                self.assertTrue(done, "the script kept running")
                self.assertIsNotNone(error)

    def test_memory_hogs_and_finalisers_are_refused(self):
        done, error = finishes(lambda: run('local t = {} for i = 1, 1e8 do t[i] = ("x"):rep(64) .. i end'))
        self.assertTrue(done)
        self.assertIn("memory", error.lower())
        with self.assertRaisesRegex(engine.ScriptError, "__gc"):
            run('setmetatable({}, { __gc = function() while true do end end })')

    def test_errors_name_the_line_and_bad_text_is_still_sent(self):
        with self.assertRaisesRegex(engine.ScriptError, r"test\.lua:3:"):
            run("local x = nil\nreturn x.y")
        self.assertEqual(run('ctx:reply(string.char(255) .. "ok")').replies[0]["text"], "�ok")
        with self.assertRaisesRegex(engine.ScriptError, "at most 3"):
            run('for i = 1, 4 do ctx:reply("hi") end')

    def test_bad_definitions_are_explained_when_loading(self):
        cases = {'command { name = "Bad Name", run = print }': "lowercase",
                 'command { name = "x" }': "run function",
                 'command { name = "x", run = print, permission = "root" }': "permission must be",
                 "this is not lua": "test.lua"}
        for source, message in cases.items():
            with self.subTest(source=source), self.assertRaisesRegex(engine.ScriptError, message):
                engine.load_script(source, "test.lua")


@unittest.skipUnless(engine.available(), "lupa isn't installed")
class CitrusCommandLineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.script = self.root / "count.lua"
        self.script.write_text(script('ctx:reply(ctx.store:increment("n"))'), encoding="utf-8")

    def cli(self, *args):
        from contextlib import redirect_stdout
        from io import StringIO

        from citrus.__main__ import main

        out = StringIO()
        with redirect_stdout(out):
            code = main([str(arg) for arg in args])
        return code, out.getvalue()

    def test_missing_and_unreadable_scripts_are_explained(self):
        code, out = self.cli("check", self.root / "nope.lua")
        self.assertEqual((code, "There's no script" in out), (1, True))
        (self.root / "bad.lua").write_bytes(b"\xff\xfe nonsense")
        self.assertIn("isn't UTF-8", self.cli("run", self.root / "bad.lua", "test")[1])
        self.assertIn("is a folder", self.cli("check", self.root)[1])

    def test_broken_or_oddly_shaped_store_files_are_explained(self):
        store = self.root / "store.json"
        for text, words in (("{nope", "isn't valid JSON"), ("[1, 2]", "JSON object"),
                            ('{"store": [1]}', "each be a JSON object")):
            with self.subTest(text=text):
                store.write_text(text, encoding="utf-8")
                code, out = self.cli("run", self.script, "test", "--store", store)
                self.assertEqual(code, 1)
                self.assertIn(words, out)
        store.unlink()
        self.assertEqual(self.cli("run", self.script, "test", "--store", store)[0], 0)
        self.assertIn("2", self.cli("run", self.script, "test", "--store", store)[1])


@unittest.skipUnless(engine.available(), "lupa isn't installed")
class CitrusBotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_saved_values_are_forgotten_with_the_member_or_server(self):
        from database.storage import _connection
        from utilities import citrus_scripts as citrus

        self.assertEqual(citrus.load_stores(self.root, 1, "tally", 7), ({}, {}))
        citrus.save_stores(self.root, 1, "tally", 7, {"total": 3}, {"streak": 2})
        citrus.save_stores(self.root, 2, "tally", 8, {"total": 9}, {})
        self.assertEqual(citrus.load_stores(self.root, 1, "tally", 7), ({"total": 3}, {"streak": 2}))
        with _connection(self.root) as db:
            citrus.forget_member(db, 7)
        self.assertEqual(citrus.load_stores(self.root, 1, "tally", 7), ({"total": 3}, {}))
        citrus.forget_guild(self.root, 1)
        self.assertEqual(citrus.load_stores(self.root, 1, "tally", 7), ({}, {}))
        self.assertEqual(citrus.load_stores(self.root, 2, "tally", 8)[0], {"total": 9})

    def test_forgetting_never_creates_the_table_when_citrus_is_unused(self):
        from database.storage import _connection
        from utilities import citrus_scripts as citrus

        citrus.forget_guild(self.root, 1)
        with _connection(self.root) as db:
            citrus.forget_member(db, 7)
        with closing(sqlite3.connect(self.root / "actualic.sqlite3")) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='citrus_store'").fetchone())

    async def test_scripts_become_commands_and_clashes_are_skipped(self):
        from discord.ext import commands

        from utilities.citrus_scripts import Citrus

        folder = self.root / "scripts"
        folder.mkdir()
        (folder / "a.lua").write_text(script('ctx:reply("hi " .. ctx.author.display_name)', "hello") + "\n"
                                      + script("", "taken") + "\n" + script("", "reload"), encoding="utf-8")
        (folder / "b.lua").write_text(script("", "hello"), encoding="utf-8")
        (folder / "broken.lua").write_text("nope(", encoding="utf-8")
        bot = commands.Bot(command_prefix=".", intents=__import__("discord").Intents.none())
        async def taken(ctx):
            pass
        bot.add_command(commands.Command(taken, name="taken"))
        cog = Citrus(bot, self.root)
        with mock.patch.dict("os.environ", {"ACTUALIC_CITRUS_SCRIPTS": str(folder)}):
            await cog.reload()
        self.assertEqual(sorted(cog.scripts), ["hello", "taken"])
        self.assertEqual(cog.citrus.get_command("hello").qualified_name, "citrus hello")
        self.assertIsNone(bot.get_command("hello"), "script commands only work after .citrus")
        self.assertIs(bot.get_command("taken").callback, taken, "Actualic's own command is untouched")
        self.assertEqual(cog.citrus.get_command("reload").callback.__name__, "citrus_reload")
        problems = dict(cog.problems)
        self.assertIn("already a Citrus command", problems["a.lua"])
        self.assertIn("already a Citrus command", problems["b.lua"])
        self.assertIn("broken.lua", problems)
        cog.unregister()
        self.assertIsNone(cog.citrus.get_command("hello"))
        self.assertIsNotNone(cog.citrus.get_command("reload"))

    async def test_a_typed_message_reaches_the_script_or_the_list(self):
        import discord
        from discord.ext import commands

        from utilities.citrus_scripts import Citrus

        folder = self.root / "scripts"
        folder.mkdir()
        (folder / "a.lua").write_text(script('ctx:reply(ctx.prefix .. "hello|" .. ctx.text)', "hello"), encoding="utf-8")
        bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        bot._connection.user = SimpleNamespace(id=9, mention="<@9>")
        sent = []

        async def send(ctx, content=None, **kwargs):
            sent.append(content or kwargs["embed"].description)

        author = SimpleNamespace(id=7, name="a", display_name="Ann", mention="@Ann", bot=False,
                                 guild_permissions=SimpleNamespace())
        guild = SimpleNamespace(id=1, name="S", member_count=2, me=SimpleNamespace(id=9, display_name="Actualic"))
        with (mock.patch.dict("os.environ", {"ACTUALIC_CITRUS_SCRIPTS": str(folder)}),
              mock.patch.object(commands.Context, "send", send),
              mock.patch.object(bot, "dispatch"), mock.patch.object(bot, "is_owner", mock.AsyncMock(return_value=False))):
            await bot.add_cog(Citrus(bot, self.root))
            for words in (".citrus hello big world", ".citrus HELLO", ".hello", ".citrus nope"):
                message = mock.Mock(content=words, author=author, guild=guild, _state=bot._connection,
                                    channel=SimpleNamespace(id=2, name="general"), attachments=[], edited_at=None,
                                    created_at=discord.utils.utcnow())
                await bot.invoke(await bot.get_context(message))
        self.assertEqual(sent[:2], [".citrus hello|big world", ".citrus hello|"])
        self.assertEqual(len(sent), 3, "without citrus in front, nothing answers")
        self.assertIn("no Citrus command called nope", sent[2])
        self.assertIn("`.citrus hello`", sent[2])

    async def test_script_replies_keep_the_look_the_script_gave_them(self):
        import discord
        from discord.ext import commands

        from core import application_emojis as icons
        from core.command_ui import ActualicContext
        from utilities.citrus_scripts import Citrus

        folder = self.root / "scripts"
        folder.mkdir()
        (folder / "owner.lua").write_bytes((EXAMPLES / "owner.lua").read_bytes())
        (folder / "a.lua").write_text(script('ctx:reply_embed { description = "plain" }', "plain")
                                      + script('ctx:reply_embed { title = "Named", colour = "community" }', "named"), encoding="utf-8")
        bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        bot._connection.user = SimpleNamespace(id=9, mention="<@9>")
        sent = []

        async def send(ctx, content=None, **kwargs):
            sent.append((kwargs["embed"].title, kwargs["embed"].description))

        everything = discord.Permissions.all()
        author = SimpleNamespace(id=7, name="a", display_name="Ann", mention="@Ann", bot=False, guild_permissions=everything)
        guild = SimpleNamespace(id=1, name="S", member_count=2, owner_id=77, owner=None,
                                me=SimpleNamespace(id=9, display_name="Actualic", guild_permissions=everything))
        channel = SimpleNamespace(id=2, name="general", permissions_for=lambda who: everything)
        with (mock.patch.dict("os.environ", {"ACTUALIC_CITRUS_SCRIPTS": str(folder)}),
              mock.patch.object(commands.Context, "send", send), mock.patch.object(bot, "dispatch"),
              mock.patch.object(icons, "icon", lambda name, fallback=None: f"<:{name}:1>")):
            await bot.add_cog(Citrus(bot, self.root))
            for name in ("owner", "plain", "named"):
                message = mock.Mock(content=f".citrus {name}", author=author, guild=guild, _state=bot._connection,
                                    channel=channel, attachments=[], edited_at=None, created_at=discord.utils.utcnow())
                await bot.invoke(await bot.get_context(message, cls=ActualicContext))
        self.assertEqual(sent, [(None, "👑 **S** is owned by <@77>"), (None, "plain"), ("Named", None)])

    async def test_scripts_stay_out_of_help_and_the_command_count(self):
        import discord
        from discord.ext import commands

        from core.help_ui import help_suggestions, in_category, search_commands
        from core.presence import command_count
        from utilities.citrus_scripts import Citrus

        folder = self.root / "scripts"
        folder.mkdir()
        bot = commands.Bot(command_prefix=".", intents=discord.Intents.none(), help_command=None)
        self.addAsyncCleanup(bot.close)
        ctx = SimpleNamespace(author=SimpleNamespace(id=7), clean_prefix=".")
        with mock.patch.dict("os.environ", {"ACTUALIC_CITRUS_SCRIPTS": str(folder)}):
            cog = Citrus(bot, self.root)
            await bot.add_cog(cog)
            before = command_count(bot)
            (folder / "a.lua").write_text(script("", "sparkle"), encoding="utf-8")
            await cog.reload()
            self.assertIsNotNone(bot.get_command("citrus sparkle"), "it still runs")
            self.assertEqual(command_count(bot), before)
            for category in ("Utilities", "All commands"):
                self.assertEqual([c.qualified_name for c in in_category(bot, category)], ["citrus", "citrus reload"])
            self.assertNotIn("citrus sparkle", [c.qualified_name for c in search_commands(ctx, bot, "citrus sparkle")])
            self.assertEqual(help_suggestions(bot, "sparkle"), [])
            sent = []
            listing = SimpleNamespace(author=ctx.author, clean_prefix=".",
                                      send=mock.AsyncMock(side_effect=lambda **kwargs: sent.append(kwargs["embed"])))
            with mock.patch.object(bot, "is_owner", mock.AsyncMock(return_value=False)):
                await cog.citrus.callback(cog, listing)
            self.assertIn(".citrus sparkle", sent[0].description)
            await bot.remove_cog("Citrus")

    def test_only_an_empty_script_embed_gets_a_blank_title(self):
        from utilities.citrus_scripts import build_embed

        self.assertEqual(build_embed({"image": "http://not-secure"}).title, "​")
        self.assertIsNone(build_embed({"footer": "hi"}).title)

    async def test_saved_scripts_load_without_a_reload_and_deleted_ones_go(self):
        import json

        import discord
        from discord.ext import commands

        from utilities import citrus_scripts as citrus

        folder = self.root / "scripts"
        folder.mkdir()
        (folder / "a.lua").write_text(script("", "first"), encoding="utf-8")
        cog = citrus.Citrus(commands.Bot(command_prefix=".", intents=discord.Intents.none()), self.root)

        def told():
            return json.loads((folder / citrus.LOADED).read_text(encoding="utf-8"))["files"]

        async def until(ready):
            for _ in range(200):
                if ready():
                    return True
                await asyncio.sleep(0.02)
            return False

        with (mock.patch.dict("os.environ", {"ACTUALIC_CITRUS_SCRIPTS": str(folder)}),
              mock.patch.object(citrus, "CHECK_EVERY", 0.02)):
            await cog.cog_load()
            kept = cog.citrus.get_command("first")
            self.assertIsNotNone(kept)
            await asyncio.sleep(0.1)
            self.assertIs(cog.citrus.get_command("first"), kept, "nothing changed, so nothing was loaded again")
            (folder / "b.lua").write_text(script("", "second") + script("", "first"), encoding="utf-8")
            self.assertTrue(await until(lambda: "second" in told().get("b.lua", {}).get("commands", [])))
            self.assertIn("already a Citrus command", told()["b.lua"]["problems"][0])
            (folder / "b.lua").unlink()
            self.assertTrue(await until(lambda: cog.citrus.get_command("second") is None))
            self.assertIsNotNone(cog.citrus.get_command("first"))
            await cog.cog_unload()
            await asyncio.sleep(0)
            self.assertTrue(cog.watcher.cancelled())
        self.assertIsNone(cog.citrus.get_command("first"))

    async def test_running_a_script_replies_and_saves_only_on_success(self):
        from utilities import citrus_scripts as citrus

        sent = []

        async def send(content=None, **kwargs):
            sent.append(content or kwargs["embed"].title)

        guild = SimpleNamespace(id=1, name="S", member_count=2)
        author = SimpleNamespace(id=7, name="a", display_name="Ann", mention="@Ann",
                                 guild_permissions=SimpleNamespace(manage_guild=False))
        ctx = SimpleNamespace(guild=guild, channel=SimpleNamespace(id=2, name="general"), author=author,
                              clean_prefix=".", send=send)
        cog = citrus.Citrus(SimpleNamespace(), self.root)
        good = citrus.Script(Path("count.lua"), script('ctx:reply(ctx.store:increment("n"))'),
                             engine.Command("test"))
        bad = citrus.Script(Path("count.lua"), script('ctx.store:set("n", 99) error("boom")'), engine.Command("test"))
        await cog.run(ctx, good, "")
        await cog.run(ctx, bad, "")
        await cog.run(ctx, good, "")
        self.assertEqual(sent[0], "1")
        self.assertEqual(sent[1], "test hit a problem")
        self.assertEqual(sent[2], "2", "the failed run's change wasn't saved")
        locked = citrus.Script(Path("x.lua"), script(""), engine.Command("test", permission="manage_guild"))
        with self.assertRaises(citrus.BriefUsageError):
            await cog.run(ctx, locked, "")

    async def test_overlapping_runs_of_one_script_keep_every_change(self):
        from utilities import citrus_scripts as citrus

        async def send(content=None, **kwargs):
            pass

        guild = SimpleNamespace(id=1, name="S", member_count=2)
        ctxs = [SimpleNamespace(guild=guild, channel=SimpleNamespace(id=2, name="general"), clean_prefix=".", send=send,
                                author=SimpleNamespace(id=7 + n, name="a", display_name="Ann", mention="@Ann",
                                                       guild_permissions=SimpleNamespace()))
                for n in range(2)]
        slow = 'local n = ctx.store:get("n") or 0 local x = 0 for i = 1, 300000 do x = x + i end ctx.store:set("n", n + 1) ctx:reply("ok")'
        cog = citrus.Citrus(SimpleNamespace(), self.root)
        count = citrus.Script(Path("count.lua"), script(slow), engine.Command("test"))
        await asyncio.gather(*(cog.run(ctx, count, "") for ctx in ctxs))
        self.assertEqual(citrus.load_stores(self.root, 1, "count", 7)[0], {"n": 2})
