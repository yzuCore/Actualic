from core import theme
from core.application_emojis import prefix
from core.paths import RUNTIME
from security.security_tools import SENSITIVE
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
from security.security_tools import show_security
from core.command_input import (
    MemberOrRoleReference,
    MemberReference,
    MemberIDReference,
    RoleReference,
    TextChannelReference,
    duration_seconds,
    duration_label,
    retention_days,
    is_server_owner,
    require_server_owner,
)
from core.command_ui import OwnedView, safe
from core.command_ui import BriefUsageError, UsageError
from core.command_ui import card, field
from security.protection_common import StateFile, administrator
from security.recovery_features import install_recovery
from security.quarantine_features import QuarantineManager, ManualQuarantineView

ACTIONS = {
    discord.AuditLogAction.channel_delete: "channel/category deletion",
    discord.AuditLogAction.role_delete: "role deletion",
    discord.AuditLogAction.ban: "ban",
    discord.AuditLogAction.kick: "kick",
}
INTEGRATION_EVENTS = {
    discord.AuditLogAction.webhook_create: ("webhooks", "Webhook created"),
    discord.AuditLogAction.webhook_update: ("webhooks", "Webhook updated"),
    discord.AuditLogAction.webhook_delete: ("webhooks", "Webhook deleted"),
    discord.AuditLogAction.bot_add: ("bots", "Unapproved bot added"),
}
PRESETS = {"light": (5, 30), "medium": (3, 20), "harsh": (1, 30)}
ACTION_COVERAGE = (
    "Kicks and bans, role/channel deletions and renames, server identity or security changes, "
    "privileged role grants and significant channel permission overwrites."
)
IDENTITY_FIELDS = {"name", "icon", "banner", "splash", "vanity_url_code",
                   "verification_level", "explicit_content_filter", "mfa_level"}
OVERWRITE_ACTIONS = {
    discord.AuditLogAction.overwrite_create, discord.AuditLogAction.overwrite_update,
    discord.AuditLogAction.overwrite_delete,
}
LOG = logging.getLogger(__name__)
VOICE_ACTIONS = {discord.AuditLogAction.member_move, discord.AuditLogAction.member_disconnect}
POLICY_FIELDS = ("antinuke", "preset", "threshold", "window", "exempt_roles", "exempt_users",
                 "staff_roles", "alert_channel", "protected_members", "contain_integrations",
                 "alert_bots", "alert_webhooks", "revoked_legacy_exempt_users", "revoked_legacy_exempt_roles",
                 "guard_integrations")
GUARDED_ACTIONS = {discord.AuditLogAction.bot_add, discord.AuditLogAction.webhook_create}
CONTAINMENT_ERRORS = (discord.HTTPException, commands.CommandError, OSError, RuntimeError, sqlite3.Error, TimeoutError)


def preset_changes(preset):
    count, seconds = PRESETS[preset]
    return dict(preset=preset, threshold=count, window=seconds)

DEFAULTS = {
    "raid_mode": "alerts",
    "raid_count": 8,
    "raid_seconds": 30,
    "antinuke": "off",
    "preset": "custom",
    "automod": "off",
    "recovery": "off",
    "alert_channel": None,
    "threshold": 3,
    "window": 15,
    "mention_limit": 6,
    "repeat_limit": 4,
    "repeat_window": 8,
    "exempt_roles": [],
    "exempt_users": [],
    "staff_roles": [],
}


def alert_embed(title, description, details=None):
    details = details or {}
    embed = card(title, description, colour=theme.SECURITY)
    for label, key in (
        ("Actor", "actor"),
        ("Target", "target"),
        ("Event", "action"),
        ("Audit entry", "audit_entry"),
    ):
        if details.get(key):
            field(embed, label, str(details[key]))
    embed.set_footer(text="Actualic · Security")
    return embed


def is_timeout_entry(entry):
    return (entry.action == discord.AuditLogAction.member_update
            and getattr(entry.after, "timed_out_until", None) is not None)


def gained_permissions(entry):
    if entry.action == discord.AuditLogAction.member_role_update:
        previous = {role.id for role in getattr(entry.before, "roles", ())}
        flags = set()
        for added in getattr(entry.after, "roles", ()):
            if added.id in previous:
                continue
            role = entry.guild.get_role(added.id)
            if role is not None:
                flags.update(flag for flag in SENSITIVE if getattr(role.permissions, flag))
        return sorted(flag.replace("_", " ") for flag in flags)
    before = getattr(entry.before, "permissions", None)
    after = getattr(entry.after, "permissions", None)
    return [flag.replace("_", " ") for flag in SENSITIVE
            if getattr(after, flag, False) and not getattr(before, flag, False)]


def overwrite_grants(entry):
    """Sensitive permissions a channel overwrite newly allows. Overwrites can't grant Administrator."""
    if entry.action not in (discord.AuditLogAction.overwrite_create, discord.AuditLogAction.overwrite_update):
        return []
    before = getattr(entry.before, "allow", None)
    after = getattr(entry.after, "allow", None)
    return [
        "manage permissions" if flag == "manage_roles" else flag.replace("_", " ")
        for flag in SENSITIVE
        if flag != "administrator" and getattr(after, flag, False) and not getattr(before, flag, False)
    ]


def overwrite_alert_text(entry, granted):
    subject = getattr(entry, "extra", None)
    subject_id = getattr(subject, "id", None)
    role = entry.guild.get_role(subject_id) if subject_id else None
    who = role.mention if role else f"<@{subject_id}>" if subject_id else "Someone"
    channel = getattr(entry.target, "id", None)
    return (
        f"{who} can now use **{', '.join(granted)}** in <#{channel}>.\n"
        "If this wasn't planned, undo it in that channel's permissions and check the audit log."
    )


