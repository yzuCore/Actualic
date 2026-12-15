import asyncio
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch
import aiohttp
import discord
from discord.ext import commands
import bot as botmod
from moderation import commands as mod_commands
from core import command_ui as ui, theme
from moderation import moderation_notices as notices
from tests.test_actualic import context


def member():
    return NS(
        id=4,
        top_role=2,
        mention="<@4>",
        send=AsyncMock(return_value=NS(edit=AsyncMock(return_value=object()))),
        timeout=AsyncMock(),
        ban=AsyncMock(),
    )


class ModerationNoticeTests(unittest.IsolatedAsyncioTestCase):
    async def test_closed_dm_does_not_block_kick(self):
        ctx, target = context(), member()
        target.send.side_effect = discord.Forbidden(
            NS(status=403, reason="Forbidden"),
            {"code": 50007, "message": "Cannot send"},
        )
        ctx.guild.kick = AsyncMock()
        target.guild_permissions = NS(administrator=False)
        ctx.guild.fetch_member = AsyncMock(
            side_effect=lambda uid: ctx.author if uid == ctx.author.id else target
        )
        with (
            patch.object(mod_commands, "confirm_intent", return_value=(7, None)),
            patch.object(mod_commands, "prepare_intent", return_value=None),
        ):
            await botmod.kick.callback(ctx, target, reason="Spam")
        ctx.guild.kick.assert_awaited_once_with(target, reason="Spam")
        embed = ctx.send.call_args.kwargs["embed"]
        self.assertEqual(embed.title, "Kicked")
        self.assertIn("Not delivered", embed.fields[-1].value)
        self.assertIn("Spam", str(embed.to_dict()))

    async def test_removal_notice_order_and_outcome(self):
        events = []

        async def send(**kwargs):
            events.append(kwargs["embed"].title)
            return NS(edit=AsyncMock(side_effect=edit))

        async def edit(**kwargs):
            events.append(kwargs["embed"].title)
            return object()

        async def action():
            events.append("API action")

        result = await notices.perform(
            context(), NS(send=send), "Banned", "Spam", action, removal=True
        )
        self.assertEqual(
            events, ["Banned • Requested", "API action", "Banned • Completed"]
        )
        self.assertEqual(result, "Delivered")

    async def test_failed_action_never_confirms_success(self):
        target = member()
        action = AsyncMock(side_effect=RuntimeError("failed"))
        with self.assertRaises(RuntimeError):
            await notices.perform(
                context(), target, "Banned", "Spam", action, removal=True
            )
        embed = target.send.return_value.edit.call_args.kwargs["embed"]
        self.assertIn("Unconfirmed", embed.title)

    async def test_timeout_and_connection_failure_do_not_block_action(self):
        for error in (asyncio.TimeoutError(), aiohttp.ClientConnectionError()):
            target = member()
            target.send.side_effect = error
            action = AsyncMock()
            result = await notices.perform(
                context(), target, "Banned", "Spam", action, removal=True
            )
            action.assert_awaited_once()
            self.assertIn("Not delivered", result)

    async def test_non_removal_failure_does_not_send_dm(self):
        target = member()
        with self.assertRaises(RuntimeError):
            await notices.perform(
                context(),
                target,
                "Timed out",
                "Spam",
                AsyncMock(side_effect=RuntimeError()),
            )
        target.send.assert_not_awaited()

    async def test_failed_final_dm_edit_is_reported(self):
        target = member()
        target.send.return_value.edit.side_effect = OSError()
        status = await notices.perform(
            context(), target, "Kicked", "Spam", AsyncMock(), removal=True
        )
        self.assertIn("final update unavailable", status)

    async def test_blocked_target_receives_no_dm(self):
        for command in (botmod.warn, botmod.kick, botmod.mute, botmod.unmute):
            ctx, target = context(), member()
            target.id = ctx.author.id
            await command.callback(ctx, target)
            target.send.assert_not_awaited()

    async def test_warn_records_then_notifies(self):
        ctx, target = context(), member()
        with (patch.object(mod_commands, "record_action", return_value=(12, None)) as case,):
            await botmod.warn.callback(ctx, target, reason="Keep it civil")
        case.assert_called_once()
        target.send.assert_awaited_once()
        self.assertEqual(
            target.send.call_args.kwargs["embed"].title, "Warned • Completed"
        )
        self.assertEqual(
            target.send.call_args.kwargs["allowed_mentions"].to_dict()["parse"], []
        )

    async def test_mute_unmute_and_severity_notifications(self):
        for command, args, title in [
            (botmod.mute, ("10m",), "Timed out"),
            (botmod.unmute, (), "Timeout removed"),
            (botmod.mw, ("low",), "Warned and timed out"),
            (botmod.mw, ("severe",), "Warned and banned"),
        ]:
            ctx, target = context(), member()
            target.guild_permissions = NS(administrator=False)
            ctx.guild.fetch_member = AsyncMock(
                side_effect=lambda uid: ctx.author if uid == ctx.author.id else target
            )
            with (
                patch.object(mod_commands, "confirm_intent", return_value=(13, None)),
                patch.object(mod_commands, "prepare_intent", return_value=None),
            ):
                await command.callback(ctx, target, *args)
            self.assertTrue(target.send.await_count)
            self.assertEqual(ctx.send.call_args.kwargs["embed"].title, title)
            if command == botmod.mute:
                self.assertIn(
                    "10m", str(target.send.call_args.kwargs["embed"].to_dict())
                )

    async def test_ban_and_unban_notify_correct_user(self):
        ctx, target = context(), member()
        ctx.guild.ban = AsyncMock()
        ctx.guild.unban = AsyncMock()
        target.guild_permissions = NS(administrator=False)
        ctx.guild.fetch_member = AsyncMock(
            side_effect=lambda uid: ctx.author if uid == ctx.author.id else target
        )
        ctx.guild.fetch_ban = AsyncMock(return_value=NS(user=target))
        with (
            patch.object(botmod.bot, "fetch_user", AsyncMock(return_value=target)),
            patch.object(mod_commands, "confirm_intent", return_value=(14, None)),
            patch.object(mod_commands, "prepare_intent", return_value=None),
        ):
            await botmod.ban.callback(ctx, str(target.id), reason="Spam")
        self.assertEqual(ctx.send.call_args.kwargs["embed"].title, "Banned")
        await botmod.unban.callback(ctx, target.id)
        self.assertEqual(target.send.await_count, 2)
        self.assertEqual(
            target.send.call_args.kwargs["embed"].title, "Unbanned • Completed"
        )

    def test_long_reason_stays_within_embed_limits(self):
        embed = notices.dm_embed(context(), "Warned", "*long* " * 1000)
        self.assertLessEqual(len(embed), 6000)
        self.assertTrue(all(len(f.value) <= 1024 for f in embed.fields))


