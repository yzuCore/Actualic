import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from aiohttp import web
import discord

import bot
from core.command_input import AmbiguousTarget, MemberOrRoleReference, RoleReference
from dashboard.staff_api import staff_api
from security.ops_cog import StaffOperations
from security.ops_policy import aliases, automation_rule_id, rule_position
from security.security_tools import ServerSetupView


class UsabilityRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_cross_type_ambiguity_rejects_instead_of_selecting(self):
        member = NS(name="Support", display_name="Support", global_name=None, id=1)
        role = NS(name="SUPPORT", id=2)
        ctx = NS(guild=NS(chunked=True, members=[member], roles=[role]))
        with self.assertRaises(AmbiguousTarget):
            await MemberOrRoleReference().convert(ctx, '"support"')
        self.assertIs(await RoleReference().convert(ctx, '"support"'), role)

    async def test_downgraded_user_cannot_open_setup_controls(self):
        member = NS(id=1, guild_permissions=discord.Permissions.none())
        guild = NS(get_member=lambda _: member)
        ctx = NS(guild=guild, author=member)
        view = ServerSetupView(ctx, object())
        view.choose._values = ["security"]
        response = NS(send_message=AsyncMock())
        await view.choose.callback(NS(guild=guild, user=member, response=response))
        self.assertIn("Manage Server", response.send_message.await_args.args[0])
        view.stop()

    async def test_legacy_purge_requires_confirmation(self):
        ops = NS(purge=AsyncMock(return_value=1))
        cog = NS(ops=ops)
        ctx = NS(guild=object(), author=object())
        with self.assertRaisesRegex(bot.UsageError, "confirm"):
            await StaffOperations.perform(cog, ctx, "purge", "12345")
        ops.purge.assert_not_awaited()
        await StaffOperations.perform(cog, ctx, "purge", "12345 DELETE")
        ops.purge.assert_awaited_once_with(ctx.guild, ctx.author, 12345)

    async def test_dashboard_rejects_malformed_json_and_unconfirmed_purge(self):
        service = NS(allowed=lambda *_: True, purge=AsyncMock())
        req = NS(method="POST", json=AsyncMock(side_effect=ValueError))
        with self.assertRaises(web.HTTPBadRequest):
            await staff_api(req, object(), object(), service)
        req.json = AsyncMock(return_value={"action": "purge", "subject": "12345"})
        with self.assertRaises(web.HTTPBadRequest):
            await staff_api(req, object(), object(), service)
        service.purge.assert_not_awaited()

    def test_stable_rule_id_survives_edit_and_reorder(self):
        first, second = aliases(
            [
                {"template": "rules"},
                {
                    "trigger": "keyword",
                    "match": "test",
                    "action": "reply",
                    "text": "Hello",
                },
            ]
        )
        key = automation_rule_id(first)
        edited = aliases(json.loads(json.dumps([second, {**first, "cooldown": 90}])))
        self.assertEqual(rule_position(edited, key), 1)
        self.assertEqual(rule_position(edited, "1"), 0)
        self.assertEqual(automation_rule_id(edited[1]), key)

    def test_nested_command_names_are_case_insensitive(self):
        self.assertIsNotNone(bot.bot.get_command("SECURITY SeTuP"))
        self.assertTrue(bot.bot.get_command("diagnostics").hidden)

    async def test_saved_staff_note_reports_receipt_failure_as_saved(self):
        response = NS(status=403, reason="Forbidden")
        actor = NS(send=AsyncMock(side_effect=discord.Forbidden(response, "DM closed")))
        ctx = NS(author=actor, send=AsyncMock())
        service = NS(perform=AsyncMock(return_value="Private record saved."))
        await StaffOperations.send_result(service, ctx, "note", "fixture")
        self.assertTrue(ctx.send.await_args.args[0].startswith("Saved."))

    async def test_record_pagination_rechecks_staff_permissions(self):
        from core.command_ui import card
        from security.ops_cog import StaffRecordPages

        member = NS(id=7)
        guild = NS(id=4, get_member=lambda _: member)
        ctx = NS(author=member, guild=guild, bot=NS(get_guild=lambda _: guild))
        service = NS(allowed=lambda *_: False)
        view = StaffRecordPages(ctx, service, "staff", [card("First"), card("Second")])
        interaction = NS(user=member, response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(interaction))
        self.assertIn("access", interaction.response.send_message.await_args.args[0])
        view.stop()
