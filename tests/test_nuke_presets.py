import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord

from security.operations import Operations
from security.antinuke_shortcuts import TrustBots, trust_bots
from security.security_features import Protection
from security.protection_rules import ACTIONS, PRESETS, preset_changes, qualifying_action
from tests.fixtures import ProtectionCase
from tests.support import Guild


class NukePresetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.guild = Guild()
        self.channel = self.guild.channel(overwrites={
            self.guild.default_role: discord.PermissionOverwrite(view_channel=False),
        })
        self.message = NS(edit=AsyncMock())
        self.channel.send.return_value = self.message
        self.ops = NS(protection_incident=AsyncMock(return_value=("saved", 91)), incident=AsyncMock())
        self.service = Protection(NS(user=self.guild.me, staff_ops=self.ops), Path(temp.name), lambda: {})
        self.service.update(self.guild.id, alert_channel=self.channel.id)

    def entry(self, n, action, *, actor=4, before=None, after=None):
        return NS(id=n, action=getattr(discord.AuditLogAction, action), guild=self.guild, user_id=actor,
                  target=NS(id=600+n, name="Fixture"), created_at=discord.utils.utcnow(),
                  before=before or NS(), after=after or NS())

    async def test_nuke_counts_for_the_member_who_ran_it(self):
        self.service.quarantine.apply = AsyncMock(return_value="Quarantined.")
        label = ACTIONS[discord.AuditLogAction.channel_delete]
        self.assertIsNone(await self.service.attribute(self.guild, 4, label, 700, "gen", "nuke-700"))
        self.service.update(self.guild.id, antinuke="quarantine", **preset_changes("harsh"))
        report = await self.service.attribute(self.guild, 4, label, 701, "gen", "nuke-701")
        self.assertIsNotNone(report)
        self.assertEqual(self.service.quarantine.apply.await_args.args[1], 4)
        self.assertIn("audit entry nuke-701", self.service.quarantine.apply.await_args.args[2])
        await self.service.audit(self.entry(9, "channel_delete", actor=self.guild.me.id))
        self.assertEqual(self.service.quarantine.apply.await_count, 1)
        self.assertIsNone(await self.service.attribute(self.guild, self.guild.owner_id, label, 702, "gen", "nuke-702"))
        self.service.update(self.guild.id, exempt_users=[5])
        self.assertIsNone(await self.service.attribute(self.guild, 5, label, 703, "gen", "nuke-703"))
        self.assertEqual(self.service.quarantine.apply.await_count, 1)

    async def test_channel_name_recovery_after_confirmed_quarantine(self):
        for mode, fetched_name, should_restore in (
            ("quarantine", "renamed", True),
            ("quarantine", "staff-fixed", False),
            ("alerts", "renamed", False),
        ):
            with self.subTest(mode=mode, fetched_name=fetched_name):
                self.service.update(self.guild.id, antinuke=mode, **preset_changes("harsh"))
                self.service.quarantine.apply = AsyncMock(return_value="Quarantined.")
                self.service.quarantine.active = lambda *args: None
                channel = NS(name=fetched_name, permissions_for=lambda member: discord.Permissions(manage_channels=True),
                             edit=AsyncMock())
                self.guild.fetch_channel = AsyncMock(return_value=channel)
                n = {"renamed": 6, "staff-fixed": 7}[fetched_name] + (mode == "alerts") * 2
                entry = self.entry(n, "channel_update", before=NS(name="original"), after=NS(name="renamed"))
                entry.user_id = n + 100

                async def quarantine(*args, **kwargs):
                    self.service.quarantine.active = lambda *args: {"status": "active"}
                    return "Quarantined."

                self.service.quarantine.apply.side_effect = quarantine
                await self.service.audit(entry)
                if should_restore:
                    channel.edit.assert_awaited_once()
                    self.assertEqual(channel.edit.await_args.kwargs["name"], "original")
                else:
                    channel.edit.assert_not_awaited()

    async def test_rename_restoration_rechecks_policy_after_fetch(self):
        self.service.update(self.guild.id, antinuke="quarantine", **preset_changes("harsh"))
        actor = 4
        channel = NS(name="renamed", permissions_for=lambda member: discord.Permissions(manage_channels=True),
                     edit=AsyncMock())

        async def fetch(channel_id):
            self.service.update(self.guild.id, exempt_users=[actor])
            return channel

        report = {"policy": self.service.policy(self.guild.id), "revision": 0,
                  "evidence": [(0, 1, "Channel/category renamed", 999, "renamed", ("original", "renamed"))]}
        self.guild.fetch_channel = AsyncMock(side_effect=fetch)
        await self.service.restore_channel_names(self.guild, actor, report)
        channel.edit.assert_not_awaited()

    async def test_old_config_does_not_count_new_actions(self):
        event = self.entry(1, "role_update", after=NS(name="Renamed"))
        self.assertIsNone(qualifying_action(event, self.service.config(self.guild.id)))
        self.assertEqual(qualifying_action(event, dict(self.service.config(self.guild.id), preset="light")), "Role renamed")

    async def test_classifier_distinguishes_risky_changes_and_benign_changes(self):
        cfg = dict(self.service.config(self.guild.id), preset="harsh", antinuke="quarantine",
                   alert_bots=True, alert_webhooks=True, contain_integrations=True)
        for n, (action, after) in enumerate([
            ("guild_update", [("icon", "new")]), ("channel_update", NS(name="new")),
            ("role_update", NS(permissions=discord.Permissions(manage_roles=True))),
            ("overwrite_update", NS(allow=discord.Permissions(view_channel=True))),
            ("webhook_create", None), ("webhook_update", None), ("webhook_delete", None),
            ("bot_add", None), ("kick", None), ("ban", None), ("channel_delete", None), ("role_delete", None),
        ]):
            with self.subTest(action=action):
                self.assertTrue(qualifying_action(self.entry(n, action, after=after), cfg))
        self.assertIsNone(qualifying_action(self.entry(56, "channel_update", after=NS(topic="new")), cfg))
        self.assertIsNone(qualifying_action(self.entry(57, "guild_update", after=[("afk_timeout", 300)]), cfg))

    async def test_mixed_actions_and_concurrent_followup_share_one_report(self):
        self.service.update(self.guild.id, antinuke="quarantine", alert_webhooks=True,
                            contain_integrations=True, **preset_changes("medium"))
        entered, finish = asyncio.Event(), asyncio.Event()

        async def apply(*args, **kwargs):
            entered.set()
            await finish.wait()
            return "Quarantined."

        self.service.quarantine.apply = AsyncMock(side_effect=apply)
        await self.service.audit(self.entry(1, "kick"))
        await self.service.audit(self.entry(2, "webhook_create"))
        threshold = asyncio.create_task(self.service.audit(self.entry(3, "role_update", after=NS(name="New"))))
        await asyncio.wait_for(entered.wait(), 1)
        next_event = self.entry(4, "ban")
        await self.service.audit(next_event)
        await self.service.audit(next_event)
        finish.set()
        await threshold
        await self.service.audit(self.entry(5, "role_delete"))
        self.service.quarantine.apply.assert_awaited_once()
        self.channel.send.assert_awaited_once()
        self.assertGreaterEqual(self.message.edit.await_count, 1)
        snapshots = self.ops.protection_incident.await_args_list
        self.assertEqual(len({call.args[1] for call in snapshots}), 1)
        self.assertEqual(snapshots[-1].args[3]["count"], 5)
        self.assertEqual(snapshots[-1].args[4], 91)

    async def test_integration_coverage_matrix_matches_panel_and_classifier(self):
        from itertools import product
        from security.protection_rules import integration_policy, integration_summary

        for preset, mode, hooks, bots, contain in product(
            ("custom", *PRESETS), ("off", "alerts", "quarantine"), (False, True), (False, True), (False, True)
        ):
            cfg = dict(self.service.config(self.guild.id), preset=preset, antinuke=mode,
                       alert_webhooks=hooks, alert_bots=bots, contain_integrations=contain)
            with self.subTest(preset=preset, mode=mode, hooks=hooks, bots=bots, contain=contain):
                lines = integration_summary(cfg).splitlines()
                for index, kind, enabled, events in (
                    (0, "webhooks", hooks, ("webhook_create", "webhook_update", "webhook_delete")),
                    (1, "bots", bots, ("bot_add",)),
                ):
                    expected = ("contain" if mode == "quarantine" and contain else "alerts") if enabled else "off"
                    self.assertEqual(integration_policy(cfg, kind), expected)
                    self.assertTrue(lines[index].endswith({
                        "off": "Off", "alerts": "Alerts only", "contain": "Counts toward quarantine",
                    }[expected]))
                    for event in events:
                        self.assertEqual(bool(qualifying_action(self.entry(1, event), cfg)), expected == "contain")

    async def test_webhook_audit_enforces_only_when_enabled_and_threshold_met(self):
        guild = self.guild
        self.service.quarantine.apply = AsyncMock(return_value="Quarantined.")
        self.service.update(guild.id, antinuke="quarantine", **preset_changes("medium"))
        await self.service.audit(self.entry(1, "webhook_create"))
        self.channel.send.assert_not_awaited()
        self.service.update(guild.id, alert_webhooks=True)
        await self.service.audit(self.entry(2, "webhook_create"))
        self.channel.send.assert_awaited_once()
        self.service.quarantine.apply.assert_not_awaited()
        self.service.update(guild.id, contain_integrations=True)
        event = self.entry(3, "webhook_create")
        await self.service.audit(event)
        await self.service.audit(event)
        await self.service.audit(self.entry(4, "webhook_update"))
        self.service.quarantine.apply.assert_not_awaited()
        await self.service.audit(self.entry(5, "webhook_delete"))
        self.service.quarantine.apply.assert_awaited_once()
        self.assertEqual(self.service.quarantine.apply.call_args.args[:2], (guild, 4))

    async def test_every_preset_alerts_exactly_at_its_threshold(self):
        for index, (preset, (threshold, _)) in enumerate(PRESETS.items()):
            self.channel.send.reset_mock()
            self.service.update(self.guild.id, antinuke="alerts", **preset_changes(preset))
            for n in range(threshold):
                await self.service.audit(self.entry(index*10+n, "kick", actor=4+index))
                self.assertEqual(self.channel.send.await_count, int(n == threshold - 1))

    async def test_alert_history_does_not_absorb_new_quarantine_policy(self):
        self.service.update(self.guild.id, antinuke="alerts", **preset_changes("harsh"))
        await self.service.audit(self.entry(1, "kick"))
        self.service.quarantine.apply = AsyncMock(return_value="Quarantined.")
        self.service.update(self.guild.id, antinuke="quarantine")
        await self.service.audit(self.entry(2, "kick"))
        self.service.quarantine.apply.assert_awaited_once()
        self.assertEqual(self.channel.send.await_count, 2)

    async def test_policy_change_invalidates_inflight_quarantine_decision(self):
        self.service.update(self.guild.id, antinuke="quarantine", **preset_changes("harsh"))
        entered, finish = asyncio.Event(), asyncio.Event()

        async def apply(*args, still_authorized):
            entered.set()
            await finish.wait()
            self.assertFalse(still_authorized())
            return "Protection settings changed."

        self.service.quarantine.apply = AsyncMock(side_effect=apply)
        task = asyncio.create_task(self.service.audit(self.entry(1, "kick")))
        await asyncio.wait_for(entered.wait(), 1)
        self.service.update(self.guild.id, exempt_users=[4])
        finish.set()
        await task
        self.assertIn("Containment in progress", self.channel.send.call_args.kwargs["view"].embed.description)
        self.assertIn("settings changed", self.message.edit.call_args.kwargs["view"].embed.description)

    async def test_retry_database_and_discord_independently(self):
        self.service.update(self.guild.id, antinuke="alerts", **preset_changes("harsh"))
        self.ops.protection_incident.side_effect = [sqlite3.OperationalError("busy"), ("saved", 2)]
        await self.service.audit(self.entry(1, "kick"))
        self.channel.send.assert_awaited_once()
        self.assertEqual(self.ops.protection_incident.await_count, 2)
        self.assertEqual(self.ops.protection_incident.call_args.args[3]["alert_delivery"], "delivered")

    async def test_failed_discord_delivery_is_recorded_even_after_retries(self):
        self.service.update(self.guild.id, antinuke="alerts", **preset_changes("harsh"))
        self.channel.send.side_effect = discord.Forbidden(NS(status=403, reason="denied"), "denied")
        await self.service.audit(self.entry(1, "kick"))
        self.assertEqual(self.channel.send.await_count, 3)
        self.ops.protection_incident.assert_awaited_once()
        self.assertEqual(self.ops.protection_incident.call_args.args[3]["alert_delivery"], "permission_denied")

    async def test_watchers_work_with_presets_and_targetless_voice(self):
        self.service.update(self.guild.id, antinuke="alerts", **preset_changes("harsh"),
                            alert_server_changes=True, alert_escalation=True, alert_longwindow=True)
        guild_event = self.entry(1, "guild_update", after=[("name", "Changed")])
        await self.service.audit(guild_event)
        self.assertIn("Server settings changed", str(self.channel.send.call_args.kwargs["view"].embed.to_dict()))
        escalation = self.entry(2, "role_update", after=NS(permissions=discord.Permissions(manage_roles=True)))
        await self.service.audit(escalation)
        self.assertIn("Privileged permissions granted", str(self.message.edit.call_args.kwargs["view"].embed.to_dict()))
        for n in range(3, 15):
            await self.service.audit(self.entry(n, "kick"))
        self.assertEqual(len(self.service.long_windows[(self.guild.id, 4)]), 12)
        self.assertIn("Sustained moderation activity", str(self.message.edit.call_args.kwargs["view"].embed.to_dict()))
        voice = self.entry(15, "member_move")
        voice.target, voice.extra = None, NS(count=9)
        await self.service.audit(voice)
        self.assertIn("voice moderation", self.channel.send.call_args.kwargs["view"].embed.title)

    async def test_incident_module_switch_and_retention(self):
        with tempfile.TemporaryDirectory() as directory:
            ops = Operations(NS(), Path(directory))
            await ops.store.start()
            reference = "test"
            self.assertEqual(await ops.protection_incident(self.guild, reference, 4, {"count": 1}), ("disabled", None))
            ops.store.settings[self.guild.id] = {"incidents": {"enabled": True}, "retention": 7}
            status, incident_id = await ops.protection_incident(self.guild, reference, 4, {"count": 1})
            self.assertEqual(status, "saved")
            self.assertEqual(await ops.protection_incident(self.guild, reference, 4, {"count": 2}), ("saved", incident_id))
            values = await ops.store.read(lambda db: db.execute(
                "SELECT id, expires-created, json_extract(value, '$.count') FROM ops_records"
            ).fetchall())
            self.assertEqual(values, [(incident_id, 7 * 86400, 2)])
            ops.store.settings[self.guild.id]["incidents"]["enabled"] = False
            self.assertEqual(await ops.protection_incident(self.guild, reference, 4, {"count": 3}, incident_id),
                             ("disabled", incident_id))
            ops.store.settings[self.guild.id]["incidents"]["enabled"] = True
            self.assertEqual(await ops.protection_incident(self.guild, "wrong", 4, {}, incident_id),
                             ("missing", incident_id))
            await ops.store.write(lambda db: db.execute("UPDATE ops_records SET expires=1 WHERE id=?", (incident_id,)))
            self.assertEqual(await ops.protection_incident(self.guild, reference, 4, {}, incident_id),
                             ("expired", incident_id))

    async def test_evidence_arriving_on_last_retry_is_published_in_a_new_revision(self):
        self.service.update(self.guild.id, antinuke="alerts", **preset_changes("harsh"))
        attempts = 0

        async def send(**kwargs):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise OSError("Discord temporarily unavailable")
            await self.service.audit(self.entry(2, "ban"))
            return self.message

        self.channel.send.side_effect = send
        await self.service.audit(self.entry(1, "kick"))
        self.assertEqual(attempts, 3)
        self.message.edit.assert_awaited_once()
        snapshots = [call.args[3] for call in self.ops.protection_incident.call_args_list]
        for snapshot in snapshots:
            self.assertEqual(snapshot["count"], len(snapshot["evidence"]))
            self.assertEqual(snapshot["count"], sum(snapshot["actions"].values()))
        self.assertEqual(snapshots[-1]["actions"], {"kick": 1, "ban": 1})
        self.assertEqual(snapshots[-1]["alert_delivered_revision"], snapshots[-1]["revision"])

    async def test_initial_report_and_containment_can_progress_independently(self):
        self.service.update(self.guild.id, antinuke="quarantine", **preset_changes("harsh"))
        sending, finish_send, contained = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def send(**kwargs):
            self.assertIn("Containment in progress", kwargs["view"].embed.description)
            sending.set()
            await finish_send.wait()
            return self.message

        async def apply(*args, **kwargs):
            await sending.wait()
            contained.set()
            return "Quarantine finished."

        self.channel.send.side_effect = send
        self.service.quarantine.apply = AsyncMock(side_effect=apply)
        task = asyncio.create_task(self.service.audit(self.entry(1, "kick")))
        try:
            await asyncio.wait_for(contained.wait(), 1)
            self.assertFalse(task.done())
        finally:
            finish_send.set()
        await task
        self.assertIn("Quarantine finished.", self.message.edit.call_args.kwargs["view"].embed.description)


