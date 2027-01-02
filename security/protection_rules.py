import sqlite3

import discord
from discord.ext import commands

from core import theme
from core.application_emojis import prefix
from core.command_ui import card, field
from security.security_reports import SENSITIVE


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
RECOMMENDED = "harsh"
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
    "spam_timeout": 0,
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


def untouched(cfg):
    return all(cfg.get(key, DEFAULTS[key]) == DEFAULTS[key] for key in ("preset", "threshold", "window"))


def reaction(preset):
    count, seconds = PRESETS[preset]
    return "the first time it happens" if count == 1 else f"after {count} times in {seconds} seconds"


ALERT_ICONS = {
    "Deletion recovery": "recovery_restore", "Chat backup": "diag_backup", "Rapid member joins": "log_member_join",
    "Invite link removed": "log_message_remove", "Word filter violation": "log_message_remove",
    "Automoderation": "log_message_remove", "Channel permissions granted": "log_channel_edit",
    "Privileged permissions granted": "log_role_edit", "Honeypot triggered": "mod_ban",
}


def mention(guild, target):
    if guild is None or not target:
        return None
    for mark, find in (("@&", guild.get_role), ("#", guild.get_channel), ("@", guild.get_member)):
        if find(target) is not None:
            return f"<{mark}{target}>"
    return None


def webhook_line(entry, actor):
    changed = [getattr(entry, "after", None), getattr(entry, "before", None)]
    name = next((value for state in changed if isinstance(value := getattr(state, "name", None), str)), None)
    channel = next((value.id for state in changed if (value := getattr(state, "channel", None)) is not None), None)
    return (f"By <@{actor}>" + (f" · **{discord.utils.escape_markdown(name[:80])}**" if name else "")
            + (f" in <#{channel}>" if channel else ""))


def alert_embed(title, description, details=None, guild=None):
    details, description = details or {}, description or ""
    embed = card(prefix(ALERT_ICONS.get(title, "security_panic"), title, limit=256), description, colour=theme.SECURITY)
    actor, target, action = (details.get(key) for key in ("actor", "target", "action"))
    if actor and str(actor) not in description:
        field(embed, prefix("log_by", "Done by"), f"<@{actor}>")
    if target and str(target) not in description and (shown := mention(guild, target)):
        field(embed, "Affected", shown)
    if action:
        field(embed, "What happened", str(action).replace("_", " ").capitalize())
    embed.timestamp = discord.utils.utcnow()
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
