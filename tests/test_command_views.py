import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

import bot as botmod
from core import command_ui as ui
from core.command_input import (
    AmbiguousTarget,
    MemberOrRoleReference,
    RoleReference,
    duration_label,
    duration_seconds,
    retention_days,
)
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
        stale = self.interaction("live", message_id=6)
        self.assertTrue(await ui.explain_expired_panel(stale, grace=0))
        self.assertIn("has expired", stale.response.send_message.await_args.args[0])
        self.assertTrue(stale.response.send_message.await_args.kwargs["ephemeral"])
        answered = self.interaction("gone", done=True)
        self.assertFalse(await ui.explain_expired_panel(answered, grace=0))
        answered.response.send_message.assert_not_awaited()
        command = self.interaction("gone")
        command.type = discord.InteractionType.application_command
        self.assertFalse(await ui.explain_expired_panel(command, grace=0))


class ArgumentTests(unittest.IsolatedAsyncioTestCase):
    def test_flexible_duration_and_legacy_days(self):
        self.assertEqual(duration_seconds("2 weeks", maximum=28 * 86400), 14 * 86400)
        self.assertEqual(duration_label(retention_days("5m", maximum=7) * 86400), "5m")
        self.assertEqual(retention_days("7", maximum=7), 7)

    async def test_cross_type_ambiguity_rejects_instead_of_selecting(self):
        member = NS(name="Support", display_name="Support", global_name=None, id=1)
        role = NS(name="SUPPORT", id=2)
        ctx = NS(guild=NS(chunked=True, members=[member], roles=[role]))
        with self.assertRaises(AmbiguousTarget):
            await MemberOrRoleReference().convert(ctx, '"support"')
        self.assertIs(await RoleReference().convert(ctx, '"support"'), role)