class DeletedChannelTests(ProtectionCase):
    def setUp(self):
        super().setUp()
        self.service.update(100, antinuke="quarantine", **preset_changes("harsh"))
        self.nuker = self.guild.members[1]

    async def delete(self, number):
        await self.service.audit(NS(id=number, action=discord.AuditLogAction.channel_delete, guild=self.guild, user_id=1,
                                    target=NS(id=900 + number, name="gen"), created_at=discord.utils.utcnow(),
                                    before=NS(), after=NS()))

    def status(self):
        return (self.service.quarantine.active(100, 1) or {}).get("status")

    async def test_a_changed_quarantine_category_never_stops_a_quarantine(self):
        category = self.guild.channel("Quarantine", category=True, overwrites={
            self.guild.default_role: discord.PermissionOverwrite(view_channel=True)})
        self.service.quarantine.state.mutate(100, lambda data: {**(data or {}), "category_id": category.id})
        await self.delete(1)
        self.assertEqual(self.status(), "active")
        self.assertFalse(self.nuker.guild_permissions.administrator)
        room = self.guild.get_channel(self.service.quarantine.active(100, 1)["room_id"])
        self.assertIs(room.overwrites[self.guild.default_role].view_channel, False)

    async def test_the_incident_card_mentions_people_and_never_shows_raw_ids(self):
        await self.delete(1)
        await asyncio.sleep(0.1)
        shown = next(call.kwargs["view"].embed for call in reversed(self.channel.send.await_args_list)
                     if "Anti-nuke incident" in (call.kwargs["view"].embed.title or ""))
        self.assertIn("<@1>", shown.description)
        self.assertNotIn("`1`", shown.description)
        fields = {field.name: field.value for field in shown.fields}
        self.assertNotIn("Incident", fields)
        self.assertEqual(fields["Affected"], "**gen**")

    async def test_a_failed_quarantine_is_tried_again_on_the_next_deletion(self):
        real, attempts = self.service.quarantine.apply, []

        async def apply(*args, **kwargs):
            attempts.append(args)
            if len(attempts) == 1:
                raise OSError("busy")
            return await real(*args, **kwargs)

        self.service.quarantine.apply = apply
        await self.delete(1)
        self.assertIsNone(self.status())
        await self.delete(2)
        self.assertEqual((len(attempts), self.status()), (2, "active"))

    async def test_roles_handed_back_without_a_release_are_taken_again(self):
        await self.delete(1)
        saved = self.service.quarantine.active(100, 1)["roles"]
        self.service.reports.clear()
        await self.nuker.edit(roles=[*self.nuker.roles[1:], self.guild.admin], reason="by hand")
        self.assertTrue(self.nuker.guild_permissions.administrator)
        await self.delete(2)
        self.assertFalse(self.nuker.guild_permissions.administrator)
        self.assertLessEqual(set(saved), set(self.service.quarantine.active(100, 1)["roles"]))


