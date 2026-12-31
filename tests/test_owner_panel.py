from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord

import bot as botmod
from citrus import engine
from tests.fixtures import TempFolderCase, context, menu_text
from utilities import owner_panel, owner_query
from utilities.utility_features import FeatureState

NOW = datetime.now(timezone.utc)


def server(number, name, members, *, invites=True, vanity=None):
    allowed = NS(view_channel=True, create_instant_invite=invites, administrator=False)
    channel = NS(permissions_for=lambda _: allowed, create_invite=AsyncMock(return_value=NS(url="https://discord.gg/once")))
    return NS(id=number, name=name, member_count=members, members=[NS(bot=False), NS(bot=True)], channels=[channel], roles=[1, 2],
              premium_subscription_count=3, premium_tier=1, created_at=NOW - timedelta(days=400), owner_id=9,
              me=NS(joined_at=NOW - timedelta(days=number), guild_permissions=allowed), voice_client=None, unavailable=False,
              icon=NS(url=f"https://cdn.discordapp.com/icons/{number}/a.png") if number % 2 else None, banner=None,
              description=None, features=["COMMUNITY"], vanity_url_code=vanity, rules_channel=None, system_channel=None,
              text_channels=[channel])


def press(user):
    return NS(user=user, response=NS(defer=AsyncMock(), is_done=lambda: True, send_message=AsyncMock(), send_modal=AsyncMock()),
              followup=NS(send=AsyncMock()), edit_original_response=AsyncMock())


class PanelCase(TempFolderCase):
    def setUp(self):
        super().setUp()
        self.owner = context().author
        self.guilds = [server(number, f"Server {number}", number * 10) for number in range(1, 8)]
        user = NS(display_avatar=NS(url="https://cdn.discordapp.com/embed/avatars/1.png"))
        self.bot = NS(guilds=self.guilds, feature_state=FeatureState(self.root), user=user, latency=0.05, is_ready=lambda: True,
                      is_owner=AsyncMock(return_value=True), tree=botmod.bot.tree, walk_commands=botmod.bot.walk_commands,
                      get_cog=lambda _: None, cogs={}, owner_id=1, owner_ids=set(),
                      get_guild=lambda number: next((guild for guild in self.guilds if guild.id == number), None))
        self.owner.name, self.owner.display_name, self.owner.send = "owner", "Owner", AsyncMock()
        self.bot.get_user = lambda _: self.owner

    def panel(self, page="overview"):
        panel = owner_panel.OwnerPanel(self.bot, self.owner)
        self.addCleanup(panel.stop)
        panel.page = page
        return panel