class CommandUITests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_panel_opens_when_process_diagnostics_fail(self):
        ctx = context()
        ctx.author.send = AsyncMock()
        with patch("management.operations.stats", side_effect=OSError), \
                patch("management.operations.audio_node.process", side_effect=OSError):
            await botmod.panel.callback(ctx)
        reply = ctx.author.send.await_args.kwargs
        fields = {entry.name: entry.value for entry in reply["embed"].fields}
        self.assertEqual(fields["Resources"], "Unavailable")
        self.assertIn("Lavalink process: Unavailable", fields["Services"])
        reply["view"].stop()

    async def test_panel_only_sent_in_dm(self):
        ctx = context()
        ctx.author.send = AsyncMock()
        await botmod.panel.callback(ctx)
        ctx.send.assert_not_awaited()
        controls = ctx.author.send.await_args.kwargs["view"]
        self.assertEqual(
            [item.label for item in controls.children],
            ["Announce", "Maintenance", "Refresh status", "Servers", "Cancel"],
        )
        refresh = next(
            item for item in controls.children if item.label == "Refresh status"
        )
        interaction = NS(
            response=NS(defer=AsyncMock()), edit_original_response=AsyncMock()
        )
        with patch.dict(botmod.bot.feature_state.data, {"maintenance": True}):
            await refresh.callback(interaction)
        embed = interaction.edit_original_response.await_args.kwargs["embed"]
        self.assertTrue(
            next(
                field.value for field in embed.fields if field.name == "Maintenance"
            ).startswith("Enabled")
        )

        self.assertTrue(controls.owner_only)

    async def test_slash_commands_get_private_maintenance_warning(self):
        interaction = NS(response=AsyncMock())
        with patch.dict(botmod.bot.feature_state.data, maintenance=True):
            self.assertFalse(await botmod.bot.tree.interaction_check(interaction))
        reply = interaction.response.send_message.await_args.kwargs
        self.assertEqual(reply["embed"].color.value, theme.WARNING)
        self.assertTrue(reply["ephemeral"])

    async def test_views_are_owner_only_and_expire(self):
        ctx = context()
        view = ui.HelpView(ctx, botmod.bot)
        interaction = NS(user=NS(id=7), response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(interaction))
        self.assertTrue(interaction.response.send_message.call_args.kwargs["ephemeral"])
        view.message = NS(edit=AsyncMock())
        await view.on_timeout()
        self.assertTrue(all(item.disabled for item in view.children))
        view.message.edit.assert_awaited_once()

    async def test_help_categories_cover_commands_and_subcommands(self):
        view = ui.HelpView(context(), botmod.bot)
        expected = {
            c.qualified_name for c in botmod.bot.walk_commands() if not c.hidden
        }
        covered = set()
        for category in ui.CATEGORIES:
            view.category = category
            covered.update(c.qualified_name for c in view.commands())
            for page in range((len(view.commands()) + 4) // 5):
                view.page = page
                embed = view.embed()
                self.assertLessEqual(len(embed), 6000)
                self.assertLessEqual(len(embed.fields), 5)
        self.assertEqual(expected, covered)

    async def test_record_pagination_bounds_and_navigation(self):
        ctx = context()
        embed = discord.Embed(title="Cases")
        for i in range(31):
            embed.add_field(name=str(i), value="x" * 1500)
        await ui.send_record_pages(ctx, embed)
        ctx.send.assert_awaited_once()
        view = ctx.send.call_args.kwargs["view"]
        self.assertEqual(len(view.pages), 7)
        self.assertTrue(view.previous.disabled)
        for page in view.pages:
            self.assertLessEqual(len(page), 6000)
        interaction = NS(response=NS(edit_message=AsyncMock()))
        for _ in range(10):
            await view.next.callback(interaction)
        self.assertEqual(view.page, 6)
        self.assertTrue(view.next.disabled)

    async def test_context_keeps_plain_replies_and_options(self):
        fixture = context()
        ctx = object.__new__(ui.ActualicContext)
        ctx.message = NS(
            guild=fixture.guild,
            author=fixture.author,
            channel=NS(permissions_for=lambda _: NS(embed_links=True)),
        )
        ctx.command = botmod.warn
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await ui.ActualicContext.send(ctx, "Action complete", delete_after=5)
        self.assertEqual(send.call_args.args[0], "Action complete")
        self.assertNotIn("embed", send.call_args.kwargs)
        self.assertEqual(send.call_args.kwargs["delete_after"], 5)

    async def test_context_keeps_plain_fallback_without_embed_permission(self):
        fixture = context()
        ctx = object.__new__(ui.ActualicContext)
        ctx.message = NS(
            guild=fixture.guild,
            author=fixture.author,
            channel=NS(permissions_for=lambda _: NS(embed_links=False)),
        )
        ctx.command = botmod.warn
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await ui.ActualicContext.send(ctx, "Action complete")
        self.assertEqual(send.call_args.args[0], "Action complete")
        self.assertNotIn("embed", send.call_args.kwargs)

    async def test_context_preserves_lastfm_custom_embed(self):
        # Exercise with a real Context so super() follows the proper class hierarchy.
        ctx = object.__new__(ui.ActualicContext)
        ctx.message = NS(guild=None, author=NS(id=1))
        ctx.command = botmod.bot.get_command("fmsettings")
        embed = discord.Embed(title="Custom music card", colour=0x123456).set_footer(
            text="(W.I.P)"
        )
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await ctx.send(embed=embed)
        self.assertIs(send.call_args.kwargs["embed"], embed)
        self.assertEqual(embed.footer.text, "(W.I.P)")

    async def test_roll_has_readable_results_and_total(self):
        ctx = context()
        with patch("utilities.community_commands.random.randint", return_value=6):
            from utilities.community_commands import CommunityCommands

            cog = CommunityCommands()
            await cog.roll.callback(cog, ctx, "2d6")
        embed = ctx.send.call_args.kwargs["embed"]
        self.assertEqual({f.name: f.value for f in embed.fields}, {"Rolls": "`6` `6`"})
        self.assertTrue(embed.description.startswith("## 12\n"))

    async def test_profile_tabs_show_roles_avatar_and_active_selection(self):
        ctx = context()
        ctx.guild.default_role = object()
        target = NS(
            name="Member",
            display_name="Member",
            discriminator="0",
            id=4,
            created_at=discord.utils.utcnow(),
            joined_at=None,
            roles=[NS(mention="<@&5>")],
            top_role=NS(mention="<@&5>"),
            display_avatar=NS(url="https://example.com/avatar.png"),
        )
        view = ui.ProfileView(ctx, target)
        interaction = NS(response=NS(edit_message=AsyncMock()))
        await view.roles_button.callback(interaction)
        self.assertEqual(view.roles_button.style, discord.ButtonStyle.primary)
        self.assertIn(
            "<@&5>",
            interaction.response.edit_message.call_args.kwargs["embed"].description,
        )
        await view.avatar_button.callback(interaction)
        self.assertEqual(
            interaction.response.edit_message.call_args.kwargs["embed"].image.url,
            target.display_avatar.url,
        )
        await view.overview_button.callback(interaction)
        overview = interaction.response.edit_message.call_args.kwargs["embed"]
        self.assertEqual(overview.author.name, "Server profile")
        self.assertEqual(overview.title, target.name)
        self.assertEqual(view.overview_button.style, discord.ButtonStyle.primary)

    async def test_maximum_record_text_stays_under_discord_limit(self):
        ctx = context()
        embed = discord.Embed(title="t" * 256, description="d" * 4096)
        for i in range(15):
            embed.add_field(name="n" * 256, value="v" * 1024)
        await ui.send_record_pages(ctx, embed)
        for page in ctx.send.call_args.kwargs["view"].pages:
            self.assertLessEqual(len(page), 6000)
            self.assertLessEqual(len(page.fields), 5)

    async def test_bot_permission_error_is_actionable(self):
        for handler in (
            botmod.ban_error,
            botmod.kick_error,
            botmod.mute_error,
            botmod.unmute_error,
            botmod.unban_error,
        ):
            ctx = context()
            await handler(ctx, commands.BotMissingPermissions(["ban_members"]))
            self.assertIn("Ban Members", ctx.send.call_args.kwargs["embed"].description)


class ExpiredPanelTests(unittest.IsolatedAsyncioTestCase):
    def interaction(self, custom_id, message_id=5, done=False):
        import re

        store = NS(_views={5: {(2, "live"): object()}, None: {(2, "persistent"): object()}},
                   _dynamic_items={re.compile(r"ticket:\d+"): object})
        response = NS(is_done=lambda: done, send_message=AsyncMock())
        return NS(type=discord.InteractionType.component, data={"custom_id": custom_id, "component_type": 2},
                  message=NS(id=message_id), client=NS(_connection=NS(_view_store=store)), response=response)

    async def test_only_unclaimed_clicks_get_the_expired_reply(self):
        for custom_id in ("live", "persistent", "ticket:42"):
            item = self.interaction(custom_id)
            self.assertFalse(await ui.explain_expired_panel(item, grace=0))
            item.response.send_message.assert_not_awaited()
        stale = self.interaction("live", message_id=6)  # The menu's message isn't tracked any more.
        self.assertTrue(await ui.explain_expired_panel(stale, grace=0))
        self.assertIn("ACT-007", stale.response.send_message.await_args.args[0])
        self.assertTrue(stale.response.send_message.await_args.kwargs["ephemeral"])
        answered = self.interaction("gone", done=True)  # A menu answered during the grace period.
        self.assertFalse(await ui.explain_expired_panel(answered, grace=0))
        answered.response.send_message.assert_not_awaited()
        command = self.interaction("gone")
        command.type = discord.InteractionType.application_command
        self.assertFalse(await ui.explain_expired_panel(command, grace=0))
