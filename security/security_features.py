from core.paths import RUNTIME
import asyncio
import copy
import hashlib
import logging
import sqlite3
import time
from threading import RLock
from uuid import uuid4
from collections import Counter, OrderedDict, deque
import discord
from discord.ext import commands
from core.command_input import duration_label, require_server_owner
from core.command_ui import safe
from core.command_ui import UsageError
from core.command_ui import Report, card, field
from core.permissions import has_permission
from security.protection_common import StateFile, administrator
from security.quarantine_features import QuarantineManager
from security.protection_rules import (
    ACTIONS,
    INTEGRATION_EVENTS,
    PRESETS,
    ACTION_COVERAGE,
    OVERWRITE_ACTIONS,
    VOICE_ACTIONS,
    POLICY_FIELDS,
    GUARDED_ACTIONS,
    CONTAINMENT_ERRORS,
    preset_changes,
    DEFAULTS,
    alert_embed,
    mention,
    webhook_line,
    is_timeout_entry,
    gained_permissions,
    overwrite_grants,
    overwrite_alert_text,
    integration_policy,
    integration_summary,
    qualifying_action,
)
from security.quarantine_records import EnableQuarantineView

LOG = logging.getLogger(__name__)


class Protection:
    def __init__(self, bot, root, legacy=None):
        self.bot = bot
        self.state = StateFile(root / "protection_settings.json")
        self.legacy_store = StateFile(root / "anti_nuke_config.json") if legacy is None else None
        self.legacy = legacy if legacy is not None else lambda: self.legacy_store.data
        self.exemption_lock = RLock()
        if self.legacy_store is not None:
            for guild_id, state in self.state.data.items():
                self.retire_legacy_exemptions(guild_id, {
                    kind: set(state.get(f"revoked_legacy_exempt_{kind}", ()))
                    for kind in ("users", "roles")
                })
        self.quarantine = QuarantineManager(bot, root, self)
        (
            self.audit_seen,
            self.bursts,
            self.repeats,
            self.alert_times,
            self.deleted,
            self.raids,
        ) = (OrderedDict() for _ in range(6))
        self.started = discord.utils.utcnow()
        self.inflight = set()
        self.spam_alerts = OrderedDict()
        self.watch_seen = OrderedDict()
        self.long_windows = OrderedDict()
        self.voice_windows = OrderedDict()
        self.reports = OrderedDict()
        self.burst_policy = OrderedDict()
        self.policy_generations = OrderedDict()

    def config(self, guild_id):
        return dict(DEFAULTS, **self.state.data.get(str(guild_id), {}))

    def update(self, guild_id, **changes):
        self.state.patch(guild_id, changes)
        self.reset_bursts(guild_id, changes)

    async def change(self, guild_id, changes):
        applied = {}

        def commit(current):
            new = changes(dict(DEFAULTS, **(current or {}))) if callable(changes) else changes
            applied.update(copy.deepcopy(new))
            return dict(current or {}, **applied) if applied else current

        await asyncio.to_thread(self.state.mutate, guild_id, commit)
        self.reset_bursts(guild_id, applied)

    async def apply_setup(self, guild_id, reviewed, changes, *, expected_roles=None):
        def commit(current):
            current = current or {}
            reviewed_keys = {"alert_channel", "antinuke", "automod", "raid_mode", "recovery", "exempt_roles", "preset", "threshold", "window"}
            if any(current.get(key, DEFAULTS[key]) != reviewed[key] for key in reviewed_keys):
                raise UsageError("These settings changed. Reopen guided setup to review the latest settings.")
            if expected_roles is not None and self.exemption_ids(guild_id, "roles", current) != expected_roles:
                raise UsageError("Exemptions changed. Reopen guided setup to review them.")
            return dict(current, **changes)

        def save():
            with self.exemption_lock:
                self.state.mutate(guild_id, commit)

        await asyncio.to_thread(save)
        self.reset_bursts(guild_id, changes)

    def reset_bursts(self, guild_id, changes):
        if set(POLICY_FIELDS).intersection(changes):
            self.bounded(self.policy_generations, guild_id, object())
            for mapping in (self.bursts, self.burst_policy, self.reports):
                for key in list(mapping):
                    if key[0] == guild_id:
                        mapping.pop(key, None)

    def policy(self, guild_id):
        cfg = self.config(guild_id)
        return self.policy_generations.get(guild_id), copy.deepcopy((
            tuple(cfg.get(key) for key in POLICY_FIELDS),
            self.legacy().get(str(guild_id), {}),
        ))

    def exemption_ids(self, guild_id, kind, cfg=None):
        if cfg is None:
            cfg = self.config(guild_id)
        legacy = self.legacy().get(str(guild_id), {})
        return set(cfg.get(f"exempt_{kind}", ())) | (
            set(legacy.get(f"whitelisted_{kind}", ()))
            - set(cfg.get(f"revoked_legacy_exempt_{kind}", ()))
        )

    def retire_legacy_exemptions(self, guild_id, removals):
        previous = self.legacy().get(str(guild_id), {})
        if self.legacy_store is None or not any(
            ids.intersection(previous.get(f"whitelisted_{kind}", ())) for kind, ids in removals.items()
        ):
            return

        def remove(current):
            if current is None:
                return None
            for kind, ids in removals.items():
                key = f"whitelisted_{kind}"
                if ids and key in current:
                    current[key] = [uid for uid in current[key] if uid not in ids]
            return current

        self.legacy_store.mutate(guild_id, remove)

    async def change_exemption(self, guild, actor, action, target):
        require_server_owner(guild, actor)
        action = action.casefold()
        if action not in {"add", "remove"}:
            raise UsageError("Choose add or remove.")
        if target.guild.id != guild.id or (action == "add" and target == guild.default_role):
            raise UsageError("Choose a member or a specific role in this server.")
        kind = "roles" if isinstance(target, discord.Role) else "users"
        key, revoked_key = f"exempt_{kind}", f"revoked_legacy_exempt_{kind}"

        def change(previous):
            state = previous or {}
            values = set(state.get(key, ()))
            revoked = set(state.get(revoked_key, ()))
            legacy = self.legacy().get(str(guild.id), {}).get(f"whitelisted_{kind}", ())
            if action == "add":
                values.add(target.id)
                revoked.discard(target.id)
            else:
                values.discard(target.id)
                if target.id in legacy:
                    revoked.add(target.id)
            return dict(state, **{key: sorted(values), revoked_key: sorted(revoked)})

        def save():
            with self.exemption_lock:
                if action == "remove":
                    self.retire_legacy_exemptions(guild.id, {kind: {target.id}})
                self.state.mutate(guild.id, change)

        await asyncio.to_thread(save)
        self.reset_bursts(guild.id, {key, revoked_key})
        LOG.info("Protection exemption changed guild=%s actor=%s target=%s type=%s action=%s",
                 guild.id, actor.id, target.id, kind, action)

    def exempt(self, guild, user_id, member=None):
        if user_id in (guild.owner_id, self.bot.user.id if self.bot.user else None):
            return True
        if user_id in self.exemption_ids(guild.id, "users"):
            return True
        member = member or guild.get_member(user_id)
        roles = self.exemption_ids(guild.id, "roles")
        return member is not None and any(r.id in roles for r in member.roles)

    @staticmethod
    def bounded(mapping, key, value, limit=4096):
        mapping[key] = value
        mapping.move_to_end(key)
        while len(mapping) > limit:
            mapping.popitem(last=False)

    async def alert(self, guild, title, description, *, key, incident_context=None):
        now = time.monotonic()
        if isinstance(key, tuple) and key[0] == "spam":
            recent = deque(
                t for t in self.spam_alerts.get(guild.id, ()) if now - t < 30
            )
            if len(recent) >= 5:
                return
            recent.append(now)
            self.bounded(self.spam_alerts, guild.id, recent, limit=512)
        if now - self.alert_times.get((guild.id, key), -1000) < 30:
            return
        self.bounded(self.alert_times, (guild.id, key), now)
        if getattr(self.bot, "community_log", None):
            try:
                await self.bot.community_log(guild, "protection", title)
            except discord.HTTPException:
                pass
        ops = getattr(self.bot, "staff_ops", None)
        if ops:
            detail = incident_context or {}
            await ops.incident(
                guild,
                title,
                actor=detail.get("actor"),
                subject=detail.get("target"),
                context=detail,
            )
        channel = guild.get_channel(self.config(guild.id)["alert_channel"] or 0)
        if channel is None:
            print(
                f"Protection alert unavailable for guild {guild.id}: no configured channel"
            )
            return
        try:
            self.check_alert_permissions(guild, channel)
        except UsageError:
            return
        try:
            await channel.send(
                view=Report(alert_embed(title, description, incident_context, guild)),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            print(f"Protection alert delivery failed for guild {guild.id}")

    def staff_channel(self, guild):
        channel = guild.get_channel(self.config(guild.id)["alert_channel"] or 0)
        try:
            if channel is not None:
                self.check_alert_permissions(guild, channel)
        except UsageError:
            return None
        return channel

    async def watch_server(self, entry, cfg, now, notify):
        guild, action, actor = entry.guild, entry.action, entry.user_id
        if not cfg.get("alert_server_changes") or actor is None or self.exempt(guild, actor):
            return False
        if action == discord.AuditLogAction.guild_update:
            fields = ("name", "icon", "banner", "splash", "verification_level", "explicit_content_filter",
                      "mfa_level", "default_notifications", "afk_channel", "afk_timeout",
                      "system_channel", "rules_channel", "public_updates_channel", "vanity_url_code")
            changed = [label.replace("_", " ") for label in fields if label in dict(entry.after)]
            if changed:
                await notify(guild, "Server settings changed", "Changed: " + ", ".join(changed),
                                 key=("guild_settings", actor), incident_context={"actor": actor,
                                 "action": action.name, "audit_entry": str(entry.id), "fields": changed})
            return True
        if action in VOICE_ACTIONS:
            count = getattr(getattr(entry, "extra", None), "count", None)
            if type(count) is not int or count < 1:
                return True
            key = guild.id, actor
            cutoff = now.timestamp() - 60
            times = deque((row for row in self.voice_windows.get(key, ()) if row[0] >= cutoff), maxlen=30)
            times.append((now.timestamp(), min(count, 100)))
            self.bounded(self.voice_windows, key, times)
            total = sum(number for _, number in times)
            if total >= 8:
                await notify(guild, "Unusual voice moderation activity",
                                 f"Discord recorded {total} member moves or disconnects in the past minute.",
                                 key=("voice_watch", actor), incident_context={"actor": actor,
                                 "action": action.name, "audit_entry": str(entry.id), "count": total})
            return True
        return False

    async def watch_activity(self, entry, cfg, notify):
        now = discord.utils.utcnow()
        guild, action = entry.guild, entry.action
        evidence_key = guild.id, entry.id
        if (evidence_key in self.watch_seen or entry.created_at < self.started
                or not -5 <= (now - entry.created_at).total_seconds() <= 30):
            return
        self.bounded(self.watch_seen, evidence_key, now.timestamp())
        if await self.watch_server(entry, cfg, now, notify):
            return
        actor = entry.user_id
        target = getattr(entry.target, "id", None)
        if actor is None or target is None:
            return
        if cfg.get("alert_escalation") and action in {
            discord.AuditLogAction.role_create, discord.AuditLogAction.role_update,
            discord.AuditLogAction.member_role_update,
        }:
            gained = gained_permissions(entry)
            if gained and not self.exempt(guild, actor):
                await notify(guild, "Privileged permissions granted", ", ".join(gained),
                                 key=("escalation", target), incident_context={"actor": actor,
                                 "target": target, "action": action.name, "audit_entry": str(entry.id)})
            return
        if cfg.get("alert_overwrites") and action in OVERWRITE_ACTIONS:
            granted = overwrite_grants(entry)
            if granted and not self.exempt(guild, actor):
                subject = getattr(getattr(entry, "extra", None), "id", None)
                await notify(guild, "Channel permissions granted", overwrite_alert_text(entry, granted),
                                 key=("overwrite", target, subject), incident_context={"actor": actor,
                                 "target": target, "action": action.name, "audit_entry": str(entry.id)})
            return
        if not cfg.get("alert_longwindow") or (
            action not in ACTIONS and not is_timeout_entry(entry)
        ):
            return
        bot_id = getattr(self.bot.user, "id", None)
        if actor == bot_id:
            from community.events import moderation_source

            try:
                case, _ = await asyncio.to_thread(moderation_source, entry, RUNTIME)
            except (OSError, ValueError, RuntimeError):
                return
            actor = case.get("moderator_id") if case else None
            if type(actor) is not int:
                return
        if self.exempt(guild, actor):
            return
        key = (guild.id, actor)
        cutoff = now.timestamp() - 3600
        times = deque((value for value in self.long_windows.get(key, ()) if value >= cutoff), maxlen=60)
        times.append(now.timestamp())
        self.bounded(self.long_windows, key, times)
        if len(times) >= 12:
            await notify(guild, "Sustained moderation activity",
                             "At least 12 qualifying actions in one hour. Review the actor’s recent actions.",
                             key=("long-audit", actor), incident_context={"actor": actor, "target": target,
                             "action": action.name, "audit_entry": str(entry.id), "count": len(times)})

    async def audit(self, entry):
        guild = entry.guild
        cfg = self.config(guild.id)
        actor = entry.user_id
        target = getattr(entry.target, "id", None)
        now = discord.utils.utcnow()
        stamp = entry.created_at.timestamp()
        if (type(actor) is not int or actor <= 0 or entry.created_at < self.started
                or not -5 <= (now - entry.created_at).total_seconds() <= 30):
            return
        notices = []

        async def collect(guild, title, description, **kwargs):
            notices.append((title, description, kwargs))

        if any(cfg.get(key) for key in ("alert_escalation", "alert_overwrites", "alert_longwindow",
                                        "alert_server_changes")):
            try:
                await self.watch_activity(entry, cfg, collect)
            except (OSError, RuntimeError, sqlite3.Error, discord.HTTPException):
                LOG.warning("Could not process a protection watcher event.")
        report = await self.enforce_audit(entry, now, stamp, actor, target, notices)
        if report is None:
            for title, description, kwargs in notices:
                await self.alert(guild, title, description, **kwargs)

    async def enforce_audit(self, entry, now, stamp, actor, target, notices):
        guild, action = entry.guild, entry.action
        cfg = self.config(guild.id)
        if not isinstance(target, int) or target <= 0:
            return
        if action in GUARDED_ACTIONS and cfg.get("guard_integrations") and not self.exempt(guild, actor):
            evidence_key = (guild.id, "guard", entry.id)
            if evidence_key not in self.audit_seen:
                self.bounded(self.audit_seen, evidence_key, time.monotonic())
                await self.guard_integration(guild, action, actor, target)
            return
        label = qualifying_action(entry, cfg) if cfg["antinuke"] != "off" else None
        if label is None or self.exempt(guild, actor):
            integration = INTEGRATION_EVENTS.get(action)
            if not integration or self.exempt(guild, actor):
                return
            setting, title = integration
            evidence_key = (guild.id, entry.id)
            if integration_policy(cfg, setting) == "off" or evidence_key in self.audit_seen:
                return
            self.bounded(self.audit_seen, evidence_key, time.monotonic())
            await self.alert(
                guild, title, f"<@{actor}> added <@{target}>." if setting == "bots" else webhook_line(entry, actor),
                key=(setting, target), incident_context={"actor": actor, "target": target},
            )
            return
        rename = None
        if action == discord.AuditLogAction.channel_update:
            old = getattr(getattr(entry, "before", None), "name", None)
            new = getattr(getattr(entry, "after", None), "name", None)
            if isinstance(old, str) and isinstance(new, str) and old and new and old != new:
                rename = old, new
        return await self.count_action(guild, actor, label, target, getattr(entry.target, "name", None),
                                       entry.id, stamp, now, notices, rename=rename)

    async def guard_integration(self, guild, action, actor, target):
        policy = self.policy(guild.id)
        still_authorized = lambda: self.policy(guild.id) == policy  # noqa: E731
        is_bot = action == discord.AuditLogAction.bot_add
        steps = [await (self.contain_bot(guild, target, still_authorized) if is_bot
                        else self.remove_webhook(guild, target))]
        if self.config(guild.id)["antinuke"] == "quarantine":
            what = "a bot" if is_bot else "a webhook"
            try:
                result = await self.quarantine.apply(
                    guild, actor, f"Added {what} (ID {target}) while the integration guard is on.",
                    still_authorized=still_authorized,
                )
            except CONTAINMENT_ERRORS as error:
                detail = str(error) if isinstance(error, commands.CommandError) else type(error).__name__
                result = f"Couldn't quarantine them ({detail})."
            steps.append(f"**Who added it:** {result}")
        else:
            steps.append("**Who added it:** not quarantined, because anti-nuke isn't set to quarantine.")
        await self.alert(
            guild, "Unapproved bot contained" if is_bot else "Unapproved webhook removed",
            f"<@{actor}> added {f'<@{target}>' if is_bot else 'a webhook'}.\n\n" + "\n".join(steps),
            key=("guard", target), incident_context={"actor": actor, "target": target},
        )

    async def contain_bot(self, guild, bot_id, still_authorized):
        try:
            member = guild.get_member(bot_id) or await guild.fetch_member(bot_id)
        except discord.HTTPException:
            return "**Bot:** it had already left the server."
        if not member.bot:
            return "**Bot:** that account isn't a bot, so nothing was changed."
        stripped = {}
        for role in member.roles:
            if role.managed and role != guild.default_role and role.permissions.value:
                if role >= guild.me.top_role:
                    return ("**Bot:** its own role is above Actualic's, so it couldn't be contained. "
                            "Kick it in Server Settings → Members.")
                original = role.permissions.value
                try:
                    await role.edit(permissions=discord.Permissions.none(),
                                    reason="Actualic integration guard: unapproved bot")
                except discord.HTTPException:
                    return "**Bot:** couldn't clear its role's permissions. Kick it in Server Settings → Members."
                stripped[str(role.id)] = original
        try:
            result = await self.quarantine.apply(
                guild, bot_id, "Unapproved bot added while the integration guard is on.",
                still_authorized=still_authorized, automatic="integration_guard", cleared=[int(i) for i in stripped],
            )
        except CONTAINMENT_ERRORS as error:
            detail = str(error) if isinstance(error, commands.CommandError) else type(error).__name__
            result = f"Quarantine needs review ({detail})."
        record = copy.deepcopy(self.quarantine.active(guild.id, bot_id))
        if stripped and record:
            record["managed_permissions"] = stripped
            await self.quarantine.save_member(guild.id, bot_id, record)
            result += " Its own role's permissions were cleared and come back if you release it."
        elif stripped:
            result += " Its own role's permissions were cleared; give them back in Server Settings → Roles if you approve it."
        return f"**Bot:** {result}"

    async def remove_webhook(self, guild, webhook_id):
        try:
            hook = next((h for h in await guild.webhooks() if h.id == webhook_id), None)
        except discord.HTTPException:
            return "**Webhook:** couldn't look it up. Actualic needs Manage Webhooks."
        if hook is None:
            return "**Webhook:** it was already gone."
        where = f"<#{hook.channel_id}>" if hook.channel_id else "an unknown channel"
        name = safe(hook.name or "unnamed", 80)
        try:
            await hook.delete(reason="Actualic integration guard: unapproved webhook")
        except discord.HTTPException:
            return f"**Webhook:** couldn't delete **{name}** in {where}. Delete it in that channel's Integrations settings."
        return f"**Webhook:** deleted **{name}** in {where}."

    async def attribute(self, guild, actor, label, target, name, reference, *, rename=None):
        cfg = self.config(guild.id)
        if cfg["antinuke"] == "off" or self.exempt(guild, actor):
            return None
        now = discord.utils.utcnow()
        return await self.count_action(guild, actor, label, target, name, reference, now.timestamp(), now, [], rename=rename)

    async def count_action(self, guild, actor, label, target, name, reference, stamp, now, notices, *, rename=None):
        cfg = self.config(guild.id)
        evidence_key = (guild.id, reference)
        if evidence_key in self.audit_seen:
            return
        self.bounded(self.audit_seen, evidence_key, time.monotonic())
        key = guild.id, actor
        policy = self.policy(guild.id)
        tick = now.timestamp()
        cutoff = tick - cfg["window"]
        if stamp < cutoff:
            return
        evidence = (stamp, reference, label, target, safe(name or "", 70))
        if rename:
            evidence += (rename,)
        report = self.reports.get(key)
        if report and report["policy"] == policy and (key in self.inflight or tick - report["latest"] <= 30):
            report["watchers"].update((title, detail) for title, detail, _ in notices)
            self.add_evidence(report, evidence)
            if report.get("failed") and report["tries"] < 3 and key not in self.inflight:
                await self.contain(guild, actor, report, f"Another qualifying action ({label}) after quarantine failed.")
            elif rename and key not in self.inflight and report.get("contained"):
                await self.restore_channel_names(guild, actor, report)
            await self.publish_report(guild, actor, report)
            return report
        if self.burst_policy.get(key) != policy:
            self.bursts.pop(key, None)
        self.bounded(self.burst_policy, key, policy)
        times = deque((row for row in self.bursts.get(key, ()) if row[0] >= cutoff), maxlen=100)
        times.append(evidence)
        self.bounded(self.bursts, key, times)
        if len(times) < cfg["threshold"]:
            return
        self.bursts.pop(key, None)
        if cfg["antinuke"] == "quarantine" and (key in self.inflight or (
                self.quarantine.active(guild.id, actor) and not await self.quarantine.loose(guild, actor))):
            return
        if len(self.inflight) >= 64:
            LOG.warning("Automatic quarantine capacity reached. Review transient security load.")
            return
        report = dict(reference=uuid4().hex, preset=cfg["preset"], latest=0, first=stamp,
                      policy=policy, watchers={title: detail for title, detail, _ in notices},
                      evidence=deque(maxlen=100), counts=Counter(), count=0, revision=0,
                      saved=None, attempted_storage=None, delivered=0,
                      status="Alerts only. No automatic action was taken.", needs_review=True)
        for row in times:
            self.add_evidence(report, row)
        self.bounded(self.reports, key, report, limit=512)
        if cfg["antinuke"] == "quarantine":
            await self.contain(guild, actor, report, (
                f"{len(times)} qualifying audit actions in {cfg['window']} seconds; "
                f"latest: {label}, target {target}, audit entry {reference}."))
        await self.publish_report(guild, actor, report)
        return report

    async def contain(self, guild, actor, report, reason):
        key, policy = (guild.id, actor), report["policy"]
        self.inflight.add(key)
        report.update(status="Containment in progress.", failed=False, tries=report.get("tries", 0) + 1)
        report["revision"] += 1
        publication = asyncio.create_task(self.publish_report(guild, actor, report))
        member = guild.get_member(actor)
        maybe_bot = {"clear_bot_role": True} if member is None or member.bot else {}
        try:
            still_authorized = lambda: self.policy(guild.id) == policy  # noqa: E731
            if self.quarantine.active(guild.id, actor):
                result = await self.quarantine.hold(guild, actor, reason, still_authorized=still_authorized)
            else:
                result = await self.quarantine.apply(guild, actor, reason, still_authorized=still_authorized, **maybe_bot)
            record = self.quarantine.active(guild.id, actor) or {}
            contained = record.get("status") == "active"
            report["status"] = result
            report["contained"] = contained
            report["needs_review"] = not contained or bool(record.get("partial")) or "Could not" in result
            if contained:
                await self.restore_channel_names(guild, actor, report)
        except (discord.HTTPException, commands.CommandError, OSError, RuntimeError, sqlite3.Error, TimeoutError) as error:
            detail = str(error) if isinstance(error, commands.CommandError) else type(error).__name__
            report.update(status=f"Containment needs administrator review ({detail}). Check the quarantine record.", failed=True)
        finally:
            self.inflight.discard(key)
            if report["status"] == "Containment in progress.":
                report["status"] = "Containment interrupted. Review the quarantine record."
            report["revision"] += 1
            await publication

    async def restore_channel_names(self, guild, actor, report):
        if report.get("restoring_names"):
            return
        report["restoring_names"] = True
        try:
            handled = report.setdefault("rename_results", {})
            while len(handled) < 5:
                if self.policy(guild.id) != report["policy"] or self.exempt(guild, actor):
                    break
                candidates = [row for row in report["evidence"] if len(row) > 5 and row[3] not in handled]
                if not candidates:
                    break
                latest = max(candidates, key=lambda row: (row[0], str(row[1])))
                _, _, _, channel_id, _, (old, new) = latest
                previous = sorted((row for row in candidates if row[3] == channel_id and row is not latest),
                                  key=lambda row: (row[0], str(row[1])), reverse=True)
                for row in previous:
                    if row[5][1] != old:
                        break
                    old = row[5][0]
                outcome = "needs review"
                try:
                    async with asyncio.timeout(5):
                        channel = await guild.fetch_channel(channel_id)
                        if (channel.name == new and channel.permissions_for(guild.me).manage_channels
                                and self.policy(guild.id) == report["policy"]
                                and not self.exempt(guild, actor)):
                            await channel.edit(name=old, reason="Actualic anti-nuke: restore verified channel name")
                            outcome = "restored"
                except (discord.HTTPException, OSError, TimeoutError):
                    pass
                handled[channel_id] = outcome
                report["revision"] += 1
                if outcome != "restored":
                    report["needs_review"] = True
        finally:
            report["restoring_names"] = False

    @staticmethod
    def add_evidence(report, row):
        report["revision"] += 1
        report["count"] += 1
        report["counts"][row[2]] += 1
        report["evidence"].append(row)
        report["first"] = min(report["first"], row[0])
        report["latest"] = max(report["latest"], row[0])

    async def publish_report(self, guild, actor, report):
        if report.get("publishing"):
            return
        report["publishing"] = True
        try:
            while True:
                revision = report["revision"]
                details = {
                    "event": "Anti-nuke threshold reached", "preset": report["preset"],
                    "count": report["count"], "actions": dict(report["counts"]),
                    "first": int(report["first"]), "last": int(report["latest"]),
                    "status": report["status"], "needs_review": report["needs_review"],
                    "evidence": [row[:5] for row in report["evidence"]], "watchers": dict(report["watchers"]),
                    "revision": revision, "channel_names": dict(report.get("rename_results", {})),
                }
                if report["delivered"] < revision and report.get("delivery_failures", 0) < 3:
                    await self.deliver_report(guild, actor, report, details)
                    report["delivery_failures"] = (
                        0 if report["delivered"] == revision else report.get("delivery_failures", 0) + 1
                    )
                details["alert_delivery"] = report.get("delivery_status", "pending")
                details["alert_delivered_revision"] = report["delivered"]
                details["alert_delivered_count"] = report.get("delivered_count", 0)
                storage_revision = revision, details["alert_delivery"]
                ops = getattr(self.bot, "staff_ops", None)
                if ops and report["attempted_storage"] != storage_revision and report.get("storage_failures", 0) < 3:
                    try:
                        outcome, record_id = await asyncio.wait_for(ops.protection_incident(
                            guild, report["reference"], actor, details, report.get("record_id"),
                        ), timeout=5)
                        report.update(record_id=record_id, attempted_storage=storage_revision,
                                      storage_status=outcome, storage_failures=0)
                        if outcome == "saved":
                            report["saved"] = storage_revision
                    except (OSError, RuntimeError, sqlite3.Error, TimeoutError):
                        report["storage_status"] = "failed"
                        report["storage_failures"] = report.get("storage_failures", 0) + 1
                        LOG.warning("Could not save consolidated protection incident.")
                delivery_done = report["delivered"] == revision or report.get("delivery_failures", 0) >= 3
                storage_done = not ops or report["attempted_storage"] == storage_revision or report.get("storage_failures", 0) >= 3
                if revision == report["revision"] and delivery_done and storage_done:
                    break
                failures = max(report.get("delivery_failures", 0), report.get("storage_failures", 0))
                await asyncio.sleep(min(failures, 2) if failures else 0.25)
            if report["delivered"] != revision or report.get("storage_status") in {"failed", "expired", "missing"}:
                LOG.warning("Protection incident %s publication incomplete: alert=%s storage=%s",
                            report["reference"], report.get("delivery_status"),
                            report.get("storage_status", "unavailable"))
        finally:
            report["publishing"] = False

    async def deliver_report(self, guild, actor, report, details):
        embed = alert_embed(
            "Anti-nuke incident",
            f"<@{actor}>\n{safe(details['status'], 720)}",
        )
        field(embed, "Preset", details["preset"].title())
        field(embed, "Actions counted", str(details["count"]))
        review = "Wait for containment" if details["status"] == "Containment in progress." else (
            "Required" if details["needs_review"] else "Containment recorded"
        )
        field(embed, "Administrator review", review)
        field(embed, "Activity", f"<t:{details['first']}:T> to <t:{details['last']}:T>", inline=False)
        field(embed, "What they did", "\n".join(f"{name} · {count}" for name, count in details["actions"].items()), inline=False)
        if details["watchers"]:
            field(embed, "Related monitoring", "\n".join(f"{title} · {detail}" for title, detail in details["watchers"].items()), inline=False)
        if names := details.get("channel_names"):
            restored = sum(result == "restored" for result in names.values())
            field(embed, "Channel names", f"{restored}/{len(names)} restored", inline=False)
        resources = list(dict.fromkeys((row[3], row[4]) for row in reversed(details["evidence"])))
        field(embed, "Affected", "\n".join(dict.fromkeys(
            self.named(guild, target, name) for target, name in resources[:8])), inline=False)
        channel = guild.get_channel(self.config(guild.id)["alert_channel"] or 0)
        if channel is None:
            report["delivery_status"] = "no_channel"
            return
        if report.get("channel", channel.id) != channel.id:
            report["delivery_status"] = "destination_changed"
            return
        try:
            self.check_alert_permissions(guild, channel)
            if report.get("message") is not None:
                await asyncio.wait_for(report["message"].edit(view=Report(embed), allowed_mentions=discord.AllowedMentions.none()), 5)
            else:
                report["message"] = await asyncio.wait_for(channel.send(
                    view=Report(embed), allowed_mentions=discord.AllowedMentions.none(), nonce=report["reference"][:25],
                ), 5)
                report["channel"] = channel.id
        except (UsageError, discord.Forbidden):
            report["delivery_status"] = "permission_denied"
        except discord.NotFound:
            report["delivery_status"] = "message_or_channel_missing"
        except (discord.HTTPException, TimeoutError, OSError):
            report["delivery_status"] = "delivery_failed"
        else:
            report["delivered"] = details["revision"]
            report["delivered_count"] = details["count"]
            report["delivery_status"] = "delivered"

    def named(self, guild, target, name):
        if shown := mention(guild, target):
            return shown
        recovery = getattr(self, "recovery", None)
        saved = recovery.records(guild).get(str(target), {}).get("snapshot", {}) if recovery is not None else {}
        if saved.get("name"):
            mark = "@" if saved.get("kind") == "role" else "" if saved.get("kind") == "category" else "#"
            return f"**{mark}{safe(saved['name'], 70)}** (deleted)"
        return f"**{name}**" if name and name != "Not available" else "Something that has been deleted"

    def was_deleted(self, message_id):
        return time.monotonic() - self.deleted.get(message_id, -1000) < 600

    async def moderate(self, message, *, edited=False):
        guild = message.guild
        if guild is None or message.author.bot or message.webhook_id is not None:
            return False
        cfg = self.config(guild.id)
        if cfg["automod"] == "off" or self.exempt(
            guild, message.author.id, message.author
        ):
            return False
        if (
            has_permission(message.author, "manage_messages")
            or has_permission(message.author, "administrator")
        ):
            return False
        reason = None
        count = len({u.id for u in message.mentions}) + len(
            {r.id for r in message.role_mentions}
        )
        if message.mention_everyone or count >= cfg["mention_limit"]:
            reason = f"Mention spam ({count} distinct user/role mentions; everyone/here={message.mention_everyone})."
        if not edited:
            normalized = " ".join(message.content.casefold().split())
            if normalized:
                key = (guild.id, message.channel.id, message.author.id)
                history = self.repeats.get(key, deque())
                now = time.monotonic()
                while history and now - history[0][0] > cfg["repeat_window"]:
                    history.popleft()
                digest = hashlib.sha256(normalized.encode("utf-8")).digest()
                if not any(item[1] == message.id for item in history):
                    history.append((now, message.id, digest))
                while len(history) > 20:
                    history.popleft()
                self.bounded(self.repeats, key, history)
                if sum(item[2] == digest for item in history) >= cfg["repeat_limit"]:
                    reason = f'Repeated message flood ({cfg["repeat_limit"]} matching messages in {cfg["repeat_window"]} seconds).'
        if reason is None:
            return False
        deleted = False
        if cfg["automod"] == "delete":
            self.bounded(self.deleted, message.id, time.monotonic())
            try:
                await message.delete()
                deleted = True
            except discord.NotFound:
                deleted = True
            except discord.HTTPException:
                pass
        outcome = (
            "Deleted the triggering message."
            if deleted
            else "Alert only; message was not deleted."
        )
        if cfg["automod"] == "delete" and cfg["spam_timeout"]:
            outcome += "\n" + await self.time_out_spammer(message, cfg["spam_timeout"])
        await self.alert(
            guild,
            "Automoderation",
            f"{message.author.mention} in {message.channel.mention}: {reason}\n{outcome}",
            key=("spam", message.author.id),
        )
        now = time.monotonic()
        actors = self.raids.get(guild.id, {})
        actors = {uid: stamp for uid, stamp in actors.items() if now - stamp <= 30}
        actors[message.author.id] = now
        while len(actors) > 1024:
            actors.pop(next(iter(actors)))
        self.bounded(self.raids, guild.id, actors, limit=512)
        if len(actors) >= 3:
            await self.alert(
                guild,
                "Possible coordinated spam",
                f"{len(actors)} distinct accounts triggered spam rules within 30 seconds. Review the server; this signal does not prove a raid.",
                key="raid",
            )
        return deleted

    async def time_out_spammer(self, message, seconds):
        from security.auto_actions import punish

        guild = message.guild

        def still_on():
            now = self.config(guild.id)
            return now["automod"] == "delete" and now["spam_timeout"] == seconds

        result = await punish(self.bot, guild, message.author.id, "timeout", "Spam filter", seconds=seconds,
                              source="the spam filter", still_authorized=still_on,
                              channel=message.channel, label="Spam")
        return f"Timed out for {duration_label(seconds)}." if result == "Timed out" else f"Timeout · {result}."

    def quarantine_prompt(self, ctx, preset=None):
        cfg = dict(self.config(ctx.guild.id), **preset_changes(preset)) if preset else self.config(ctx.guild.id)
        trigger = ("the first qualifying action" if cfg["preset"] == "harsh" else
                   f"{cfg['threshold']} qualifying actions in {cfg['window']} seconds")
        embed = card(
            "Enable automatic moderator quarantine?",
            f"**{cfg['preset'].title()}** · After **{trigger}**, Actualic takes away that person's roles and channel access until staff review it.",
            ctx=ctx,
        )
        field(
            embed,
            "Who can be affected?",
            "Any moderator or bot below Actualic, even one doing its job. You, Actualic and anyone exempt are skipped. "
            f"Exempt moderation bots you trust with `{getattr(ctx, 'clean_prefix', '.')}wl add @bot`.",
            inline=False,
        )
        coverage = ACTION_COVERAGE if cfg["preset"] in PRESETS else "Channel/category renames and deletions, role deletions, kicks and bans."
        field(embed, "Counts toward the threshold", coverage, inline=False)
        field(embed, "Integration coverage after enabling", integration_summary(dict(cfg, antinuke="quarantine")), inline=False)
        field(embed, "Channel names", "Up to five renamed channels are put back too.", inline=False)
        return embed, EnableQuarantineView(ctx, self, preset=preset)

    async def set_threshold(self, guild_id, count, seconds, *, reviewed=None):
        if not 1 <= count <= 10 or not 5 <= seconds <= 60:
            raise UsageError("Choose 1–10 actions, then 5–60 seconds.")

        def changes(cfg):
            if reviewed is not None and (cfg["threshold"], cfg["window"], cfg["antinuke"]) != reviewed:
                raise UsageError("Settings changed while the form was open. Reopen Anti-nuke to review them.")
            return {"threshold": count, "window": seconds, "preset": "custom"}

        await self.change(guild_id, changes)

    async def set_spam_response(self, guild, mode, seconds=0):
        if mode != "off":
            self.validate_alert_channel(guild)
        missing = [flag for flag, modes in (("manage_messages", ("delete", "timeout")), ("moderate_members", ("timeout",)))
                   if mode in modes and not getattr(guild.me.guild_permissions, flag)]
        if missing:
            raise commands.BotMissingPermissions(missing)
        await self.change(guild.id, {"automod": "delete" if mode == "timeout" else mode,
                                     "spam_timeout": seconds if mode == "timeout" else 0})

    def validate_antinuke(self, guild, mode):
        if mode != "off":
            self.validate_alert_channel(guild)
            if not guild.me.guild_permissions.view_audit_log:
                raise commands.BotMissingPermissions(["view_audit_log"])
            if mode == "quarantine" and not administrator(guild.me):
                raise commands.BotMissingPermissions(["administrator"])

    def validate_alert_channel(self, guild):
        channel = guild.get_channel(self.config(guild.id)["alert_channel"] or 0)
        if channel is None:
            raise UsageError(
                "Actualic has nowhere private to send alerts yet, or the channel was deleted.\nRun `.protection alerts #mod-alerts` with your own channel, then retry this command."
            )
        self.check_alert_permissions(guild, channel)

    @staticmethod
    def check_alert_permissions(guild, channel):
        if channel.guild.id != guild.id:
            raise UsageError("Choose an alert channel in this server.")
        permissions = channel.permissions_for(guild.me)
        missing = [
            name
            for name in ("view_channel", "send_messages", "embed_links")
            if not getattr(permissions, name)
        ]
        if missing:
            labels = ", ".join(name.replace("_", " ").title() for name in missing)
            raise UsageError(
                f"I need {labels} in the private alert channel <#{channel.id}>. Update that channel's permissions, then retry this command."
            )
        if channel.permissions_for(guild.default_role).view_channel:
            raise UsageError(
                "Choose a private moderator channel. Deny View Channel for @everyone and grant access to your staff and Actualic."
            )


