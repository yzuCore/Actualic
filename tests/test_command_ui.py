import subprocess
import sys
import unittest
from types import SimpleNamespace, SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

import bot
import bot as botmod
from core import command_ui as ui, help_ui, theme
from core.command_input import owner_only
from core.help_catalogue import CATEGORIES, OWNER, OWNER_WORDING
from core.command_ui import ActualicContext, card, command_usage
from tests.fixtures import PROJECT, TempFolderCase, context, menu_text
from tests.support import Guild
from utilities import service_commands


class CommandUITests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_panel_opens_when_process_diagnostics_fail(self):
        ctx = context()
        ctx.author.send, ctx.message = AsyncMock(), NS(delete=AsyncMock())
        with patch("psutil.Process", side_effect=OSError), \
                patch("management.console.recent_logs", side_effect=OSError):
            await botmod.panel.callback(ctx)
            menu = ctx.author.send.await_args.kwargs["view"]
            menu.page = "health"
            await menu.prepare()
        self.assertIn("**Processor and memory** Unavailable", menu_text(menu))
        menu.stop()

    async def test_asking_for_the_panel_in_a_server_deletes_the_message(self):
        for guild, deletions in ((context().guild, 1), (None, 0)):
            ctx = context()
            ctx.guild, ctx.author.send, ctx.message = guild, AsyncMock(), NS(delete=AsyncMock())
            await botmod.panel.callback(ctx)
            self.assertEqual(ctx.message.delete.await_count, deletions)
            ctx.author.send.await_args.kwargs["view"].stop()
        refused = discord.Forbidden(NS(status=403, reason="no"), "no")
        ctx = context()
        ctx.message = NS(delete=AsyncMock(side_effect=refused))
        ctx.author.send = AsyncMock(side_effect=refused)
        await botmod.panel.callback(ctx)
        self.assertEqual(ctx.send.await_args.kwargs, {"delete_after": 15})

    async def test_panel_only_sent_in_dm(self):
        ctx = context()
        ctx.author.send, ctx.message = AsyncMock(), NS(delete=AsyncMock())
        await botmod.panel.callback(ctx)
        ctx.send.assert_not_awaited()
        controls = ctx.author.send.await_args.kwargs["view"]
        buttons = {item.label: item for item in controls.walk_children() if isinstance(item, discord.ui.Button)}
        self.assertEqual(list(buttons), ["Maintenance", "New server notes: on", "Refresh", "Close"])
        interaction = NS(
            response=NS(defer=AsyncMock(), is_done=lambda: False), edit_original_response=AsyncMock()
        )
        with patch.dict(botmod.bot.feature_state.data, {"maintenance": True}):
            await buttons["Refresh"].callback(interaction)
        self.assertIs(interaction.edit_original_response.await_args.kwargs["view"], controls)
        self.assertIn("Maintenance on", menu_text(controls))
        self.assertEqual(interaction.edit_original_response.await_args.kwargs["attachments"][0].filename, "eye-maintenance.gif")

        press = NS(user=ctx.author, response=NS(send_message=AsyncMock()))
        with patch.object(botmod.bot, "is_owner", AsyncMock(return_value=False)):
            self.assertFalse(await controls.interaction_check(press))
        controls.stop()

    async def test_slash_commands_get_private_maintenance_warning(self):
        interaction = NS(response=AsyncMock())
        with patch.dict(botmod.bot.feature_state.data, maintenance=True):
            self.assertFalse(await botmod.bot.tree.interaction_check(interaction))
        reply = interaction.response.send_message.await_args.kwargs
        self.assertEqual(reply["embed"].color.value, theme.WARNING)
        self.assertTrue(reply["ephemeral"])

    async def test_views_are_owner_only_and_expire(self):
        ctx = context()
        view = help_ui.HelpLayout(ctx, botmod.bot)
        interaction = NS(user=NS(id=7), response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(interaction))
        self.assertTrue(interaction.response.send_message.call_args.kwargs["ephemeral"])
        view.message = NS(edit=AsyncMock())
        await view.on_timeout()
        self.assertTrue(all(item.disabled for item in view.walk_children() if hasattr(item, "disabled")))
        view.message.edit.assert_awaited_once()

    def test_the_menu_reaches_every_command_in_the_real_bot(self):
        done = subprocess.run([sys.executable, "-B", "-m", "unittest", "tests.help_checks"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", cwd=PROJECT, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-4000:])
        self.assertIn("Ran 11 tests", done.stderr)

    async def test_owner_only_commands_are_marked_and_have_their_own_section(self):
        names = {command.qualified_name for command in help_ui.in_category(botmod.bot, OWNER)}
        self.assertLessEqual({"modules", "antinuke", "protection approval", "musicdj"}, names)
        self.assertFalse(names & {"play", "ban", "help"})
        self.assertIn(OWNER, [option.label for option in help_ui.help_options(OWNER)])
        with patch.object(help_ui.icons, "icon", return_value="<:mod_warn:1>"):
            self.assertEqual(help_ui.owner_note(), "-# <:mod_warn:1> Owner only")
        for command in botmod.bot.walk_commands():
            if ui.public_command(command):
                heading = help_ui.command_parts(context(), command)[0]
                self.assertEqual(heading.endswith("\n-# ⚠️ Owner only"), owner_only(command), command.qualified_name)
                self.assertNotIn("Server owner:", heading)

    def test_every_way_of_naming_the_owner_marks_a_command(self):
        for text, marked in (("Server owner: post the room controls.", True), ("Owner: set it up.", True),
                             ("Owner, beta bot only: try it.", True), ("Back up recent messages. Server owner only.", True),
                             ("Choose who counts as staff. Server owner only.", True),
                             ("Give your room to someone else, so they're the owner.", False), ("See who owns a room.", False)):
            with self.subTest(text=text):
                self.assertEqual(bool(OWNER_WORDING.search(text)), marked)

    async def test_subcommands_are_listed_only_beside_their_own_command(self):
        for category, roots in CATEGORIES.items():
            strays = [c.qualified_name for c in help_ui.in_category(botmod.bot, category) if c.qualified_name.split()[0] not in roots]
            self.assertEqual(strays, [], category)
        listed = {c.qualified_name for c in help_ui.in_category(botmod.bot, "Music")}
        self.assertIn("remove", listed)
        self.assertNotIn("birthday remove", listed)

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

    async def test_plain_replies_become_embeds_and_keep_their_options(self):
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
            self.assertIsNone(send.call_args.args[0])
            self.assertIn("Action complete", send.call_args.kwargs["embed"].description)
            self.assertEqual(send.call_args.kwargs["delete_after"], 5)
            await ui.ActualicContext.send(ctx, "ｃｏｐｙ ｍｅ", as_written=True)
        self.assertEqual(send.call_args.args[0], "ｃｏｐｙ ｍｅ")
        self.assertNotIn("embed", send.call_args.kwargs)

    async def test_a_timeout_that_just_ended_doesnt_cost_the_embed(self):
        def permissions(member):
            return NS(embed_links=member.timed_out_until is None)

        me = NS(id=3, timed_out_until=discord.utils.utcnow())
        ctx = object.__new__(ui.ActualicContext)
        ctx.message = NS(guild=NS(id=1, me=me), author=NS(id=4), channel=NS(permissions_for=permissions))
        ctx.command = None
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await ctx.send(embed=ui.card("Actualic needs permission", "Moderate Members"))
        self.assertIsNone(send.call_args.args[0])
        self.assertIn("needs permission", send.call_args.kwargs["embed"].title)
        self.assertIsNotNone(me.timed_out_until)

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

    async def test_maximum_record_text_stays_under_discord_limit(self):
        ctx = context()
        embed = discord.Embed(title="t" * 256, description="d" * 4096)
        for i in range(15):
            embed.add_field(name="n" * 256, value="v" * 1024)
        await ui.send_record_pages(ctx, embed)
        for page in ctx.send.call_args.kwargs["view"].pages:
            self.assertLessEqual(len(page), 6000)
            self.assertLessEqual(len(page.fields), 5)

    async def test_record_pages_keep_original_branding_and_count(self):
        import discord
        from core.command_ui import PagesView, record_pages

        original = discord.Embed(title="Moderation history", colour=0xD4613C)
        original.set_thumbnail(url="https://example.com/avatar")
        original.set_footer(text="6 recorded cases")
        for i in range(6):
            original.add_field(name=f"Case {i}", value="Example")
        view = PagesView(NS(author=NS(id=4)), record_pages(None, original))
        view.page = 1
        page = view.embed()
        self.assertEqual(page.colour, original.colour)
        self.assertEqual(page.thumbnail.url, original.thumbnail.url)
        self.assertEqual(page.footer.text, "6 recorded cases · Page 2/2")
        self.assertEqual(len(original.fields), 6)

    async def test_context_keeps_intentionally_removed_metadata(self):
        ctx = object.__new__(ActualicContext)
        ctx.message = SimpleNamespace(
            guild=None, author=SimpleNamespace(), channel=None
        )
        ctx.command = None
        embed = card("Compact")
        embed.remove_footer()
        embed.timestamp = None
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await ctx.send(embed=embed)
        sent = send.await_args.kwargs["embed"]
        self.assertIsNone(sent.footer.text)
        self.assertIsNone(sent.timestamp)


class EmbedFallbackTests(TempFolderCase):
    def test_embed_limits_keep_original_and_total_budget(self):
        import discord
        from core.command_ui import embed_limits

        embed = discord.Embed(title="Title", description="x" * 4500)
        for _ in range(28):
            embed.add_field(name="Field", value="y" * 1200)
        bounded = embed_limits(embed)
        self.assertLessEqual(len(bounded), 6000)
        self.assertLessEqual(len(bounded.fields), 25)
        self.assertEqual(len(embed.description), 4500)
        self.assertEqual(len(embed.fields), 28)

    async def test_embedded_response_survives_missing_embed_permission(self):
        from core.command_ui import ActualicContext
        from discord.ext import commands

        ctx = object.__new__(ActualicContext)
        guild = Guild()
        ctx.message = NS(
            guild=guild,
            author=guild.me,
            channel=NS(permissions_for=lambda _: discord.Permissions.none()),
        )
        ctx.command = None
        ctx.bot = NS()
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await ctx.send(embed=card("Result", "@everyone"))
        self.assertIn("Result", send.await_args.args[0])
        self.assertNotIn("embed", send.await_args.kwargs)
        self.assertFalse(send.await_args.kwargs["allowed_mentions"].everyone)

    def test_cards_use_the_theme_and_usage_text_uses_the_server_prefix(self):
        self.assertEqual(card("Status").colour.value, theme.BRAND)
        ctx = NS(command=bot.bot.get_command("ticketpanel"), clean_prefix=".")
        self.assertIn('.ticketpanel "Support Tickets"', command_usage(ctx))
        self.assertEqual(service_commands.shazam.cooldown.rate, 2)
        self.assertEqual(bot.bot.get_command("music").cooldown.rate, 12)
