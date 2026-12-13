import asyncio
import tempfile
import unittest
import sqlite3
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

import bot as app
from lastfm.artwork import ArtworkColours, cover_variants
from security.operations import Operations
from security.security_features import ACTIONS, PRESETS, Protection, preset_changes, qualifying_action
from tests.test_artwork import png
from tests.test_protection import Guild


class UserInstallTests(unittest.IsolatedAsyncioTestCase):
    async def test_fm_commands_publish_both_install_types_in_all_contexts(self):
        for name in ("fm", "fmlogin"):
            command = app.bot.get_command(name)
            payload = command.app_command.to_dict(app.bot.tree)
            self.assertEqual(set(payload["integration_types"]), {0, 1})
            self.assertEqual(set(payload["contexts"]), {0, 1, 2})
            self.assertEqual(command._buckets.get_bucket(NS(author=NS(id=1))).rate, 3 if name == "fm" else 1)

    async def test_slash_link_guidance_is_private(self):
        ctx = NS(author=NS(id=987), interaction=NS(), clean_prefix="?", send=AsyncMock())
        with patch.object(app, "user_data", {}):
            await app.send_fm(ctx)
        ctx.send.assert_awaited_once_with("Use `/fmlogin` to link your Last.fm account.", ephemeral=True)

    async def test_fm_selects_visibility_in_the_real_discord_callback_payload(self):
        from discord.interactions import async_context

        for linked, guild_install, external_apps, expected_type, flags in (
            (False, True, True, 4, 64),
            (True, False, False, 5, 64),
            (True, False, True, 5, 0),
            (True, True, False, 5, 64),
            (True, True, True, 5, 0),
        ):
            adapter = NS(create_interaction_response=AsyncMock(return_value={}))
            request = NS(
                type=discord.InteractionType.application_command, guild_id=12, id=11, token="synthetic",
                _session=None, _state=NS(http=NS(proxy=None, proxy_auth=None), allowed_mentions=None),
                is_guild_integration=lambda: guild_install, permissions=discord.Permissions(use_external_apps=external_apps),
            )
            request.response = discord.InteractionResponse(request)
            async def send(content, **kwargs):
                if not request.response.is_done():
                    await request.response.send_message(content, **kwargs)
            ctx = NS(author=NS(id=987), interaction=request, clean_prefix="?", send=send)
            token = async_context.set(adapter)
            try:
                users = {"987": {"verified": True, "lastfm_username": "fixture"}} if linked else {}
                with patch.object(app, "user_data", users), patch.object(app, "currentfm", AsyncMock(return_value=None)), \
                     patch("discord.interactions.InteractionCallbackResponse"):
                    await app.send_fm(ctx)
            finally:
                async_context.reset(token)
            payload = adapter.create_interaction_response.call_args.kwargs["params"].payload
            self.assertEqual(payload["type"], expected_type)
            self.assertEqual((payload.get("data") or {}).get("flags", 0), flags)

    def test_default_channel_deny_overrides_effective_allow_for_fm(self):
        # Restored from production 2026.12.05.2 (lost in 2026.12.06.1).
        guild = NS(default_role=object())
        channel = NS(overwrites_for=lambda role: discord.PermissionOverwrite(use_external_apps=False))
        interaction = NS(guild_id=1, channel=channel, permissions=discord.Permissions(use_external_apps=True))
        self.assertTrue(app.fm_reply_is_private(NS(guild=guild), interaction))
        interaction.guild_id = None
        self.assertFalse(app.fm_reply_is_private(NS(guild=guild), interaction))

    async def test_artwork_uses_measured_resolution_and_rejects_corrupt_original(self):
        source = "https://lastfm.freetls.fastly.net/i/u/300x300/" + "a" * 32 + ".png"
        original, larger = cover_variants(source)
        data = {original: b"corrupt", larger: png((0, 0, 0, 255), (770, 770)),
                source: png((0, 0, 0, 255), (300, 300))}
        with patch("lastfm.artwork.download_artwork", AsyncMock(side_effect=data.get)) as download:
            artwork = ArtworkColours()
            self.assertEqual(await artwork.best([source]), (larger, 770))
            self.assertEqual(await artwork.best([source]), (larger, 770))
            self.assertEqual(download.await_count, 3)
        self.assertEqual(cover_variants(source + "?url=other"), ())

    async def test_simultaneous_size_palette_and_bytes_share_one_decode(self):
        import lastfm.artwork as artwork_module

        url = "https://lastfm.freetls.fastly.net/i/u/cover.png"
        data = png((15, 30, 45, 255), (32, 32))
        with patch.object(artwork_module, "download_artwork", AsyncMock(return_value=data)) as fetch, \
             patch.object(artwork_module, "inspect_artwork", wraps=artwork_module.inspect_artwork) as decode:
            artwork = ArtworkColours()
            self.assertEqual(await asyncio.gather(artwork.download(url), artwork.resolution(url), artwork.get(url)),
                             [data, 32, 0x0F1E2D])
        self.assertEqual(fetch.await_count, 1)
        self.assertEqual(decode.call_count, 1)

    async def test_best_returns_available_cover_when_another_candidate_stalls(self):
        artwork = ArtworkColours()
        host = "https://lastfm.freetls.fastly.net/i/u/"

        async def size(url):
            if url.endswith("slow.png"):
                await asyncio.Event().wait()
            return 300

        with patch.object(artwork, "resolution", side_effect=size):
            self.assertEqual(await artwork.best([host + "slow.png", host + "good.png"], timeout=0.02),
                             (host + "good.png", 300))

    async def test_four_concurrent_cold_fm_calls_keep_their_advertised_covers(self):
        from lastfm.lastfm_features import LastFmFeatures

        covers = [f"https://lastfm.freetls.fastly.net/i/u/300x300/{i:032x}.png" for i in range(4)]
        real_covers = set(covers)
        data = png((15, 30, 45, 255), (300, 300))
        started, active, peak, queued = [], 0, 0, 0
        secondaries_started = asyncio.Event()
        finish_secondaries = asyncio.Event()

        async def fetch(url):
            nonlocal active, peak, queued
            started.append(url)
            queued = max(queued, len(service.artwork_colours.inflight))
            active += 1
            peak = max(peak, active)
            try:
                if url in real_covers:
                    await asyncio.sleep(0.05)
                    return data
                secondaries_started.set()
                await finish_secondaries.wait()
            finally:
                active -= 1

        with tempfile.TemporaryDirectory() as directory:
            service = LastFmFeatures(None, Path(directory), NS(), AsyncMock(), dict, None)
            tracks = [dict(song="Song", artist="Artist", album="Album", cover=url,
                           covers=[url, url.replace("300x300", "174s"), url.replace("300x300", "64s")])
                      for url in covers]
            with patch("lastfm.artwork.download_artwork", side_effect=fetch):
                requests = asyncio.gather(*(service.track_colour(i + 1, item) for i, item in enumerate(tracks)))
                try:
                    await asyncio.wait_for(secondaries_started.wait(), 1)
                    self.assertEqual(set(started[:4]), real_covers)
                    self.assertEqual(await asyncio.wait_for(requests, 3.5), [0x0F1E2D] * 4)
                    self.assertEqual([item["cover"] for item in tracks], covers)
                    self.assertEqual(peak, 4)
                    self.assertLessEqual(queued, 16)
                    self.assertEqual(len(service.artwork_colours.inflight), 16)
                finally:
                    finish_secondaries.set()
                    await asyncio.gather(*service.artwork_colours.inflight.values())