class TrustedBotTests(ProtectionCase):
    def setUp(self):
        super().setUp()
        self.helper, _ = self.added_bot()
        found = self.guild.members
        self.guild.get_member = found.get
        self.guild.members = list(found.values())
        self.owner = found[99]
        self.ctx.author, self.ctx.clean_prefix, self.bot.protection = self.owner, ".", self.service

    async def test_only_bots_are_listed_and_choosing_one_trusts_it(self):
        view = TrustBots(self.ctx, self.service)
        menu = view.children[0]
        self.assertEqual([option.value for option in menu.options], ["7"])
        self.assertIn("<@7> · Administrator", view.embed().description)
        click = NS(user=self.owner, response=AsyncMock(), edit_original_response=AsyncMock())
        await view.save(click, {7}, {7})
        self.assertTrue(self.service.exempt(self.guild, 7))
        self.assertTrue(view.children[0].options[0].default)
        await view.save(click, {7}, set())
        self.assertFalse(self.service.exempt(self.guild, 7))
        self.assertIn("stopped trusting 1", click.edit_original_response.await_args.kwargs["embed"].footer.text)
        view.stop()

    async def test_nobody_but_the_owner_can_open_or_save_it(self):
        view = TrustBots(self.ctx, self.service)
        administrator = self.guild.get_member(1)
        with self.assertRaises(discord.ext.commands.CommandError):
            await view.save(NS(user=administrator, response=AsyncMock()), {7}, {7})
        self.assertFalse(self.service.exempt(self.guild, 7))
        self.ctx.author = administrator
        with self.assertRaises(discord.ext.commands.CommandError):
            await trust_bots.callback(self.ctx)
        view.stop()