class PageTests(PanelCase):
    async def test_every_page_fits_discords_limits(self):
        notes = {"title": "T" * 300, "version": "1", "description": "d" * 3000,
                 "sections": [{"name": "n", "value": "v" * 1024}] * 25}
        for guild in self.guilds:
            guild.name = "*" * 100
        with patch.object(owner_panel, "release_notes", return_value=notes), \
                patch.object(owner_panel, "releases", AsyncMock(return_value=[(NOW.isoformat(), "1.2", "x" * 900)] * 5)):
            for page in (*owner_panel.PAGES, "server"):
                panel = self.panel(page)
                panel.server, panel.draft, panel.said = 1, "a" * 4000, "b" * 4000 if page in ("query", "citrus") else ""
                await panel.prepare()
                with self.subTest(page):
                    self.assertLessEqual(panel.total_children_count, 40)
                    self.assertLessEqual(len(menu_text(panel).replace("\n", "")), 4000)

    async def test_servers_are_listed_with_icons_and_open_their_own_page(self):
        panel = self.panel("servers")
        await panel.prepare()
        pictures = [item.media.url for item in panel.walk_children() if isinstance(item, discord.ui.Thumbnail)]
        self.assertEqual(pictures[0], "https://cdn.discordapp.com/icons/7/a.png")
        self.assertEqual(pictures[1], owner_panel.NO_ICON)
        self.assertEqual(len(pictures), 5)
        panel.page, panel.server = "server", 7
        self.assertEqual((await panel.prepare()).filename, "eye-welcome.gif")
        self.assertIn("**70** members", menu_text(panel))

    async def test_the_eye_shows_how_the_bot_is_doing(self):
        quiet = NS(cpu=1, memory=1, started=0, whole=10, errors=[])
        with patch.object(owner_panel, "readings", return_value=quiet), \
                patch.object(owner_panel.metrics, "snapshot", return_value={"memory": {}}):
            panel = self.panel()
            self.assertEqual((await panel.prepare()).filename, "eye-calm.gif")
            quiet.errors = [(NOW, "Command failed")]
            self.assertEqual((await panel.prepare()).filename, "eye-alert.gif")
            self.assertIn("1 error in the last hour", menu_text(panel))
            await self.bot.feature_state.set_maintenance(True)
            self.assertEqual((await panel.prepare()).filename, "eye-maintenance.gif")

    def test_every_eye_is_a_moving_picture(self):
        self.assertEqual(set(owner_panel.eyes()), set(owner_panel.COLOURS))
        self.assertTrue(all(data.startswith(b"GIF89a") and len(data) < 500_000 for data in owner_panel.eyes().values()))

    async def test_an_announcement_is_shown_first_and_sent_once(self):
        panel, sent = self.panel("announce"), AsyncMock(return_value=7)
        with patch.object(owner_panel, "announce", sent):
            await panel.keep_draft(press(self.owner), "Hello")
            sent.assert_not_awaited()
            self.assertIn("Hello", menu_text(panel))
            await panel.send_announcement(press(self.owner))
            await panel.send_announcement(press(self.owner))
        sent.assert_awaited_once_with(self.bot, "Hello")
        self.assertIn("Delivered to 7 of 7 servers.", menu_text(panel))

    async def test_a_typed_box_checks_the_owner_again(self):
        panel, then = self.panel("citrus"), AsyncMock()
        box = owner_panel.Box(panel, "Citrus script", "Lua", then)
        self.bot.is_owner.return_value = False
        await box.on_submit(press(self.owner))
        then.assert_not_awaited()


class InviteAndNoteTests(PanelCase):
    async def test_an_invite_is_made_once_for_one_person(self):
        link, _ = await owner_panel.invite_link(self.guilds[0])
        self.assertEqual(link, "https://discord.gg/once")
        made = self.guilds[0].text_channels[0].create_invite.await_args.kwargs
        self.assertEqual((made["max_age"], made["max_uses"], made["unique"]), (3600, 1, True))

    async def test_a_vanity_link_is_used_and_missing_permission_is_said(self):
        own, closed = server(20, "Own", 1, vanity="own"), server(21, "Closed", 1, invites=False)
        self.assertEqual((await owner_panel.invite_link(own))[0], "https://discord.gg/own")
        link, words = await owner_panel.invite_link(closed)
        self.assertIsNone(link)
        self.assertIn("isn't allowed", words)
        closed.text_channels[0].create_invite.assert_not_awaited()

    async def test_the_owner_hears_about_new_and_lost_servers(self):
        notes = owner_panel.ServerNotes(self.bot)
        await notes.on_guild_join(self.guilds[0])
        await notes.on_guild_remove(self.guilds[1])
        first, second = (call.kwargs for call in self.owner.send.await_args_list)
        for note in (first, second):
            self.addCleanup(note["view"].stop)
        self.assertIn("## New server\n**Server 1**", menu_text(first["view"]))
        self.assertEqual((first["file"].filename, second["file"].filename), ("eye-welcome.gif", "eye-sad.gif"))
        self.assertIn("Actualic was removed", menu_text(second["view"]))

    async def test_notes_can_be_turned_off_and_are_limited(self):
        notes = owner_panel.ServerNotes(self.bot)
        self.assertFalse(await self.bot.feature_state.set_server_notes())
        await notes.on_guild_join(self.guilds[0])
        self.owner.send.assert_not_awaited()
        self.assertFalse(FeatureState(self.root).data["server_notes"])
        self.assertTrue(await self.bot.feature_state.set_server_notes())
        self.assertEqual([notes.allowed() for _ in range(owner_panel.NOTES_AN_HOUR + 1)].count(True), owner_panel.NOTES_AN_HOUR)


