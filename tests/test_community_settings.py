from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

from community import responses
from community.settings import Community, ModuleView, PrefixForm, PrefixView, install, render, require_module_access, validate
from core.command_input import OwnerSettingsRequired, suggestions
from core.command_ui import ActualicContext, UsageError
from tests.fixtures import CommunityCase, TempFolderCase
from tests.support import Guild


class CommunitySettingsTests(CommunityCase):
    def test_settings_restart_and_guild_isolation(self):
        self.svc.change(100, prefix="!", modules={"welcome": True})
        other = Community(self.root)
        bot = NS(user=NS(id=55))
        msg = lambda id: NS(guild=NS(id=id))
        self.assertEqual(other.prefixes(bot, msg(100)), ["<@55> ", "<@!55> ", "!"])
        self.assertEqual(other.prefixes(bot, msg(101))[-1], ".")
        self.assertFalse(other.enabled(101, "welcome"))

    def test_the_old_prefix_works_until_a_server_chooses_one(self):
        self.svc.change(100, prefix=".")
        self.svc.change(101, modules={"prefix": True})
        bot = NS(user=NS(id=55), community=self.svc)
        for guild, starts in ((100, ["."]), (101, ["?", "."]), (102, ["?", "."]), (None, ["?", "."])):
            with self.subTest(guild=guild):
                message = NS(guild=guild and NS(id=guild))
                self.assertEqual(self.svc.prefixes(bot, message)[2:], starts)
        for typed, shown in (("?", "."), (".", "."), ("!", "!")):
            ctx = ActualicContext(message=NS(guild=NS(id=102), _state=None, attachments=[]), bot=bot, view=None, prefix=typed)
            with self.subTest(typed=typed), patch.object(ActualicContext, "guild", NS(id=102, me=NS(id=55, mention="<@55>", display_name="Actualic"))):
                self.assertEqual(ctx.clean_prefix, shown)

    def test_ordinary_messages_that_start_with_dots_get_no_suggestions(self):
        for word in ("..", "...", ".", "", "5", "50", ".then"):
            with self.subTest(word=word):
                self.assertFalse(suggestions(NS(commands=[]), word))

    def test_template_substitution_is_literal(self):
        member = NS(display_name="{level}", guild=NS(name="Here", member_count=12))
        self.assertEqual(
            render(validate("{user} in {server}"), member), "{level} in Here"
        )
        with self.assertRaises(UsageError):
            validate("{user.__class__}")

    async def test_greeting_delivery_uses_local_channel_and_module_flag(self):
        channel = Mock(spec=discord.TextChannel)
        channel.send = AsyncMock()
        self.guild.get_channel = lambda cid: channel if cid == 123 else None
        self.guild.member_count = 3
        member = NS(guild=self.guild, display_name="Visitor", id=7, mention="<@7>")
        self.svc.change(
            self.guild.id, welcome=dict(channel=123, style="embed", text="Hello {user}")
        )
        await self.svc.greeting(member, "welcome")
        channel.send.assert_not_awaited()
        self.svc.change(self.guild.id, modules={"welcome": True})
        await self.svc.greeting(member, "welcome")
        self.assertEqual(
            channel.send.await_args.kwargs["embed"].description, "Hello <@7>"
        )

    async def test_welcomes_mention_only_the_new_member_and_goodbyes_use_the_name(self):
        channel = Mock(spec=discord.TextChannel)
        channel.send = AsyncMock()
        self.guild.get_channel = lambda _: channel
        self.guild.member_count = 3
        member = NS(guild=self.guild, display_name="Visitor", id=7, mention="<@7>")
        saved = dict(channel=123, style="text", text="{user} @everyone")
        self.svc.change(self.guild.id, welcome=saved, goodbye=saved, modules={"welcome": True, "goodbye": True})
        await self.svc.greeting(member, "welcome")
        sent = channel.send.await_args.kwargs
        self.assertEqual(sent["content"], "<@7> @everyone")
        self.assertEqual(sent["allowed_mentions"].to_dict(), {"parse": [], "users": [7]})
        await self.svc.greeting(member, "goodbye")
        sent = channel.send.await_args.kwargs
        self.assertEqual(sent["content"], "Visitor @everyone")
        self.assertEqual(sent["allowed_mentions"].to_dict(), {"parse": []})


    async def test_reply_and_greeting_settings_ignore_capital_letters(self):
        ctx = NS(guild=self.guild, send=AsyncMock(), clean_prefix=".")
        install(self.bot, self.root)
        responses.install(self.bot, self.root)
        channel = self.guild.channel()
        await self.bot.get_command("greeting").callback(ctx, "Welcome", channel, "Text", message="Hello {user}")
        await self.bot.get_command("response").callback(ctx, "BAN", "Title", value="Gone")
        saved = Community(self.root).config(self.guild.id)
        self.assertEqual((saved["welcome"]["style"], saved["responses"]["ban"]["title"]), ("text", "Gone"))

    async def test_reply_reaction_has_to_be_one_emoji(self):
        ctx = NS(guild=self.guild, send=AsyncMock())
        install(self.bot, self.root)
        responses.install(self.bot, self.root)
        response = self.bot.get_command("response").callback
        with self.assertRaisesRegex(UsageError, "one emoji"):
            await response(ctx, "ban", "reaction", value="thumbs up")
        await response(ctx, "ban", "reaction", value=" 👍 ")
        self.assertEqual(Community(self.root).config(self.guild.id)["responses"]["ban"]["reaction"], "👍")



