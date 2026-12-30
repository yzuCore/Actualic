import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

import bot
from core.command_input import OwnerSettingsRequired
from core.command_ui import UsageError
from security.ops_cog import StaffOperations
from security.ops_policy import aliases, automation_rule_id, rule_position
from security.security_setup import ServerSetupView
from security.staff_commands import StaffCommands
from security.staff_panel import StaffSetup, VerificationSetup
from tests.fixtures import TempFolderCase
from tests.support import Guild
from tests.test_staff_operations import fixtures


class StaffToolTests(TempFolderCase):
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

    async def test_automation_options_ignore_capital_letters(self):
        cog = NS(append_rule=AsyncMock(), configure=AsyncMock())
        await StaffCommands.automation_template.callback(cog, None, "Rules")
        self.assertEqual(cog.append_rule.await_args.args[1], {"template": "rules"})
        await StaffCommands.automation_action.callback(cog, None, "1", "ALERT")
        changed = cog.configure.await_args.kwargs["edit"]({"rules": [{"trigger": "join", "action": "send", "text": "Hi"}]})
        self.assertEqual(changed["rules"][0]["action"], "alert")

    async def test_staff_editor_rechecks_permission_and_merges_rule_edits(self):
        guild, owner, staff = fixtures()
        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp:
            bot = Mock()
            bot.get_command.return_value = None
            bot.feature_state = NS(data={})
            impl = StaffOperations(bot, Path(tmp))
            bot.staff_ops = impl.ops
            await impl.ops.store.start()
            cog = StaffCommands(impl)
            ctx = NS(
                guild=guild, author=owner, clean_prefix="!", bot=bot, send=AsyncMock()
            )
            await asyncio.gather(
                cog.append_rule(
                    ctx,
                    {
                        "trigger": "command",
                        "match": "welcome",
                        "action": "reply",
                        "text": "Welcome",
                    },
                ),
                cog.append_rule(
                    ctx,
                    {
                        "trigger": "command",
                        "match": "links",
                        "action": "reply",
                        "text": "Links",
                    },
                ),
            )
            self.assertEqual(len(impl.ops.config(guild)["automation"]["rules"]), 2)
            panel = StaffSetup(ctx, impl.ops, "verification")
            modal = VerificationSetup(panel)
            self.assertEqual(len(modal.children), 3)
            guild.fetch_member = AsyncMock(return_value=staff)
            with self.assertRaises(UsageError):
                await panel.current_member(NS(guild=guild, user=owner), "verification")

    async def test_owner_panels_silent_for_members_and_deny_other_admins(self):
        from bot import ActualicBot, bot, guild_context

        guild = Guild()
        for name in ("protection exempt", "wl", "eventlog", "modules", "setup-antinuke", "protection integrations",
                     "protection alerts", "protection threshold", "protection spam", "protection staff",
                     "security raid"):
            ctx = NS(guild=guild, author=guild.members[1], command=bot.get_command(name), send=AsyncMock())
            with self.assertRaises(OwnerSettingsRequired):
                await guild_context(ctx)
        ctx = NS(guild=guild, author=guild.members[4], command=bot.get_command("modules"), send=AsyncMock())
        async with ActualicBot(command_prefix=".", intents=discord.Intents.none()) as instance:
            with patch.object(commands.Bot, "invoke", new_callable=AsyncMock) as invoke:
                await instance.invoke(ctx)
                invoke.assert_not_awaited()
                ctx.send.assert_not_awaited()

    async def test_private_audit_prompt_has_no_findings_and_rejects_revoked_admin(self):
        from security.security_setup import AuditPrompt

        guild = Guild()
        member = guild.members[1]
        ctx = NS(guild=guild, author=member)
        view = AuditPrompt(ctx, None)
        self.addCleanup(view.stop)
        layout = view.to_components()
        self.assertEqual(len(layout), 1)
        self.assertNotIn(member.name, str(layout))
        click = NS(user=member, guild_id=guild.id, response=AsyncMock())
        member.roles = [guild.default_role]
        await view.open(click)
        self.assertTrue(click.response.send_message.await_args.kwargs["ephemeral"])
        self.assertFalse(view.is_finished())
        member.roles.append(guild.admin)
        with patch(
            "security.security_setup.private_audit", new_callable=AsyncMock
        ) as send:
            await view.open(click)
            send.assert_awaited_once_with(ctx, None, click)
        self.assertTrue(view.is_finished())