class PresetTests(unittest.IsolatedAsyncioTestCase):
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
        # Off by default: nothing is counted.
        self.assertIsNone(await self.service.attribute(self.guild, 4, label, 700, "gen", "nuke-700"))
        self.service.update(self.guild.id, antinuke="quarantine", **preset_changes("harsh"))
        report = await self.service.attribute(self.guild, 4, label, 701, "gen", "nuke-701")
        self.assertIsNotNone(report)
        self.assertEqual(self.service.quarantine.apply.await_args.args[1], 4)
        self.assertIn("audit entry nuke-701", self.service.quarantine.apply.await_args.args[2])
        # Discord's own entry for the same deletion names Actualic, which stays exempt.
        await self.service.audit(self.entry(9, "channel_delete", actor=self.guild.me.id))
        self.assertEqual(self.service.quarantine.apply.await_count, 1)
        # The owner and exempt members can still use ?nuke.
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
        from security.security_features import integration_policy, integration_summary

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

    async def test_all_preset_thresholds(self):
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
        self.assertIn("Containment in progress", self.channel.send.call_args.kwargs["embed"].description)
        self.assertIn("settings changed", self.message.edit.call_args.kwargs["embed"].description)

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
        self.assertIn("Server settings changed", str(self.channel.send.call_args.kwargs["embed"].to_dict()))
        escalation = self.entry(2, "role_update", after=NS(permissions=discord.Permissions(manage_roles=True)))
        await self.service.audit(escalation)
        self.assertIn("Privileged permissions granted", str(self.message.edit.call_args.kwargs["embed"].to_dict()))
        for n in range(3, 15):
            await self.service.audit(self.entry(n, "kick"))
        self.assertEqual(len(self.service.long_windows[(self.guild.id, 4)]), 12)
        self.assertIn("Sustained moderation activity", str(self.message.edit.call_args.kwargs["embed"].to_dict()))
        voice = self.entry(15, "member_move")
        voice.target, voice.extra = None, NS(count=9)
        await self.service.audit(voice)
        self.assertIn("voice moderation", self.channel.send.call_args.kwargs["embed"].title)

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
            self.assertIn("Containment in progress", kwargs["embed"].description)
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
        self.assertIn("Quarantine finished.", self.message.edit.call_args.kwargs["embed"].description)