class QueryTests(PanelCase):
    def ask(self, text):
        return owner_query.ask(text, owner_query.snapshot(self.bot))

    async def test_questions_filter_sort_and_count_servers(self):
        total, table = self.ask("servers where members > 30 and boosts = 3 sort members limit 2 show name, members")
        self.assertEqual(total, 4)
        self.assertEqual([line.split() for line in table.splitlines()],
                         [["name", "members"], ["Server", "7", "70"], ["Server", "6", "60"]])
        self.assertEqual(self.ask("count servers where name = \"server 1\" or id = 2"), (2, ""))
        self.assertEqual(self.ask("count servers where admin = yes")[0], 0)

    async def test_every_example_can_be_answered(self):
        for example in owner_query.EXAMPLES:
            with self.subTest(example):
                self.ask(example)

    async def test_unreadable_questions_say_what_to_change(self):
        for text, said in (("", "Ask about"), ("server", "Did you mean `servers`"), ("servers where token = 1", "no column"),
                           ("servers where members = big", "is a number"), ("servers where name > 3", "is words"),
                           ("servers drop", "didn't expect"), ("servers limit 500", "from 1 to 25"),
                           ("servers where", "no column"),
                           ("servers where admin = 1", "yes or no"), ("servers; x", "can't read"),
                           ("servers " + "x" * 400, "under 300")):
            with self.subTest(text), self.assertRaisesRegex(owner_query.QueryError, said):
                self.ask(text)

    async def test_rows_hold_only_plain_values(self):
        for name, rows in owner_query.snapshot(self.bot).items():
            for row in rows:
                self.assertEqual(set(row), set(owner_query.TABLES[name]))
                self.assertTrue(all(value is None or type(value) in (str, int, float, bool) for value in row.values()), row)


@unittest.skipUnless(engine.available(), "Lua isn't installed")
class ScriptTests(PanelCase):
    async def run_typed(self, source):
        panel = self.panel("citrus")
        await panel.run_typed(press(self.owner), source)
        return panel, menu_text(panel)

    async def test_loose_lines_and_whole_scripts_both_answer(self):
        self.assertIn("\n7", (await self.run_typed("return #data.servers"))[1])
        whole = 'command { name = "hi", run = function(ctx) ctx:reply("hello " .. ctx.author.name) end }'
        self.assertIn("hello owner", (await self.run_typed(whole))[1])
        self.assertIn("**Printed**", (await self.run_typed('print("one")'))[1])

    async def test_a_broken_script_gives_its_own_line_and_a_red_eye(self):
        panel, said = await self.run_typed("local a = 1\nerror('no')")
        self.assertIn("panel.lua:2", said)
        self.assertEqual(panel.shown, "alert")

    async def test_scripts_cannot_reach_files_python_or_run_for_ever(self):
        for source in ("return io.open('config/.env')", "return os.getenv('DISCORD_TOKEN')", "return require('os')",
                       "return python.eval('1')", "return ctx.data.__class__.x", "while true do end"):
            with self.subTest(source):
                self.assertIn("It hit a problem", (await self.run_typed(source))[1])

    async def test_changing_the_data_changes_nothing_real(self):
        await self.run_typed("data.servers[1].name = 'x'; ctx.store:set('a', 1)")
        self.assertEqual(self.guilds[0].name, "Server 1")


class ReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_recent_updates_are_newest_first_and_kept_for_a_while(self):
        item = {"body": "First line\n\nMore", "draft": False}
        found = [dict(item, tag_name="v1.1", published_at="2026-01-01T00:00:00Z"),
                 dict(item, tag_name="v1.2", published_at="2026-02-01T00:00:00Z")]
        answer = NS(raise_for_status=Mock(), json=AsyncMock(return_value=found))
        opened = Mock(__aenter__=AsyncMock(return_value=answer), __aexit__=AsyncMock(return_value=False))
        session = NS(get=Mock(return_value=opened))
        opened_session = Mock(__aenter__=AsyncMock(return_value=session), __aexit__=AsyncMock(return_value=False))
        with patch.dict(owner_panel._releases, {"at": -1e9, "found": []}), \
                patch.object(owner_panel.aiohttp, "ClientSession", return_value=opened_session):
            rows = await owner_panel.releases()
            await owner_panel.releases()
        self.assertEqual([(version, about) for _, version, about in rows], [("1.2", "First line"), ("1.1", "First line")])
        session.get.assert_called_once()
