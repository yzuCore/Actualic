"""Buttons, pages and menus that commands send."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

import bot as botmod
from core import command_ui as ui
from tests.fixtures import context


class ViewPermissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_view_rechecks_identity_and_permissions(self):
        ctx = context()
        view = botmod.RestrictedView(ctx, permission="administrator")
        interaction = NS(user=NS(id=2), response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(interaction))
        interaction.user = ctx.author
        self.assertTrue(await view.interaction_check(interaction))
        ctx.author.guild_permissions.administrator = False
        self.assertFalse(await view.interaction_check(interaction))
        view.stop()

    async def test_owner_view_rechecks_owner(self):
        ctx = context()
        view = botmod.RestrictedView(ctx, owner_only=True)
        interaction = NS(user=ctx.author, response=NS(send_message=AsyncMock()))
        with patch.object(botmod.bot, "is_owner", AsyncMock(return_value=False)):
            self.assertFalse(await view.interaction_check(interaction))
        view.stop()

    async def test_long_lists_are_split_into_embeds_within_discord_limits(self):
        ctx = context()
        embed = botmod.discord.Embed(title="Cases")
        for i in range(26):
            embed.add_field(name=str(i), value="x" * 900)
        await botmod.send_embed_pages(ctx, embed)
        self.assertEqual(
            sum(len(c.kwargs["embed"].fields) for c in ctx.send.call_args_list), 26
        )
        self.assertTrue(
            all(len(c.kwargs["embed"]) <= 6000 for c in ctx.send.call_args_list)
        )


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
        self.assertIn("has expired", stale.response.send_message.await_args.args[0])
        self.assertTrue(stale.response.send_message.await_args.kwargs["ephemeral"])
        answered = self.interaction("gone", done=True)  # A menu answered during the grace period.
        self.assertFalse(await ui.explain_expired_panel(answered, grace=0))
        answered.response.send_message.assert_not_awaited()
        command = self.interaction("gone")
        command.type = discord.InteractionType.application_command
        self.assertFalse(await ui.explain_expired_panel(command, grace=0))