class SettingsWriterTests(TempFolderCase):
    def test_two_writers_do_not_overwrite_each_others_settings(self):
        first, second = Community(self.root), Community(self.root)
        first.change(100, prefix=".")
        second.change(101, prefix="!")
        second.set_module(100, "music", True)
        first.set_module(100, "tickets", True)
        reloaded = Community(self.root)
        self.assertEqual(
            reloaded.config(100),
            {"prefix": ".", "modules": {"music": True, "tickets": True}},
        )
        self.assertEqual(reloaded.config(101), {"prefix": "!"})
        first.state.remove(101)
        self.assertEqual(Community(self.root).config(100), reloaded.config(100))

    async def test_module_controls_recheck_owner_and_scope(self):
        guild = Guild()
        user = guild.members[guild.owner_id]
        ctx = NS(author=user, guild=guild, clean_prefix=".")
        view = ModuleView(ctx, Community(self.root))
        self.addCleanup(view.stop)
        interaction = NS(
            guild=guild, guild_id=guild.id, user=user, response=AsyncMock(),
            edit_original_response=AsyncMock(),
        )
        self.assertTrue(await view.interaction_check(interaction))
        view.feature = "tickets"
        await view.enable.callback(interaction)
        self.assertIn(
            ".ticketpanel",
            next(
                field.value for field in view.embed().fields if field.name == "Try this"
            ),
        )
        self.assertTrue(view.enable.disabled)
        guild.owner_id += 1
        self.assertFalse(await view.interaction_check(interaction))
        view.feature = "prefix"
        view.embed()
        self.assertTrue(view.enable.disabled)
        self.assertTrue(view.disable.disabled)

    async def test_the_prefix_button_changes_only_that_bot(self):
        guild = Guild()
        user = guild.members[guild.owner_id]
        folders = self.root / "one", self.root / "two"
        for folder in folders:
            folder.mkdir()
        service, other = map(Community, folders)
        view = PrefixView(NS(author=user, guild=guild), service)
        self.addCleanup(view.stop)
        interaction = NS(guild=guild, guild_id=guild.id, user=user, response=AsyncMock())
        await view.change.callback(interaction)
        form = interaction.response.send_modal.await_args.args[0]
        self.assertIsInstance(form, PrefixForm)
        for typed, saved in ((" ! ", "!"), ("a b", "!"), ("<@1>", "!"), ("b.", "b.")):
            form.value._value = typed
            await form.on_submit(interaction)
            self.assertEqual(service.guild_prefix(guild.id), saved)
        self.assertEqual(interaction.response.send_message.await_count, 2)
        self.assertIn("**b.**", interaction.response.edit_message.await_args.kwargs["content"])
        self.assertEqual(other.guild_prefix(guild.id), ".")
        guild.owner_id += 1
        form.value._value = "$"
        await form.on_submit(interaction)
        self.assertEqual(service.guild_prefix(guild.id), "b.")

    async def test_prefix_shows_a_button_and_still_takes_one_typed(self):
        guild = Guild()
        install(bot := commands.Bot(".", intents=discord.Intents.none()), self.root)
        bot._connection.user = NS(id=55)
        ctx = NS(author=guild.members[guild.owner_id], guild=guild, message=NS(guild=guild), send=AsyncMock())
        await bot.get_command("prefix").callback(ctx)
        view = ctx.send.await_args.kwargs["view"]
        self.addCleanup(view.stop)
        self.assertEqual(view.change.label, "Change prefix")
        await bot.get_command("prefix").callback(ctx, "!")
        self.assertEqual(ctx.send.await_args.args, ("✅ The prefix is now **!**",))
        bot.community.set_module(guild.id, "prefix", False)
        await bot.get_command("prefix").callback(ctx)
        self.assertNotIn("view", ctx.send.await_args.kwargs)

    async def test_all_module_changes_require_server_owner(self):
        guild = Guild()
        require_module_access(guild, guild.members[guild.owner_id], "prefix")
        for member in (guild.members[1], guild.members[4]):
            with self.assertRaises(OwnerSettingsRequired):
                require_module_access(guild, member, "logging")
