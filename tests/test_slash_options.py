"""What slash commands offer while someone is choosing their options."""
import json
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord
from discord import app_commands
from discord.ext import commands

import bot as app
from core.command_input import (
    CategoryReference,
    MemberReference,
    TextChannelReference,
    list_suggestions,
    matching_choices,
    send_command_error,
)
from core.command_ui import ActualicContext
from core.help_ui import help_suggestions
from database.storage import _connection
from lastfm.listening import ListeningIndex, prepare
from tests.fixtures import TempFolderCase


def sent(choices):
    return [choice.value for choice in choices]


class SuggestionTests(unittest.TestCase):
    def test_names_starting_with_the_typed_text_come_first(self):
        self.assertEqual(sent(matching_choices(["The Cure", "Curve", "Blur"], "cu")), ["Curve", "The Cure"])

    def test_suggestions_never_exceed_what_discord_accepts(self):
        found = matching_choices(["x" * 101, *(f"x{n}" for n in range(60)), ("y" * 300 + "x", "long")], "x")
        self.assertEqual(len(found), 25)
        self.assertTrue(all(len(choice.name) <= 100 and len(choice.value) <= 100 for choice in found))

    def test_a_list_option_completes_only_the_last_name(self):
        names = ["Staff", "Night Crew", "Nurse"]
        self.assertEqual(sent(list_suggestions(names, "Staff n")), ['Staff "Night Crew"', "Staff Nurse"])
        self.assertEqual(sent(list_suggestions(names, '"Night Crew" ')), ['"Night Crew" Staff', '"Night Crew" Nurse'])
        self.assertEqual(sent(list_suggestions(names, 'Staff "night c')), ['Staff "Night Crew"'])

    def test_a_role_called_mods_is_quoted_so_it_stays_a_role(self):
        self.assertEqual(sent(list_suggestions(["mods"], "mo", words=("everyone", "mods"))), ["mods", '"mods"'])

    def test_help_finds_commands_by_name_and_by_purpose(self):
        self.assertEqual(sent(help_suggestions(app.bot, "/mute"))[0], "mute")
        self.assertIn("mute", sent(help_suggestions(app.bot, "timeout")))
        self.assertIn("join", sent(help_suggestions(app.bot, "connect")))  # Only in its original wording.
        self.assertNotIn("eval", sent(help_suggestions(app.bot, "eval")))

    def test_help_suggestions_show_the_servers_own_prefix(self):
        shown = help_suggestions(app.bot, "!poll", "!")[0].name
        self.assertIn("!poll", shown)
        self.assertNotIn("/poll", shown)

    def test_help_offers_good_starting_points_before_typing(self):
        found = sent(help_suggestions(app.bot, ""))
        self.assertIn("play", found)
        self.assertTrue(all(app.bot.get_command(name) for name in found))


class PickerTests(unittest.IsolatedAsyncioTestCase):
    async def test_slash_options_use_discords_own_pickers(self):
        for picker, kind in ((MemberReference, "user"), (TextChannelReference, "channel"), (CategoryReference, "channel")):
            self.assertIs(picker().type, getattr(discord.AppCommandOptionType, kind))
        self.assertEqual(CategoryReference().channel_types, [discord.ChannelType.category])

    async def test_someone_outside_the_server_gets_a_clear_answer(self):
        member = Mock(spec=discord.Member)
        self.assertIs(await MemberReference().transform(None, member), member)
        with self.assertRaises(commands.MemberNotFound):
            await MemberReference().transform(None, Mock(spec=discord.User))

    async def test_picked_channel_becomes_the_servers_real_channel(self):
        channel = object()
        self.assertIs(await TextChannelReference().transform(None, NS(resolve=lambda: channel)), channel)
        uncached = NS(resolve=lambda: None, fetch=AsyncMock(return_value=channel))
        self.assertIs(await TextChannelReference().transform(None, uncached), channel)

    async def test_number_out_of_range_names_the_limits(self):
        ctx = NS(send=AsyncMock(), command=None, clean_prefix="?")
        await send_command_error(ctx, commands.RangeError(5, minimum=60, maximum=3600))
        self.assertIn("from 60 to 3600", ctx.send.await_args.kwargs["embed"].description)


class PrefixTests(unittest.TestCase):
    def prefix(self, *, joined=True, dm=False):
        ctx = object.__new__(ActualicContext)
        ctx.interaction, ctx.prefix = NS(context=NS(dm_channel=dm)), "/"
        guild = None if dm else NS(id=1, me=NS(id=2, display_name="Actualic"))
        ctx.bot = NS(get_guild=lambda _: guild if joined else None, user=NS(id=2, display_name="Actualic"),
                     community=NS(guild_prefix=lambda number: "!" if number else "?"))
        ctx.message = NS(guild=guild)
        ctx.guild = guild
        return ctx.clean_prefix

    def test_slash_replies_name_the_servers_own_prefix(self):
        self.assertEqual(self.prefix(), "!")
        self.assertEqual(self.prefix(dm=True), "?")

    def test_slash_replies_keep_the_slash_where_prefixes_cannot_work(self):
        self.assertEqual(self.prefix(joined=False), "/")


class OwnListeningTests(TempFolderCase):
    async def test_suggested_music_is_only_the_persons_own(self):
        with _connection(self.root) as db:
            prepare(db)
            now = int(time.time())
            db.executemany("INSERT INTO fm_listens VALUES(?,?,?,?,?,1)", [
                ("1", now - 9, "older", "t", "first"), ("1", now, "newer", "t", "second"),
                ("1", now - 1, "newer", "t", ""), ("2", now, "private", "t", "secret"),
            ])
        artists, albums = ListeningIndex.recent_names(NS(service=NS(root=self.root)), 1)
        self.assertEqual(artists, ["newer", "older"])
        self.assertEqual(albums, [("newer", "second"), ("older", "first")])


class ApplicationSuggestionTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_administrators_are_shown_applicants(self):
        from security.applications import Applications

        rows = [{"id": 12, "subject": 5, "details": {"decision": "accepted"}}, {"id": 9, "subject": 6, "details": {}}]
        cog = NS(service=lambda: NS(store=NS(records=AsyncMock(return_value=rows))))
        guild = NS(id=1, get_member=lambda number: NS(display_name="Robin") if number == 5 else None)
        for admin, expected in ((True, [12, 9]), (False, [])):
            user = NS(id=3, guild_permissions=discord.Permissions(administrator=admin), guild=guild)
            found = await Applications.suggest_applications(cog, NS(guild=guild, user=user), "")
            self.assertEqual(sent(found), expected)


class DescriptionTests(unittest.TestCase):
    def test_every_website_listed_slash_option_is_explained(self):
        missing = []
        for command in app.bot.tree.walk_commands():
            if isinstance(command, app_commands.Command):
                missing += [f"{command.qualified_name} {option.name}" for option in command.parameters
                            if len(str(option.description)) < 5]
        self.assertEqual(missing, [])
        self.assertTrue(json.dumps(app.bot.tree.get_command("help").to_dict(app.bot.tree)))
