"""Help that people get when they use a command wrongly."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import discord
from discord.ext import commands
import bot as app
from core.command_ui import UsageError
from security.protection_commands import install_protection
from tests.fixtures import shown
from tests.support import Guild


class GuidanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.bot = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        self.service = install_protection(self.bot, Path(self.temp.name), lambda: {})
        self.guild = Guild()
        self.channel = self.guild.channel()
        self.ctx = NS(
            guild=self.guild,
            author=self.guild.members[self.guild.owner_id],
            channel=self.channel,
            bot=self.bot,
            command=self.bot.get_command("antinuke"),
            send=AsyncMock(),
        )

    async def asyncTearDown(self):
        await self.bot.close()
        self.temp.cleanup()

    async def report(self, name, *args):
        self.ctx.command = self.bot.get_command(name)
        with self.assertRaises(UsageError) as raised:
            await self.ctx.command.callback(self.ctx, *args)
        await app.on_command_error(self.ctx, raised.exception)
        return shown(self.ctx.send)

    async def test_missing_alert_channel_explains_exact_setup_and_does_not_enable(self):
        message = await self.report("antinuke", "quarantine")
        self.assertIn("?protection alerts #mod-alerts", message)
        self.assertIn("retry", message)
        self.assertIn("?antinuke quarantine", message)
        self.assertEqual(self.service.config(self.guild.id)["antinuke"], "off")

    async def test_setup_then_quarantine_shows_confirmation_without_enabling(self):
        await self.bot.get_command("protection alerts").callback(self.ctx, self.channel)
        await self.bot.get_command("antinuke").callback(self.ctx, "quarantine")
        view = self.ctx.send.call_args.kwargs["view"]
        self.assertIn("quarantine", self.ctx.send.call_args.kwargs["embed"].title)
        self.assertEqual(self.service.config(self.guild.id)["antinuke"], "off")
        view.stop()

    async def test_selected_alert_channel_names_only_missing_permission(self):
        self.channel.permissions_for = lambda member: discord.Permissions(
            view_channel=True, send_messages=True
        )
        message = await self.report("protection alerts", self.channel)
        self.assertIn("Embed Links", message)
        self.assertIn(str(self.channel.id), message)
        self.assertNotIn("I need View Channel", message)
        self.assertIsNone(self.service.config(self.guild.id)["alert_channel"])

    async def test_configured_alert_channel_permission_guidance(self):
        self.service.update(self.guild.id, alert_channel=self.channel.id)
        self.channel.permissions_for = lambda member: discord.Permissions(
            view_channel=True, send_messages=True
        )
        message = await self.report("automod", "delete")
        self.assertIn("Embed Links", message)
        self.assertIn("private alert channel", message)
        self.assertEqual(self.service.config(self.guild.id)["automod"], "off")

    async def test_invalid_mode_has_examples(self):
        message = await self.report("antinuke", "nonsense")
        self.assertIn("Use off, alerts or quarantine.", message)
        self.assertIn("?antinuke quarantine", message)

    async def test_missing_argument_identifies_channel(self):
        self.ctx.command = self.bot.get_command("protection alerts")
        error = commands.MissingRequiredArgument(
            self.ctx.command.clean_params["channel"]
        )
        await app.on_command_error(self.ctx, error)
        message = shown(self.ctx.send)
        self.assertIn("**channel**", message)
        self.assertIn("?protection alerts #mod-alerts", message)

    async def test_converter_error_does_not_echo_raw_exception(self):
        await app.on_command_error(
            self.ctx, commands.BadArgument("PRIVATE_VALUE_DO_NOT_ECHO")
        )
        message = shown(self.ctx.send)
        self.assertNotIn("PRIVATE_VALUE", message)
        self.assertIn("For example", message)

    async def test_bot_and_requester_permissions_are_distinct(self):
        await app.on_command_error(
            self.ctx, commands.BotMissingPermissions(["view_audit_log"])
        )
        embed = self.ctx.send.call_args.kwargs["embed"]
        self.assertIn("Actualic needs permission", embed.title)
        self.assertIn("**View Audit Log**", embed.description)
        self.assertIsNone(embed.footer.text)
        await app.on_command_error(
            self.ctx, commands.MissingPermissions(["administrator"])
        )
        embed = self.ctx.send.call_args.kwargs["embed"]
        self.assertIn("You need **Administrator**", embed.description)
        self.assertIsNone(embed.footer.text)

    async def test_threshold_error_has_limits_and_example(self):
        message = await self.report("protection threshold", 0, 15)
        self.assertIn("1–10 actions", message)
        self.assertIn("?protection threshold 3 15", message)
        self.assertEqual(self.service.config(self.guild.id)["threshold"], 3)


class FinalUIRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_typo_respects_prefix_and_does_not_invoke(self):
        user = NS(id=9261234)
        ctx = NS(
            command=None,
            invoked_with="baNn",
            clean_prefix=".",
            bot=app.bot,
            message=NS(author=user),
            send=AsyncMock(),
        )
        with unittest.mock.patch.object(
            app.bot, "invoke", new_callable=AsyncMock
        ) as invoke:
            await app.on_command_error(ctx, commands.CommandNotFound())
            await app.on_command_error(ctx, commands.CommandNotFound())
        invoke.assert_not_awaited()
        ctx.send.assert_awaited_once()
        self.assertIn("`.ban`", shown(ctx.send))
        self.assertIs(app.bot.get_command("MUTE"), app.mute)

    async def test_matching_names_require_explicit_selection_without_action(self):
        from core.command_input import (
            AmbiguousTarget,
            MemberReference,
            send_command_error,
        )

        one = NS(name="Same", id=17, display_name="Same", global_name=None)
        two = NS(name="Other", id=18, display_name="same", global_name=None)
        ctx = NS(
            author=NS(id=5),
            guild=NS(chunked=True, members=[one, two]),
            command=app.kick,
            send=AsyncMock(),
        )
        with self.assertRaises(AmbiguousTarget) as caught:
            await MemberReference().convert(ctx, "SAME")
        await send_command_error(ctx, caught.exception)
        view = ctx.send.await_args.kwargs["view"]
        select = view.children[0]
        self.assertEqual({option.value for option in select.options}, {"17", "18"})
        response = NS(send_message=AsyncMock())
        stranger = NS(user=NS(id=6), response=response)
        self.assertFalse(await view.interaction_check(stranger))
        select._values = ["18"]
        await select.callback(NS(response=response))
        self.assertIn("No action was taken", response.send_message.await_args.args[0])
        view.stop()

    async def test_v2_help_navigation_renders_and_checks_owner(self):
        from core.help_ui import HelpLayout, search_help_pages

        ctx = NS(clean_prefix=".", author=NS(id=7))
        view = HelpLayout(ctx, app.bot)
        self.assertTrue(view.has_components_v2())
        self.assertIn(".help mute", repr(view.to_components()))
        response = NS(edit_message=AsyncMock(), send_message=AsyncMock())
        self.assertFalse(
            await view.interaction_check(NS(user=NS(id=8), response=response))
        )
        select = next(
            item for item in view.walk_children() if isinstance(item, discord.ui.Select)
        )
        select._values = ["All commands"]
        await select.callback(NS(response=response))
        response.edit_message.assert_awaited_once_with(view=view)
        self.assertIn("Page 1/", repr(view.to_components()))
        self.assertGreater(len(search_help_pages(ctx, app.bot, "server")), 1)
        view.stop()


    async def test_no_help_page_can_ping_anyone(self):
        """Help uses Discord's text blocks, where a typed @everyone becomes a real mention."""
        from core.help_catalogue import CATEGORIES
        from core.help_ui import HelpLayout

        view = HelpLayout(NS(clean_prefix="?", author=NS(id=7)), app.bot)
        self.addCleanup(view.stop)
        seen = []
        for category in ("Getting started", "All commands", *CATEGORIES):
            view.guide.category = category
            for page in range(max(1, (len(view.guide.commands()) + 4) // 5)):
                view.guide.page = page
                view.rebuild()
                text = repr([item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay)])
                with self.subTest(category=category, page=page + 1):
                    self.assertNotRegex(text, r"@(everyone|here)|<@[!&]?\d")
                seen.append(text)
        # The lock command still explains itself; only the mention is defused.
        self.assertIn("everyone talking in a channel", "".join(seen))

    def test_help_accepts_a_slash_command_name_with_a_custom_prefix(self):
        from core.help_ui import search_help_pages

        ctx = NS(clean_prefix="!")
        pages = search_help_pages(ctx, app.bot, " /fm ")
        self.assertEqual([page.title for page in pages], ["!fm"])

    def test_natural_duration_and_validation(self):
        from core.command_input import duration_seconds

        self.assertEqual(duration_seconds("1 Hour 30 MINUTES", maximum=86400), 5400)
        self.assertIsNone(duration_seconds("1 min nonsense", maximum=86400))
        self.assertIsNone(duration_seconds("29 days", maximum=28 * 86400))



class PermissionErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_permission_errors_use_compact_embed_and_application_emoji(self):
        from unittest.mock import patch

        from core.command_input import send_command_error
        from core.theme import ERROR

        for kind, expected in ((commands.MissingPermissions, "Permission needed"),
                                     (commands.BotMissingPermissions, "Actualic needs permission")):
            ctx = NS(send=AsyncMock())
            with patch("core.application_emojis.icon", return_value="<:reply_error:123>") as icon:
                await send_command_error(ctx, kind(["moderate_members"]))
            icon.assert_called_once_with("reply_error")
            embed = ctx.send.await_args.kwargs["embed"]
            self.assertEqual(embed.title, f"<:reply_error:123> {expected}")
            self.assertIn("**Moderate Members**", embed.description)
            self.assertEqual(embed.colour.value, ERROR)
            self.assertIsNone(embed.timestamp)
            self.assertIsNone(embed.footer.text)
