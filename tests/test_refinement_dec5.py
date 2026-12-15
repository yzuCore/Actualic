import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord import app_commands
from discord.ext import commands

from community.settings import require_module_access
from core.command_input import OwnerSettingsRequired, ServiceError, send_command_error, send_slash_error
from core.command_ui import BriefUsageError, UsageError
from moderation.authorization import check_timeout_target
from moderation.member_roles import check_roles, install
from security.security_features import Protection
from tests.support import Guild, Role
from utilities.fortnite import Fortnite, DropView, image, named_locations, shop_pages


class RefinementTests(unittest.IsolatedAsyncioTestCase):
    async def test_music_rank_does_not_take_artist_credit_from_upload_title(self):
        from community.music import rank_tracks

        other = NS(source_name="soundcloud", title="Stay by Rihanna", author="Other", uri="other")
        artist = NS(source_name="soundcloud", title="Stay", author="Rihanna", uri="artist")
        for query in ("Stay by Rihanna", "Stay Rihanna"):
            result = rank_tracks(query, [other, artist])
            self.assertIs(result[0] if isinstance(result, list) else result, artist)

    async def test_music_can_offer_credited_remixes_when_provider_has_no_artist_upload(self):
        from community.music import rank_tracks

        credited = NS(source_name="soundcloud", title="Nettspend — Goin Dumb (flip by uploader)", author="Uploader")
        unrelated = NS(source_name="soundcloud", title="Goin Dumb (prod by another artist)", author="Another")
        self.assertEqual(rank_tracks("goin dumb by nettspend", [unrelated, credited]), [credited])

    async def test_administrator_role_requires_owner_and_bot_hierarchy(self):
        guild = Guild()
        owner, moderator, target = (
            guild.members[guild.owner_id], guild.members[1], guild.members[4]
        )
        chosen = Role(73, 1, admin=True)
        chosen.is_default = lambda: False
        with self.assertRaisesRegex(BriefUsageError, "server owner"):
            check_roles(guild, moderator, target, guild.me, chosen)
        check_roles(guild, owner, target, guild.me, chosen)
        chosen.position = guild.me.top_role.position
        with self.assertRaisesRegex(BriefUsageError, "Actualic’s highest role"):
            check_roles(guild, owner, target, guild.me, chosen)

    def test_owner_can_manage_own_role_below_actualic(self):
        guild = Guild()
        owner, moderator = guild.members[guild.owner_id], guild.members[1]
        chosen = Role(74, 1)
        chosen.is_default = lambda: False
        owner.top_role.position = guild.me.top_role.position + 1
        check_roles(guild, owner, owner, guild.me, chosen)
        with self.assertRaises(BriefUsageError):
            check_roles(guild, moderator, moderator, guild.me, chosen)
        chosen.position = guild.me.top_role.position + 1
        with self.assertRaisesRegex(BriefUsageError, "Actualic’s highest role"):
            check_roles(guild, owner, owner, guild.me, chosen)

    def test_timeout_accepts_bot_targets_without_administrator(self):
        check_timeout_target(NS(bot=True, guild_permissions=discord.Permissions.none()))
        with self.assertRaisesRegex(UsageError, "Administrator"):
            check_timeout_target(
                NS(bot=True, guild_permissions=discord.Permissions(administrator=True))
            )

    async def test_music_search_offers_upload_variants_for_exact_match(self):
        from community.music import rank_tracks

        original = NS(source_name="soundcloud", title="Track", author="Artist", uri="original")
        edited = NS(source_name="soundcloud", title="Track (remix)", author="Artist", uri="remix")
        self.assertEqual(rank_tracks("Track by Artist", [edited, original]), [original, edited])

    async def test_role_shorthand_confirms_then_rechecks_before_remove(self):
        guild = Guild()
        target = guild.members[4]
        target.remove_roles = AsyncMock()
        chosen = Role(72, 1, name="Events")
        chosen.is_default = lambda: False
        guild.roles.append(chosen)
        target.roles.append(chosen)
        guild.fetch_roles = AsyncMock(return_value=guild.roles)
        with tempfile.TemporaryDirectory() as directory:
            async with commands.Bot(command_prefix="?", intents=discord.Intents.none()) as bot:
                bot._connection.user = guild.me
                bot.feature_state = NS(data={})
                install(bot, Path(directory))
                command = bot.get_command("role")
                ctx = NS(guild=guild, author=guild.members[1], bot=bot, send=AsyncMock(return_value=NS(edit=AsyncMock())),
                         command=command, clean_prefix="?")
                await command.callback(ctx, target, chosen)
                target.remove_roles.assert_not_awaited()
                view = ctx.send.call_args.kwargs["view"]
                interaction = NS(guild_id=guild.id, user=ctx.author, response=AsyncMock(), followup=AsyncMock())
                with patch("moderation.member_roles.require_moderation_scope", side_effect=UsageError("Revoked")):
                    await view.remove.callback(interaction)
                target.remove_roles.assert_not_awaited()
                self.assertIn("Revoked", interaction.followup.send.call_args.args[0])

    async def test_all_module_changes_require_server_owner(self):
        guild = Guild()
        require_module_access(guild, guild.members[guild.owner_id], "prefix")
        for member in (guild.members[1], guild.members[4]):
            with self.assertRaises(OwnerSettingsRequired):
                require_module_access(guild, member, "logging")

    async def test_owner_panels_silent_for_members_and_deny_other_admins(self):
        from bot import ActualicBot, bot, guild_context

        guild = Guild()
        # Alert routing, thresholds and raid mode are protection policy: an
        # Administrator who is not the owner must not be able to weaken them.
        for name in ("protection exempt", "wl", "eventlog", "modules", "setup-antinuke", "protection integrations",
                     "protection alerts", "protection threshold", "protection spam", "protection staff",
                     "security raid"):
            ctx = NS(guild=guild, author=guild.members[1], command=bot.get_command(name), send=AsyncMock())
            with self.assertRaises(OwnerSettingsRequired):
                await guild_context(ctx)
        ctx = NS(guild=guild, author=guild.members[4], command=bot.get_command("modules"), send=AsyncMock())
        async with ActualicBot(command_prefix="?", intents=discord.Intents.none()) as instance:
            with patch.object(commands.Bot, "invoke", new_callable=AsyncMock) as invoke:
                await instance.invoke(ctx)
                invoke.assert_not_awaited()
                ctx.send.assert_not_awaited()

    async def test_playback_service_error_has_no_usage_hint(self):
        ctx = NS(command=NS(name="play"), send=AsyncMock())
        await send_command_error(ctx, ServiceError("SoundCloud declined this recording."))
        result = ctx.send.call_args.args[0]
        self.assertIn("ACT-MUSIC-01", result)
        self.assertNotIn("Usage", result)

    async def test_unexpected_failures_log_the_command_name_only(self):
        ctx = NS(command=NS(name="fm", qualified_name="fm np"), message=NS(content="?fm np secret-input"),
                 send=AsyncMock())
        with self.assertLogs("core.command_input", "WARNING") as logged:
            await send_command_error(ctx, KeyError("secret-input"))
        from core.diagnostic_events import parse_event
        from management.monitor import SafeEvents

        record = logged.records[0]
        event = parse_event(record.getMessage())
        self.assertEqual((event["operation"], event["stage"], event["exception"], event["severity"], event["outcome"]),
                         ("fm", "execute", "KeyError", "ERROR", "unconfirmed"))
        self.assertNotIn("secret-input", SafeEvents().format(record))
        self.assertIn("ACT-LISTEN-03", ctx.send.call_args.args[0])
        self.assertIn(event["reference"], ctx.send.call_args.args[0])

    async def test_whitelist_adds_current_exemption_without_legacy_config(self):
        from bot import whitelist

        guild = Guild()
        with tempfile.TemporaryDirectory() as directory:
            target = NS(id=4, guild=guild, mention="<@4>")
            service = Protection(NS(user=guild.me), Path(directory), lambda: {})
            service.update(guild.id, antinuke="alerts")
            ctx = NS(guild=guild, author=guild.members[guild.owner_id],
                     bot=NS(protection=service), send=AsyncMock(), clean_prefix=".")
            await whitelist.callback(ctx, "add", target)
            self.assertEqual(service.config(guild.id)["exempt_users"], [4])
            await whitelist.callback(ctx, "remove", target)
            self.assertEqual(service.config(guild.id)["exempt_users"], [])

    async def test_current_remove_retires_legacy_exemption_and_survives_reopen(self):
        guild = Guild()
        legacy = {str(guild.id): {"whitelisted_users": [4]}}
        owner = guild.members[guild.owner_id]
        with tempfile.TemporaryDirectory() as directory:
            target = NS(id=4, guild=guild, mention="<@4>")
            service = Protection(NS(user=guild.me), Path(directory), lambda: legacy)
            self.assertTrue(service.exempt(guild, 4))
            with self.assertRaises(OwnerSettingsRequired):
                await service.change_exemption(guild, guild.members[1], "add", target)
            await service.change_exemption(guild, owner, "remove", target)
            reopened = Protection(NS(user=guild.me), Path(directory), lambda: legacy)
            self.assertFalse(reopened.exempt(guild, 4))
            self.assertEqual(legacy[str(guild.id)]["whitelisted_users"], [4])
            await reopened.change_exemption(guild, owner, "add", target)
            self.assertTrue(reopened.exempt(guild, 4))

    async def test_revocations_are_removed_from_rollback_reader(self):
        from database.storage import get_record, update_record

        guild = Guild()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "anti_nuke_config.json"
            update_record(legacy, guild.id, lambda _: {
                "whitelisted_users": [4, 5, 6], "whitelisted_roles": [20], "enabled": True,
            })
            update_record(root / "protection_settings.json", guild.id,
                          lambda _: {"revoked_legacy_exempt_users": [4]})
            service = Protection(NS(user=guild.me), root)
            owner = guild.members[guild.owner_id]
            await service.change_exemption(guild, owner, "remove", NS(id=5, guild=guild))
            self.assertEqual(get_record(legacy, guild.id), {
                "whitelisted_users": [6], "whitelisted_roles": [20], "enabled": True,
            })
            self.assertEqual(service.exemption_ids(guild.id, "users"), {6})

    async def test_guided_setup_rejects_changes_to_effective_legacy_roles(self):
        guild = Guild()
        with tempfile.TemporaryDirectory() as directory:
            legacy = {str(guild.id): {"whitelisted_roles": [20]}}
            service = Protection(NS(user=guild.me), Path(directory), lambda: legacy)
            snapshot = service.config(guild.id)
            legacy[str(guild.id)]["whitelisted_roles"].append(21)
            with self.assertRaisesRegex(UsageError, "Exemptions changed"):
                await service.apply_setup(guild.id, snapshot, {"alert_channel": 123}, expected_roles={20})

    async def test_protection_setup_rejects_stale_preview_and_preserves_other_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            guild = Guild()
            service = Protection(NS(user=guild.me), Path(directory), lambda: {})
            review = service.config(guild.id)
            service.update(guild.id, raid_count=15)
            await service.apply_setup(guild.id, review, {"antinuke": "alerts", "alert_channel": 123})
            result = service.config(guild.id)
            self.assertEqual((result["antinuke"], result["raid_count"]), ("alerts", 15))
            with self.assertRaisesRegex(UsageError, "settings changed"):
                await service.apply_setup(guild.id, review, {"recovery": "approval"})
            self.assertEqual(service.config(guild.id)["recovery"], "off")

    async def test_role_rechecks_hierarchy_after_journal_before_discord_mutation(self):
        guild = Guild()
        target = guild.members[4]
        target.add_roles = AsyncMock()
        role = Role(72, 1, name="Events")
        role.is_default = lambda: False
        guild.roles.append(role)
        guild.fetch_roles = AsyncMock(return_value=guild.roles)
        with tempfile.TemporaryDirectory() as directory:
            async with commands.Bot(command_prefix="?", intents=discord.Intents.none()) as bot:
                bot._connection.user = guild.me
                install(bot, Path(directory))
                ctx = NS(guild=guild, author=guild.members[1], bot=bot, send=AsyncMock())
                with patch("moderation.member_roles.prepare_intent", return_value=Path(directory) / "x.intent"), \
                     patch("moderation.member_roles.require_moderation_scope", side_effect=[None, UsageError("Revoked")]), \
                     patch("moderation.member_roles.abandon_intent") as abandon:
                    with self.assertRaisesRegex(UsageError, "Revoked"):
                        await bot.get_command("role add").callback(ctx, target, role)
                    abandon.assert_called_once()
                    target.add_roles.assert_not_awaited()
                role.permissions.manage_roles = True
                with self.assertRaisesRegex(BriefUsageError, "powerful permissions"):
                    check_roles(guild, ctx.author, target, guild.me, role)

    async def test_permission_codes_prefix_and_private_slash(self):
        ctx = NS(command=None, send=AsyncMock())
        await send_command_error(ctx, commands.BotMissingPermissions(["manage_roles"]))
        self.assertEqual(ctx.send.call_args.kwargs["embed"].footer.text, "ACT-003")
        response = NS(is_done=lambda: False, send_message=AsyncMock())
        await send_slash_error(NS(response=response), app_commands.MissingPermissions(["manage_roles"]))
        self.assertEqual(response.send_message.call_args.kwargs["embed"].footer.text, "ACT-002")
        self.assertTrue(response.send_message.call_args.kwargs["ephemeral"])

    async def test_invoke_no_longer_waits_for_typing(self):
        from bot import ActualicBot
        ctx = NS(command=NS(name="fixture"), typing=AsyncMock())
        async with ActualicBot(command_prefix="?", intents=discord.Intents.none()) as bot:
            bot.feature_state = NS(maintenance_check=AsyncMock(return_value=True))
            with patch.object(commands.Bot, "invoke", new_callable=AsyncMock) as invoke:
                await bot.invoke(ctx)
                invoke.assert_awaited_once_with(ctx)
                ctx.typing.assert_not_awaited()

    async def test_fortnite_deduplicates_locations_and_paginates_shop(self):
        data = {"pois": [{"name": "Canyon"}, {"name": "CANYON"}, {"name": "Town"}],
                "images": {"pois": "https://fortnite-api.com/images/map_en.png"}}
        self.assertEqual(named_locations(data), ["Canyon", "Town"])
        view = DropView(NS(author=NS(id=1)), data, named_locations(data))
        old = view.location
        await view.reroll.callback(NS(response=AsyncMock()))
        self.assertNotEqual(old, view.location)
        view.stop()
        entries = [{"finalPrice": 300, "brItems": [{"name": f"Cosmetic {index}"}]} for index in range(12)]
        self.assertEqual(len(shop_pages({"entries": entries})), 2)
        embed = discord.Embed()
        image(embed, "https://fortnite-api.com@elsewhere.example/unsafe.png")
        self.assertIsNone(embed.image.url)

    async def test_fortnite_stats_missing_key_skips_network(self):
        cog = Fortnite()
        with patch.dict("os.environ", {"ACTUALIC_FORTNITE_API_KEY": ""}), \
             patch.object(cog, "fetch", new_callable=AsyncMock) as fetch:
            with self.assertRaisesRegex(BriefUsageError, "configure"):
                await cog.stats.callback(cog, NS(), name="Fixture")
            fetch.assert_not_awaited()