def integration_policy(cfg, kind):
    if not cfg.get(f"alert_{kind}"):
        return "off"
    if cfg["antinuke"] == "quarantine" and cfg.get("contain_integrations"):
        return "contain"
    return "alerts"


def integration_summary(cfg):
    labels = {"off": "Off", "alerts": "Alerts only", "contain": "Counts toward quarantine"}
    lines = [
        f"{label} · {labels[integration_policy(cfg, kind)]}"
        for kind, label in (("webhooks", "Webhook creation, edits and deletion"), ("bots", "Bot additions"))
    ]
    return "\n".join(lines + [f"Integration guard · {guard_summary(cfg)}"])


def guard_summary(cfg):
    if not cfg.get("guard_integrations"):
        return "Off"
    if cfg["antinuke"] == "quarantine":
        return "New bots quarantined, new webhooks deleted, and whoever added them quarantined"
    return "New bots quarantined and new webhooks deleted (whoever added them isn't, as anti-nuke isn't on quarantine)"


async def exemption_command(ctx, service, action, target):
    await service.change_exemption(ctx.guild, ctx.author, action, target)
    if action.casefold() == "add":
        detail = f"{target.mention} now bypasses anti-nuke and spam checks."
    else:
        detail = f"Removed the direct exemption for {target.mention}. Other exempt roles still apply."
    await ctx.send(
        f"{detail} Review with `{ctx.clean_prefix}protection` → Exemptions.",
        allowed_mentions=discord.AllowedMentions.none(),
    )


