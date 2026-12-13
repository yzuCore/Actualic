import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

import bot
from community.settings import Community, ModuleView
from core import theme
from core.command_ui import card, command_usage, UsageError
from database import data_manager
from database.storage import load_json, update_record
from security.security_features import Protection
from tests.test_protection import Guild


class DevelopmentReview(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_interleaved_settings_writers(self):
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

    def test_case_ids_and_failed_write(self):
        path = self.root / "data.json"
        with patch.object(data_manager, "DATA_FILE", path), patch.object(
            data_manager, "data", {}
        ):
            with ThreadPoolExecutor(4) as workers:
                cases = list(
                    workers.map(
                        lambda _: data_manager.add_case(4, "low", guild_id=100),
                        range(12),
                    )
                )
            self.assertEqual(
                sorted(case["case_id"] for case in cases), list(range(1, 13))
            )
            original = load_json(path)
            with self.assertRaises(ValueError):
                update_record(path, "guild_cases", lambda _: float("nan"))
            self.assertEqual(load_json(path), original)

    async def test_public_alert_destination_blocks_delivery(self):
        guild = Guild()
        channel = guild.channel()
        permissions = lambda member: discord.Permissions.all()
        channel.permissions_for = permissions
        service = Protection(NS(user=guild.me), self.root, lambda: {})
        service.update(guild.id, alert_channel=channel.id)
        with self.assertRaises(UsageError):
            service.validate_alert_channel(guild)
        await service.alert(guild, "Moderator event", "Private details", key="fixture")
        channel.send.assert_not_awaited()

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

    async def test_expiry_without_additional_deletions(self):
        now = discord.utils.utcnow()
        with patch.dict(
            bot.sniped_messages,
            {1: {"time": now - timedelta(hours=2)}, 2: {"time": now}},
            clear=True,
        ):
            with patch.object(bot, "snipe_blocked", return_value=False):
                await bot.expire_snipes.coro()
            self.assertEqual(set(bot.sniped_messages), {2})

    def test_theme_usage_and_rate_limits(self):
        self.assertEqual(card("Status").colour.value, theme.PRIMARY)
        ctx = NS(command=bot.bot.get_command("ticketpanel"), clean_prefix=".")
        self.assertIn('.ticketpanel "Support Tickets"', command_usage(ctx))
        self.assertEqual(bot.shazam.cooldown.rate, 2)
        self.assertEqual(bot.bot.get_command("music").cooldown.rate, 12)

    async def test_private_audit_prompt_has_no_findings_and_rejects_revoked_admin(self):
        from security.security_tools import AuditPrompt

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
            "security.security_tools.private_audit", new_callable=AsyncMock
        ) as send:
            await view.open(click)
            send.assert_awaited_once_with(ctx, None, click)
        self.assertTrue(view.is_finished())

    async def test_legacy_exemption_rejects_everyone(self):
        guild = Guild()
        guild.default_role.guild = guild
        from security.security_features import Protection
        protection = Protection(NS(user=guild.me), self.root, lambda: {})
        ctx = NS(guild=guild, author=guild.members[guild.owner_id], bot=NS(protection=protection))
        with self.assertRaises(UsageError):
            await bot.whitelist.callback(ctx, "add", guild.default_role)

    async def test_deleted_panel_cleanup_scoped_to_guild(self):
        from community import panels
        from discord.ext import commands

        client = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        self.addAsyncCleanup(client.close)
        client.community = svc = Community(self.root)
        for guild_id in (1, 2):
            svc.change(guild_id, panels={"33": {"kind": "ticket"}})
        panels.install(client)
        await client.extra_events["on_raw_message_delete"][0](
            NS(guild_id=1, message_id=33)
        )
        self.assertFalse(svc.config(1)["panels"])
        self.assertIn("33", svc.config(2)["panels"])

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

    def test_audit_cards_use_names_and_actual_changes(self):
        from community.events import audit_card

        guild = Guild()
        actor = guild.members[1]
        now = discord.utils.utcnow()
        entry = NS(
            guild=guild,
            user=actor,
            user_id=actor.id,
            target=guild.members[4],
            reason="Review complete",
            created_at=now,
            action=NS(name="member_role_update"),
            before=NS(roles=[guild.mod]),
            after=NS(roles=[guild.admin]),
        )
        event, embed = audit_card(entry)
        self.assertEqual((event, embed.title), ("role", "Member roles changed"))
        fields = {f.name: f.value for f in embed.fields}
        self.assertIn(actor.name, fields["Performed by"])
        self.assertEqual(fields["Roles added"], guild.admin.name)
        self.assertEqual(fields["Roles removed"], guild.mod.name)
        self.assertEqual(fields["Reason"], "Review complete")
        entry.action.name = "member_update"
        entry.before, entry.after = NS(timed_out_until=None), NS(
            timed_out_until=now + timedelta(minutes=10)
        )
        _, embed = audit_card(entry)
        self.assertIn("0:10:00", [f.value for f in embed.fields])
        entry.after = NS(nick="new")
        self.assertIsNone(audit_card(entry))

    def test_role_change_has_before_and_after(self):
        from community.events import audit_card

        guild = Guild()
        entry = NS(
            guild=guild,
            user=None,
            user_id=None,
            target=guild.mod,
            reason=None,
            created_at=discord.utils.utcnow(),
            action=NS(name="role_update"),
            before=NS(name="Helper", permissions=discord.Permissions.none()),
            after=NS(
                name="Moderator", permissions=discord.Permissions(manage_messages=True)
            ),
        )
        _, embed = audit_card(entry)
        fields = {f.name: f.value for f in embed.fields}
        self.assertIn("Helper", fields["Changes"])
        self.assertIn("Moderator", fields["Changes"])
        self.assertIn("manage messages", fields["Permissions granted"])