def qualifying_action(entry, cfg):
    action = entry.action
    if action in ACTIONS:
        return ACTIONS[action]
    integration = INTEGRATION_EVENTS.get(action)
    if integration:
        kind, label = integration
        return label if integration_policy(cfg, kind) == "contain" else None
    after = getattr(entry, "after", None)
    if action == discord.AuditLogAction.channel_update and getattr(after, "name", None) is not None:
        return "Channel/category renamed"
    if cfg["preset"] not in PRESETS:
        return None
    if action == discord.AuditLogAction.guild_update and IDENTITY_FIELDS.intersection(dict(after or ())):
        return "Server identity/security change"
    if action in {discord.AuditLogAction.role_update, discord.AuditLogAction.member_role_update,
                  discord.AuditLogAction.role_create}:
        if gained_permissions(entry):
            return "Privileged permissions granted"
        if action == discord.AuditLogAction.role_update and getattr(after, "name", None) is not None:
            return "Role renamed"
    if action in OVERWRITE_ACTIONS:
        before = getattr(entry, "before", None)
        for side in ("allow", "deny"):
            old, new = getattr(before, side, None), getattr(after, side, None)
            if old is None and new is None:
                continue
            if any(getattr(old, flag, False) != getattr(new, flag, False)
                   for flag in (*SENSITIVE, "view_channel", "send_messages", "connect", "speak")):
                return "Significant channel permission change"
    return None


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

    async def apply_setup(self, guild_id, reviewed, changes, *, expected_roles=None):
        def commit(current):
            current = current or {}
            reviewed_keys = {"alert_channel", "antinuke", "raid_mode", "recovery", "exempt_roles", "preset", "threshold", "window"}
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
                embed=alert_embed(title, description, incident_context),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            print(f"Protection alert delivery failed for guild {guild.id}")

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
                guild, title, f"Actor <@{actor}> · Target ID `{target}`",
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
        """Contain a bot or webhook added by a non-exempt member, and the member when anti-nuke quarantines."""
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
            f"Added by <@{actor}> · ID `{target}`\n" + "\n".join(steps),
            key=("guard", target), incident_context={"actor": actor, "target": target},
        )

    async def contain_bot(self, guild, bot_id, still_authorized):
        try:
            member = guild.get_member(bot_id) or await guild.fetch_member(bot_id)
        except discord.HTTPException:
            return "**Bot:** it had already left the server."
        if not member.bot:
            return "**Bot:** that account isn't a bot, so nothing was changed."
        # A bot's own (managed) role can't be removed, so its permissions are cleared instead and kept for release.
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
                still_authorized=still_authorized, automatic="integration_guard",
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

    async def attribute(self, guild, actor, label, target, name, reference):
        """Count an action Actualic carried out for a member, such as ?nuke, as that member's.

        Discord's audit log names Actualic for these, and Actualic is always exempt."""
        cfg = self.config(guild.id)
        if cfg["antinuke"] == "off" or self.exempt(guild, actor):
            return None
        now = discord.utils.utcnow()
        return await self.count_action(guild, actor, label, target, name, reference, now.timestamp(), now, [])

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
            if rename and key not in self.inflight and report.get("contained"):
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
        if cfg["antinuke"] == "quarantine" and (key in self.inflight or self.quarantine.active(guild.id, actor)):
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
            self.inflight.add(key)
            reason = (f"{len(times)} qualifying audit actions in {cfg['window']} seconds; "
                      f"latest: {label}, target {target}, audit entry {reference}.")
            report["status"] = "Containment in progress."
            publication = asyncio.create_task(self.publish_report(guild, actor, report))
            try:
                result = await self.quarantine.apply(
                    guild, actor, reason, still_authorized=lambda: self.policy(guild.id) == policy,
                )
                record = self.quarantine.active(guild.id, actor) or {}
                contained = record.get("status") == "active"
                report["status"] = result
                report["contained"] = contained
                report["needs_review"] = not contained or bool(record.get("partial")) or "Could not" in result
                if contained:
                    await self.restore_channel_names(guild, actor, report)
            except (discord.HTTPException, commands.CommandError, OSError, RuntimeError, sqlite3.Error, TimeoutError) as error:
                detail = str(error) if isinstance(error, commands.CommandError) else type(error).__name__
                report["status"] = f"Containment needs administrator review ({detail}). Check the quarantine record."
            finally:
                self.inflight.discard(key)
                if report["status"] == "Containment in progress.":
                    report["status"] = "Containment interrupted. Review the quarantine record."
                report["revision"] += 1
                await publication
        await self.publish_report(guild, actor, report)
        return report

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
                latest = max(candidates, key=lambda row: (row[0], row[1]))
                _, _, _, channel_id, _, (old, new) = latest
                previous = sorted((row for row in candidates if row[3] == channel_id and row is not latest),
                                  key=lambda row: (row[0], row[1]), reverse=True)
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
            f"Responsible member <@{actor}> · `{actor}`\n{safe(details['status'], 720)}",
        )
        field(embed, "Incident", report["reference"], inline=False)
        field(embed, "Preset", details["preset"].title())
        field(embed, "Qualifying actions", str(details["count"]))
        review = "Wait for containment" if details["status"] == "Containment in progress." else (
            "Required" if details["needs_review"] else "Containment recorded"
        )
        field(embed, "Administrator review", review)
        field(embed, "Activity", f"<t:{details['first']}:T> to <t:{details['last']}:T>", inline=False)
        field(embed, "Actions", "\n".join(f"{name} · {count}" for name, count in details["actions"].items()), inline=False)
        if details["watchers"]:
            field(embed, "Related monitoring", "\n".join(f"{title} · {detail}" for title, detail in details["watchers"].items()), inline=False)
        if names := details.get("channel_names"):
            restored = sum(result == "restored" for result in names.values())
            field(embed, "Channel names", f"{restored}/{len(names)} restored", inline=False)
        resources = list(dict.fromkeys((row[3], row[4]) for row in reversed(details["evidence"])))
        field(embed, "Recent affected resources", "\n".join(f"{name or 'Resource'} · `{target}`" for target, name in resources[:8]), inline=False)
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
                await asyncio.wait_for(report["message"].edit(embed=embed, allowed_mentions=discord.AllowedMentions.none()), 5)
            else:
                report["message"] = await asyncio.wait_for(channel.send(
                    embed=embed, allowed_mentions=discord.AllowedMentions.none(), nonce=report["reference"][:25],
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
        # Human moderators are checked through audit events, not ordinary spam rules.
        if (
            message.author.guild_permissions.manage_messages
            or message.author.guild_permissions.administrator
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
        await self.alert(
            guild,
            "Automoderation",
            f"Member `{message.author.id}` in {message.channel.mention}: {reason}\n{outcome}",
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

    def quarantine_prompt(self, ctx, preset=None):
        cfg = dict(self.config(ctx.guild.id), **preset_changes(preset)) if preset else self.config(ctx.guild.id)
        trigger = ("the first qualifying action" if cfg["preset"] == "harsh" else
                   f"{cfg['threshold']} qualifying actions in {cfg['window']} seconds")
        embed = card(
            "Enable automatic moderator quarantine?",
            f"**{cfg['preset'].title()}** · After **{trigger}**, Actualic removes assignable roles and restricts channel access for the responsible member.",
            ctx=ctx,
        )
        field(
            embed,
            "Who can be affected?",
            "Moderators below Actualic, including those doing legitimate moderation. The owner, bot and exempt members or roles are skipped.",
            inline=False,
        )
        coverage = ACTION_COVERAGE if cfg["preset"] in PRESETS else "Channel/category renames and deletions, role deletions, kicks and bans."
        field(embed, "Counts toward the threshold", coverage, inline=False)
        field(embed, "Integration coverage after enabling", integration_summary(dict(cfg, antinuke="quarantine")), inline=False)
        field(embed, "Channel names", "Restore up to five verified renames after containment, when the changed names are still current.", inline=False)
        return embed, EnableQuarantineView(ctx, self, preset=preset)

    def set_threshold(self, guild_id, count, seconds):
        if not 1 <= count <= 10 or not 5 <= seconds <= 60:
            raise UsageError("Use 1–10 actions and 5–60 seconds.")
        self.update(guild_id, threshold=count, window=seconds, preset="custom")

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
                "No moderator-alert channel is configured, or the saved channel is unavailable.\nRun `?protection alerts #mod-alerts` using your actual channel, then retry this command."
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
                f"I need {labels} in the configured protection alert channel <#{channel.id}>. Update that channel's permissions, then retry this command."
            )
        if channel.permissions_for(guild.default_role).view_channel:
            raise UsageError(
                "Choose a private moderator channel. Deny View Channel for @everyone and grant access to your staff and Actualic."
            )


class EnableQuarantineView(OwnedView):
    def __init__(self, ctx, service, preset=None):
        super().__init__(ctx)
        self.service = service
        self.preset = preset
        self.snapshot = copy.deepcopy(service.config(ctx.guild.id))
        self.legacy_snapshot = copy.deepcopy(
            service.legacy().get(str(ctx.guild.id), {})
        )
        self.used = False

    @discord.ui.button(
        label="Enable automatic quarantine", style=discord.ButtonStyle.danger
    )
    async def confirm(self, interaction, button):
        if not is_server_owner(self.ctx.guild, interaction.user):
            await interaction.response.send_message("Only the server owner can enable automatic quarantine.", ephemeral=True)
            return
        if not await self.interaction_check(interaction):
            return
        if self.used or self.is_finished():
            await interaction.response.send_message(
                "This confirmation was already used or expired.", ephemeral=True
            )
            return
        if getattr(interaction, "guild_id", self.ctx.guild.id) != self.ctx.guild.id:
            await interaction.response.send_message("Open the confirmation in this server.", ephemeral=True)
            return
        self.used = True
        self.stop()
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        actor = await self.ctx.guild.fetch_member(interaction.user.id)
        if not is_server_owner(self.ctx.guild, actor) or not administrator(self.ctx.guild.me):
            await interaction.followup.send(
                "Only the server owner can enable this, and Actualic needs Administrator.",
                ephemeral=True,
            )
            return
        if self.snapshot != self.service.config(
            self.ctx.guild.id
        ) or self.legacy_snapshot != self.service.legacy().get(
            str(self.ctx.guild.id), {}
        ):
            await interaction.followup.send(
                "Protection settings changed. Run ?antinuke quarantine again to review the current settings.",
                ephemeral=True,
            )
            return
        try:
            self.service.validate_antinuke(self.ctx.guild, "quarantine")
            changes = preset_changes(self.preset) if self.preset else {}
            self.service.update(self.ctx.guild.id, antinuke="quarantine", **changes)
        except commands.CommandError, OSError, RuntimeError:
            await interaction.followup.send(
                "Could not enable quarantine. Check the alert channel and saved settings.",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            "Automatic quarantine enabled for the reviewed audit threshold and exemptions.",
            ephemeral=True,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if not await self.interaction_check(interaction):
            return
        if self.used or self.is_finished():
            await interaction.response.send_message(
                "This confirmation was already used or expired.", ephemeral=True
            )
            return
        self.used = True
        self.stop()
        await interaction.response.edit_message(
            content="Automatic quarantine was not enabled.", embed=None, view=None
        )


class QuarantineRecords(OwnedView):
    PAGE_SIZE = 10

    def __init__(self, ctx, manager):
        super().__init__(ctx)
        self.manager, self.page = manager, 0
        self.selection = None

    def current(self):
        rows = list(self.manager.records(self.ctx.guild.id).items())
        self.page = min(max(0, self.page), max(0, (len(rows) - 1) // self.PAGE_SIZE))
        return rows

    def render(self):
        rows = self.current()
        display = []
        self.pick.options = []
        for uid, item in rows[
            self.page * self.PAGE_SIZE : (self.page + 1) * self.PAGE_SIZE
        ]:
            member = self.ctx.guild.get_member(int(uid))
            name = member.display_name if member else "Unavailable member"
            room = (
                self.ctx.guild.get_channel(item["room_id"])
                if item.get("room_id")
                else None
            )
            room_name = "#" + room.name if room else "No quarantine channel"
            state = item.get("status", "Unknown")
            if state == "releasing":
                if (self.ctx.guild.id, int(uid)) not in self.manager.releasing:
                    state = "Release interrupted · retry available"
                else:
                    state = "Release in progress"
            elif state == "release_partial":
                state = "Release incomplete · retry available"
            display.append(
                f"**{safe(name, 65)}** · {safe(room_name, 65)}\n{safe(state.replace('_', ' '), 65).capitalize()}"
            )
            self.pick.append_option(
                discord.SelectOption(
                    label=name[:80], description=room_name[:80], value=str(uid)
                )
            )
        self.pick.disabled = not self.pick.options
        if self.pick.disabled:
            self.pick.append_option(
                discord.SelectOption(label="No active records", value="empty")
            )
        self.previous.disabled = self.page == 0
        self.next.disabled = (self.page + 1) * self.PAGE_SIZE >= len(rows)
        self.release_selected.disabled = self.details.disabled = self.selection is None
        if self.selection:
            for option in self.pick.options:
                option.default = option.value == self.selection[0]
        embed = card(
            "Quarantine",
            "\n\n".join(display) or "No active quarantines.",
            colour=theme.SECURITY,
        )
        if len(rows) > self.PAGE_SIZE:
            embed.set_footer(text=f"Page {self.page+1}/{(len(rows)+9)//10}")
        else:
            embed.remove_footer()
        embed.timestamp = None
        return embed

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        member = self.ctx.guild.get_member(interaction.user.id)
        if interaction.guild_id is not None or not administrator(member):
            await interaction.response.send_message(
                "Administrator is required.", ephemeral=True
            )
            return False
        return True

    @discord.ui.select(placeholder="Choose a member to review")
    async def pick(self, interaction, select):
        uid = select.values[0]
        entry = self.manager.records(self.ctx.guild.id).get(uid)
        if entry is None:
            await interaction.response.send_message(
                "That record is no longer active.", ephemeral=True
            )
            return
        self.selection = (uid, entry.get("room_id"))
        await interaction.response.edit_message(embed=self.render(), view=self)

    @discord.ui.button(label="Previous")
    async def previous(self, interaction, button):
        self.page -= 1
        self.selection = None
        await interaction.response.edit_message(embed=self.render(), view=self)

    @discord.ui.button(label="Next")
    async def next(self, interaction, button):
        self.page += 1
        self.selection = None
        await interaction.response.edit_message(embed=self.render(), view=self)

    @discord.ui.button(label="Case details")
    async def details(self, interaction, button):
        selection = self.selection
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = self.ctx.guild
        try:
            actor = await guild.fetch_member(interaction.user.id)
        except discord.HTTPException:
            actor = None
        if not administrator(actor):
            await interaction.followup.send(
                "Administrator access is required.", ephemeral=True
            )
            return
        uid, room_id = selection or (None, None)
        entry = self.manager.records(guild.id).get(uid)
        if not entry or entry.get("room_id") != room_id:
            await interaction.followup.send(
                "That case changed. Choose it again.", ephemeral=True
            )
            return
        member = guild.get_member(int(uid))
        room = guild.get_channel(room_id) if room_id else None
        name = safe(member.display_name, 60) if member else "Unavailable member"
        reason = safe(entry.get("reason") or "No reason recorded.", 800)
        embed = card(f"Quarantine · {name}", reason, colour=theme.SECURITY)
        if room:
            field(embed, "Quarantine channel", room.mention)
        field(embed, "Saved roles", str(len(entry.get("roles", ()))))
        embed.remove_footer()
        await interaction.followup.send(
            embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    @discord.ui.button(label="Confirm release", style=discord.ButtonStyle.danger)
    async def release_selected(self, interaction, button):
        selection, self.selection = self.selection, None
        if selection is None:
            await interaction.response.send_message(
                "Choose an active record first.", ephemeral=True
            )
            return
        uid, room_id = selection
        await interaction.response.defer(ephemeral=True)
        try:
            try:
                result = await self.manager.release(
                    self.ctx, int(uid), expected_room=room_id, reviewed=True
                )
            except (commands.CheckFailure, UsageError) as error:
                result = str(error)
            await interaction.followup.send(
                result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
            )
        finally:
            if self.message:
                try:
                    await self.message.edit(embed=self.render(), view=self)
                except discord.HTTPException:
                    pass  # A deleted or inaccessible DM does not alter release state.


def install_protection(bot, root, legacy=None):
    service = Protection(bot, root, legacy)
    bot.protection = service
    bot.add_listener(service.audit, "on_audit_log_entry_create")
    from security.action_notices import UndoButton
    bot.add_dynamic_items(UndoButton)

    async def resume_quarantines():
        for guild in bot.guilds:
            try:
                await service.quarantine.prune_releases(guild.id)
            except OSError:
                pass  # Retention maintenance must not prevent containment recovery.
            records = service.quarantine.records(guild.id)
            if not records:
                continue
            for channel in list(guild.channels):
                try:
                    await service.quarantine.restrict_channel(channel)
                except discord.HTTPException, OSError, RuntimeError:
                    await service.alert(
                        guild,
                        "Quarantine recovery needs review",
                        "Could not verify all channel restrictions after reconnecting.",
                        key="recovery",
                    )
                    break
            if any(r["status"] != "active" for r in records.values()):
                await service.alert(
                    guild,
                    "Incomplete quarantine records",
                    "Use ?quarantine status to review and ?quarantine release @Member to restore a member when appropriate.",
                    key="recovery-incomplete",
                )

    bot.add_listener(resume_quarantines, "on_ready")

    async def edited(before, after):
        if before.content != after.content:
            await service.moderate(after, edited=True)

    bot.add_listener(edited, "on_message_edit")

    async def new_channel(channel):
        try:
            await service.quarantine.restrict_channel(channel)
        except discord.HTTPException, OSError, RuntimeError:
            await service.alert(
                channel.guild,
                "Quarantine access review needed",
                f"Could not restrict channel `{channel.id}` for active quarantines.",
                key="access-failed",
            )

    async def changed_channel(before, after):
        if (
            before.overwrites != after.overwrites
            or before.category_id != after.category_id
        ):
            await new_channel(after)

    bot.add_listener(new_channel, "on_guild_channel_create")
    bot.add_listener(changed_channel, "on_guild_channel_update")

    @bot.group(
        case_insensitive=True,
        invoke_without_command=True,
        help="Configure opt-in anti-nuke, spam rules, alert channel and exemptions.",
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def protection(ctx):
        await show_security(ctx, service, "home")

    @protection.command(
        name="status",
        help="Show protection enforcement, thresholds and alert readiness.",
    )
    @commands.has_guild_permissions(administrator=True)
    async def protection_status(ctx):
        await show_security(ctx, service, "home")

    @protection.command(
        name="integrations",
        help="Alerts and an optional guard for unapproved bots and webhooks.",
    )
    @commands.has_guild_permissions(administrator=True)
    async def integrations(ctx, kind: str = "status", mode: str = "status"):
        require_server_owner(ctx.guild, ctx.author)
        kind, mode = kind.casefold(), mode.casefold()
        cfg = service.config(ctx.guild.id)
        if kind == "status":
            await ctx.send(
                integration_summary(cfg) + "\n"
                f"Use `{ctx.clean_prefix}protection integrations webhooks|bots|contain|guard on|off` to change coverage."
            )
            return
        if kind not in ("webhooks", "bots", "contain", "guard") or mode not in ("on", "off"):
            raise UsageError(
                f"Use `{ctx.clean_prefix}protection integrations webhooks|bots|contain|guard on|off`."
            )
        if kind == "guard":
            if mode == "on":
                service.validate_alert_channel(ctx.guild)
                me = ctx.guild.me.guild_permissions
                if not (me.administrator and me.view_audit_log):
                    raise UsageError("The integration guard needs Actualic to have Administrator.")
            await asyncio.to_thread(service.update, ctx.guild.id, guard_integrations=mode == "on")
            cfg = service.config(ctx.guild.id)
            embed = card(
                prefix("security_panic", f"Integration guard {mode}", limit=256),
                ("When a member who isn't exempt adds a bot or creates a webhook, Actualic quarantines the bot "
                 "or deletes the webhook straight away, and posts the details in the alert channel.")
                if mode == "on" else "New bots and webhooks are no longer contained automatically.",
                colour=theme.SECURITY,
            )
            field(embed, "Now", guard_summary(cfg), inline=False)
            if mode == "on":
                field(embed, "Who added it",
                      "Quarantined too while anti-nuke is set to quarantine. "
                      f"Change that with `{ctx.clean_prefix}antinuke quarantine`.", inline=False)
                field(embed, "Trusted bots and staff",
                      "The owner and exempt members and roles are never affected. Exempt bots that make their own "
                      f"webhooks with `{ctx.clean_prefix}protection exempt add @Bot`.", inline=False)
                field(embed, "Approving a bot",
                      f"`{ctx.clean_prefix}quarantine release @Bot` gives back its roles and its own role's permissions.",
                      inline=False)
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            return
        if mode == "on":
            service.validate_alert_channel(ctx.guild)
            if kind == "contain" and (
                cfg["antinuke"] != "quarantine"
                or not (cfg.get("alert_webhooks") or cfg.get("alert_bots"))
            ):
                raise UsageError(
                    "Enable anti-nuke quarantine and at least one integration alert first."
                )
            if not ctx.guild.me.guild_permissions.view_audit_log:
                raise UsageError("Actualic needs View Audit Log.")
        key = "contain_integrations" if kind == "contain" else f"alert_{kind}"
        await asyncio.to_thread(service.update, ctx.guild.id, **{key: mode == "on"})
        if kind == "contain":
            await ctx.send(
                f"Integration burst containment is {mode}. The existing anti-nuke threshold and exemptions apply."
            )
        else:
            await ctx.send(f"Alerts for {kind} are {mode}.")

    watchers = {
        "escalation": ("Role permission grants", "A role gains a sensitive permission, or a member is given such a role."),
        "overwrites": ("Channel permission grants", "A channel override hands a role or member a sensitive permission."),
        "longwindow": ("Sustained moderation", "One member takes 12 or more kicks, bans or timeouts in an hour."),
        "server_changes": ("Server and voice changes", "Server settings change, or many members are moved or disconnected."),
    }

    def watch_card(cfg, heading, colour=theme.SECURITY):
        embed = card(prefix("security_panic", heading, limit=256),
                     "Alerts go to the protection alert channel. They never punish anyone on their own.",
                     colour=colour)
        for kind, (label, detail) in watchers.items():
            state = "On" if cfg.get(f"alert_{kind}") else "Off"
            field(embed, f"{label} · {state}", f"{detail}\n-# Name: `{kind}`", inline=False)
        return embed

    @protection.command(name="watch", help="Optional alerts for permission grants, sustained moderation and server changes.")
    @commands.has_guild_permissions(administrator=True)
    async def watch(ctx, kind: str = "status", mode: str = ""):
        kind, mode = kind.casefold(), mode.casefold()
        if kind == "status":
            embed = watch_card(service.config(ctx.guild.id), "Protection alerts")
        else:
            if kind not in watchers or mode not in {"on", "off"}:
                raise UsageError(f"Use `{ctx.clean_prefix}protection watch {'|'.join(watchers)} on|off`.")
            if mode == "on":
                service.validate_alert_channel(ctx.guild)
                if not ctx.guild.me.guild_permissions.view_audit_log:
                    raise UsageError("Actualic needs View Audit Log.")
            await asyncio.to_thread(service.update, ctx.guild.id, **{f"alert_{kind}": mode == "on"})
            embed = watch_card(service.config(ctx.guild.id), f"{watchers[kind][0]} alerts {mode}", theme.SUCCESS)
        embed.set_footer(text=f"Change one with {ctx.clean_prefix}protection watch <name> on|off")
        await ctx.send(embed=embed)

    @protection.command(name="quarantinecheck", help="Check whether a quarantined member can see other channels.")
    @commands.has_guild_permissions(administrator=True)
    @commands.cooldown(1, 10, commands.BucketType.guild)
    async def quarantinecheck(ctx, member: MemberReference):
        current = service.quarantine.active(ctx.guild.id, member.id)
        if not current:
            raise UsageError("That member has no active quarantine record.")
        member = await ctx.guild.fetch_member(member.id)
        channels = await ctx.guild.fetch_channels()
        actor = await ctx.guild.fetch_member(ctx.author.id)
        if not actor.guild_permissions.administrator:
            raise UsageError("You need Administrator to run this check.")
        if service.quarantine.active(ctx.guild.id, member.id) != current:
            raise UsageError("The quarantine changed. Run the check again.")
        channel_id = current.get("room_id")
        visible = [ch for ch in channels if not isinstance(ch, discord.CategoryChannel)
                   and ch.id != channel_id and ch.permissions_for(member).view_channel]
        room = next((ch for ch in channels if ch.id == channel_id), None)
        if not visible and room is not None and room.permissions_for(member).view_channel:
            embed = card(
                prefix("reply_success", "Quarantine access verified", limit=256),
                f"{member.mention} can only see {room.mention}.",
                colour=theme.SUCCESS,
            )
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            return
        listed = ", ".join(safe(ch.name, 70) for ch in visible[:8])
        issue = f"Visible outside quarantine: {listed}." if visible else "No other server channels are visible."
        if len(visible) > 8:
            issue += f" Plus {len(visible) - 8} more."
        if room is None or not room.permissions_for(member).view_channel:
            issue += " The quarantine channel is unavailable to the member."
        try:
            await ctx.author.send(
                embed=card("Quarantine needs attention", f"{member.mention}\n\n{issue}", colour=theme.WARNING),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            await ctx.send("Quarantine needs attention. Enable DMs for the channel details.")
        else:
            await ctx.send("Quarantine needs attention. Details sent by DM.")

    @protection.command(name="protected", help="Allow only the owner to moderate protected members with Actualic.")
    async def protected(ctx, mode: str = "status", member: MemberIDReference = None):
        if ctx.author.id != ctx.guild.owner_id:
            raise UsageError("This policy belongs to the server owner.")
        mode = mode.casefold()
        saved = service.config(ctx.guild.id).get("protected_members", [])
        if mode == "status":
            await ctx.send(f"Protected members: {len(saved)}. Only the server owner can sanction them through Actualic.")
            return
        if mode not in {"add", "remove"} or member is None:
            raise UsageError(f"Use `{ctx.clean_prefix}protection protected add|remove @member`.")
        if mode == "add":
            await ctx.guild.fetch_member(member)
        if ctx.author.id != ctx.guild.owner_id:
            raise UsageError("This policy belongs to the server owner.")

        def change(data):
            data = data or {}
            values = set(data.get("protected_members", []))
            if mode == "add":
                if len(values) >= 100 and member not in values:
                    raise UsageError("This server already has 100 protected members.")
                values.add(member)
            else:
                values.discard(member)
            data["protected_members"] = sorted(values)
            return data

        await asyncio.to_thread(service.state.mutate, ctx.guild.id, change)
        await ctx.send("Protected member policy updated.")

    @protection.command(name="approval", help="Require a second moderator to approve bans and kicks through Actualic.")
    @commands.has_guild_permissions(administrator=True)
    async def approval(ctx, mode: str = "status"):
        mode = mode.casefold()
        if ctx.author.id != ctx.guild.owner_id:
            raise UsageError("Only the server owner can change the approval policy.")
        if mode == "status":
            active = service.config(ctx.guild.id).get("independent_removal")
            await ctx.send("Independent approval is " + ("on." if active else "off."))
            return
        if mode not in {"on", "off"}:
            raise UsageError(f"Use `{ctx.clean_prefix}protection approval on|off`.")
        if mode == "on":
            service.validate_alert_channel(ctx.guild)
        await asyncio.to_thread(service.update, ctx.guild.id, independent_removal=mode == "on")
        await ctx.send("Independent approval is " + ("on." if mode == "on" else "off."))

    @protection.command(name="alerts", help="Choose the channel for protection alerts.")
    @commands.has_permissions(administrator=True)
    async def alerts(ctx, channel: TextChannelReference):
        permissions = channel.permissions_for(ctx.author)
        if not permissions.view_channel:
            raise commands.MissingPermissions(["view_channel"])
        service.check_alert_permissions(ctx.guild, channel)
        service.update(ctx.guild.id, alert_channel=channel.id)
        await ctx.send("Protection alerts will go to " + channel.mention + ".")

    @protection.command(
        name="exempt",
        help="Add/remove a member or role exemption for both anti-nuke and spam rules.",
    )
    @commands.has_permissions(administrator=True)
    async def exempt(ctx, action: str, target: MemberOrRoleReference):
        await exemption_command(ctx, service, action, target)

    @protection.command(
        name="staff",
        help="Choose roles allowed to view quarantine review rooms. Administrators always have access.",
    )
    @commands.has_permissions(administrator=True)
    async def staff(ctx, action: str, role: RoleReference):
        if action not in ("add", "remove") or role == ctx.guild.default_role:
            raise UsageError("Use add/remove with a staff role, not @everyone.")
        values = set(service.config(ctx.guild.id)["staff_roles"])
        values.add(role.id) if action == "add" else values.discard(role.id)
        if service.quarantine.state.data.get(str(ctx.guild.id), {}).get("category_id"):
            await service.quarantine.configure_staff(ctx.guild, sorted(values))
        else:
            service.update(ctx.guild.id, staff_roles=sorted(values))
        await ctx.send(
            "Quarantine staff access updated for configured categories and review rooms."
        )

    @protection.command(
        name="threshold",
        help="Set 1–10 destructive audit actions within 5–60 seconds. A threshold of 1 reacts to any single deletion/ban/kick.",
    )
    @commands.has_permissions(administrator=True)
    async def threshold(ctx, count: int, seconds: str):
        raw = str(seconds)
        seconds = (
            duration_seconds(
                raw + "s" if raw.isascii() and raw.isdecimal() else raw, maximum=60
            )
            or 0
        )
        service.set_threshold(ctx.guild.id, count, seconds)
        await ctx.send(
            f"Anti-nuke threshold: {count} destructive actions within {seconds}s. Apply exemptions before enabling quarantine."
        )

    @protection.command(
        name="spam",
        help="Set mention limit (3–20), repeated messages (3–10) and repeat window (3–30 seconds).",
    )
    @commands.has_permissions(administrator=True)
    async def spam(ctx, mentions: int, repeats: int, seconds: str):
        raw = str(seconds)
        seconds = (
            duration_seconds(
                raw + "s" if raw.isascii() and raw.isdecimal() else raw, maximum=30
            )
            or 0
        )
        if not 3 <= mentions <= 20 or not 3 <= repeats <= 10 or not 3 <= seconds <= 30:
            raise UsageError("Use 3–20 mentions, 3–10 repeats and 3–30 seconds.")
        service.update(
            ctx.guild.id,
            mention_limit=mentions,
            repeat_limit=repeats,
            repeat_window=seconds,
        )
        await ctx.send("Spam thresholds updated.")

    @bot.command(
        help="Review anti-nuke or choose alerts, off, quarantine, light, medium or harsh."
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def antinuke(ctx, mode: str = "status", preset: str = None):
        require_server_owner(ctx.guild, ctx.author)
        mode = mode.casefold()
        if mode == "status":
            await show_security(ctx, service, "antinuke")
            return
        if mode in PRESETS and preset is None:
            preset, mode = mode, "quarantine"
        preset = preset.casefold() if preset else None
        if mode not in ("off", "alerts", "quarantine"):
            raise UsageError("Use off, alerts or quarantine. Add light, medium or harsh to choose a preset.")
        if preset and (mode == "off" or preset not in PRESETS):
            raise UsageError("Choose light, medium or harsh with alerts or quarantine.")
        service.validate_antinuke(ctx.guild, mode)
        if mode == "quarantine":
            embed, view = service.quarantine_prompt(ctx, preset)
            view.message = await ctx.send(embed=embed, view=view)
            return
        service.update(ctx.guild.id, antinuke=mode, **(preset_changes(preset) if preset else {}))
        await ctx.send(
            f"Anti-nuke mode: {mode}. Owner, bot and configured exemptions are excluded. Quarantine is triggered by the configured audit threshold."
        )

    @bot.command(
        help="Set spam handling: off, alerts or delete. Defaults off; handles mention spam and repeated text."
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def automod(ctx, mode: str = "status"):
        require_server_owner(ctx.guild, ctx.author)
        if mode == "status":
            await show_security(ctx, service, "spam")
            return
        if mode not in ("off", "alerts", "delete"):
            raise UsageError("Use off, alerts or delete.")
        if mode != "off":
            service.validate_alert_channel(ctx.guild)
        if mode == "delete" and not ctx.guild.me.guild_permissions.manage_messages:
            raise commands.BotMissingPermissions(["manage_messages"])
        service.update(ctx.guild.id, automod=mode)
        await ctx.send(
            f"Automoderation: {mode}. Moderators bypass message spam rules; their destructive actions are checked by anti-nuke."
        )

    @bot.group(
        case_insensitive=True,
        aliases=["q"],
        invoke_without_command=True,
        help="Quarantine with ?q @member [reason]. Use ?q @member again or ?q release @member to release.",
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def quarantine(ctx, member: MemberReference = None, *, reason: str = ""):
        if member is None:
            await show_records(ctx)
            return
        record = service.quarantine.active(ctx.guild.id, member.id)
        if record is not None:
            try:
                result = await service.quarantine.release(ctx, member.id, expected_room=record.get("room_id"), reviewed=True)
            except commands.CheckFailure as error:
                raise BriefUsageError(str(error)) from None
            await ctx.send(result)
            return
        reason = reason.strip() or "No reason provided."
        if len(reason) > 400:
            raise BriefUsageError("Keep the reason to 400 characters or fewer.")
        try:
            service.quarantine.check_requester(ctx.guild, ctx.author, member)
            service.quarantine.validate(ctx.guild, member)
        except commands.CheckFailure as error:
            raise UsageError(str(error)) from None
        if service.exempt(ctx.guild, member.id, member):
            raise UsageError(
                "This member is exempt from quarantine. Review the exemptions in `?protection`."
            )
        view = ManualQuarantineView(ctx, service.quarantine, member, reason.strip())
        embed = card(
            "Quarantine this member?",
            f"{member.mention} will lose assignable roles and get a quarantine channel.\n\n**Reason** · {safe(reason,400)}",
            colour=theme.SECURITY,
            ctx=ctx,
        )
        embed.remove_footer()
        view.message = await ctx.send(
            embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none()
        )

    @quarantine.command(
        name="status", help="Review active quarantines in a private paginated list."
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def status(ctx):
        await show_records(ctx)

    async def show_records(ctx):
        view = QuarantineRecords(ctx, service.quarantine)
        try:
            view.message = await ctx.author.send(embed=view.render(), view=view)
        except discord.Forbidden:
            raise UsageError(
                "Enable DMs to review quarantine records privately."
            ) from None
        await ctx.send("Sent the quarantine records by DM.", delete_after=10)

    @quarantine.command(
        name="release", help="Restore a quarantined member’s saved roles and access."
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def release(ctx, member_id: MemberIDReference):
        try:
            result = await service.quarantine.release(ctx, member_id)
        except commands.CheckFailure as error:
            raise UsageError(str(error)) from None
        await ctx.send(result)

    @quarantine.command(
        name="retention",
        help="Set how long dated completed releases are kept. Off keeps them indefinitely.",
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def retention(ctx, days: str = ""):
        if days:
            value = (
                0
                if days.casefold() in {"indefinite", "forever"}
                else retention_days(days, maximum=3650)
            )
            await service.quarantine.prune_releases(ctx.guild.id, days=value)
        else:
            value = service.quarantine.retention_days(ctx.guild.id)
        label = duration_label(value * 86400) if value else "indefinitely"
        await ctx.send(f"Completed quarantine cases are kept {label}.")

    service.recovery = install_recovery(bot, root, service, protection)
    return service
