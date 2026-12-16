"""Permission checks and validation shared by Discord and the dashboard."""

import re
from hashlib import sha256
import json

from core.command_ui import UsageError
from core.permissions import has_permission
from security.threat_feed import domain

MODULES = (
    "scam",
    "verification",
    "staff",
    "appeals",
    "incidents",
    "automation",
    "delegation",
)
MODERATION_SCOPES = {
    "role": "mod_roles",
    "nickname": "mod_nickname",
    "ban": "mod_ban",
    "unban": "mod_ban",
    "kick": "mod_kick",
    "mute": "mod_timeout",
    "unmute": "mod_timeout",
    "warn": "mod_warn",
    "mw": "mod_warn",
    "purge": "mod_purge",
    "cases": "mod_cases",
    "casefind": "mod_cases",
    "casehistory": "mod_cases",
    "casereason": "mod_cases",
    "ms": "mod_stats",
    "modstats": "mod_stats",
    "timeoutlist": "mod_timeout",
}
SCOPES = {
    "mod_roles": "manage_roles",
    "mod_nickname": "manage_nicknames",
    "mod_ban": "ban_members",
    "mod_kick": "kick_members",
    "mod_timeout": "moderate_members",
    "mod_warn": "manage_messages",
    "mod_purge": "manage_messages",
    "mod_cases": "manage_messages",
    "mod_stats": "moderate_members",
    "scam": "manage_messages",
    "verification": "manage_roles",
    "automation": "manage_messages",
    "staff_read": "view_audit_log",
    "staff_write": "moderate_members",
    "incidents": "view_audit_log",
    "audit": "view_audit_log",
}
TEMPLATES = {
    "welcome": {"trigger": "join", "action": "send", "text": "Welcome to the server!"},
    "rules": {
        "trigger": "command",
        "match": "rules",
        "action": "reply",
        "text": "Read the server rules before posting.",
    },
}
FIELDS = {
    "scam": {"enabled", "mode", "trusted", "channel", "punish", "punish_seconds"},
    "verification": {"enabled", "min_days", "role", "channel", "gates", "method", "review", "extra", "lobby", "panel", "posted",
                     "unverified", "server"},
    "staff": {"enabled", "infraction_days"},
    "appeals": {"enabled", "channel"},
    "incidents": {"enabled"},
    "automation": {"enabled", "rules"},
    "delegation": {"enabled", "grants", "restrict_moderation"},
}


def access(guild, member, scope, settings):
    if member is None or member.guild.id != guild.id:
        return False
    if member.id == guild.owner_id:
        return True
    if scope in ("delegation", "purge", "retention"):
        return False
    if has_permission(member, "administrator"):
        return True
    policy = settings.get("delegation", {})
    return bool(
        scope in SCOPES
        and policy.get("enabled")
        and has_permission(member, SCOPES[scope])
        and any(
            scope in policy.get("grants", {}).get(str(role.id), ())
            for role in member.roles
            if role != guild.default_role
        )
    )


def require(guild, member, scope, settings):
    if not access(guild, member, scope, settings):
        raise UsageError("Your role doesn't have staff access for that here. Ask an administrator.")


def integer(value, low, high):
    if (
        isinstance(value, str)
        and value.isascii()
        and value.isdecimal()
        and len(value) <= 19
    ):
        value = int(value)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Choose a whole number from {low} to {high}.")
    return value


def snowflake(value):
    return integer(value, 1, 2**63 - 1)


def message(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 500:
        raise ValueError("Enter 1–500 characters.")
    return value.strip()


def config_revision(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def automation_matches(rule, trigger, content, account_days):
    if rule["trigger"] != trigger or account_days < rule["min_days"]:
        return False
    if trigger == "command":
        return rule["match"] == content
    if trigger == "keyword":
        return rule["match"] in content.casefold()
    return True


def automation_rule_id(rule):
    # Legacy rules get a reproducible key. Newly saved rules retain the assigned key.
    return (
        rule.get("id")
        or sha256(json.dumps(rule, sort_keys=True).encode()).hexdigest()[:12]
    )


def rule_position(rules, reference):
    value = str(reference).casefold()
    if value.isdecimal() and len(value) <= 2 and 1 <= int(value) <= len(rules):
        return int(value) - 1
    positions = [
        index for index, rule in enumerate(rules) if automation_rule_id(rule) == value
    ]
    if len(positions) != 1:
        raise ValueError("Choose a rule's ID or number from `?automation list`.")
    return positions[0]


def aliases(values):
    if not isinstance(values, list) or len(values) > 12:
        raise ValueError("You can have up to 12 automatic replies. Remove one first.")
    result = []
    names = set()
    ids = set()
    for rule in values:
        if not isinstance(rule, dict) or set(rule) - {
            "id",
            "trigger",
            "match",
            "action",
            "text",
            "channel",
            "min_days",
            "cooldown",
            "template",
        }:
            raise ValueError("Part of that automatic reply isn't right. Run `?automation` to set it up step by step.")
        if "template" in rule:
            if (
                not isinstance(rule["template"], str)
                or rule["template"] not in TEMPLATES
            ):
                raise ValueError("Choose the welcome or rules template.")
            rule = {
                **TEMPLATES[rule["template"]],
                **{k: v for k, v in rule.items() if k != "template"},
            }
        trigger, action = rule.get("trigger"), rule.get("action")
        if trigger not in ("command", "keyword", "join") or action not in (
            "reply",
            "send",
            "alert",
        ):
            raise ValueError(
                "Choose command, keyword or join, and reply, send or alert."
            )
        match = rule.get("match", "")
        if trigger == "command" and (
            not isinstance(match, str)
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,23}", match)
            or match in names
        ):
            raise ValueError("Choose a lowercase name that isn't already used by another custom command.")
        if trigger == "command":
            names.add(match)
        if trigger == "keyword":
            match = message(match).casefold()
        channel = snowflake(rule["channel"]) if rule.get("channel") else None
        if (
            action != "reply"
            and channel is None
            or trigger == "join"
            and action == "reply"
        ):
            raise ValueError("Choose a channel for `send`, `alert` or `join`.")
        result.append(
            dict(
                trigger=trigger,
                action=action,
                match=match,
                text=message(rule.get("text")),
                channel=channel,
                min_days=integer(rule.get("min_days", 0), 0, 3650),
                cooldown=integer(rule.get("cooldown", 30), 10, 3600),
            )
        )
        key = rule.get("id")
        if key is not None and (
            not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{12}", key)
        ):
            raise ValueError("That isn't one of the rule IDs. `?automation list` shows them.")
        if key is None:
            key = automation_rule_id(result[-1])
            while key in ids:
                key = sha256((key + "duplicate").encode()).hexdigest()[:12]
        elif key in ids:
            raise ValueError("Automation rule IDs must be unique.")
        result[-1]["id"] = key
        ids.add(key)
    return result


def normalize(section, patch):
    if section == "retention":
        return integer(patch, 7, 365)
    if (
        section not in MODULES
        or not isinstance(patch, dict)
        or not patch
        or set(patch) - FIELDS[section]
    ):
        raise ValueError("There's no staff setting with that name. Run `?ops` on its own to see them.")
    out = {}
    for key, value in patch.items():
        match key:
            case "enabled" | "restrict_moderation" | "server":
                if type(value) is not bool:
                    raise ValueError("Use true or false for enabled.")
            case "infraction_days":
                value = integer(value, 0, 365)
            case "min_days":
                value = integer(value, 0, 3650)
            case "extra":
                if not isinstance(value, list) or len(value) > 5:
                    raise ValueError("Choose up to 5 extra roles.")
                value = sorted({str(snowflake(role)) for role in value})
            case "role" | "channel" | "lobby" | "unverified":
                value = str(snowflake(value)) if value is not None else None
            case "mode":
                if value not in ("alert", "delete"):
                    raise ValueError("Choose alert or delete.")
            case "punish":
                from security.auto_actions import ACTIONS as PUNISHMENTS

                if value not in PUNISHMENTS:
                    raise ValueError("Choose " + ", ".join(PUNISHMENTS) + ".")
            case "punish_seconds":
                value = integer(value, 60, 28 * 86400)
            case "trusted":
                if (
                    not isinstance(value, list)
                    or len(value) > 100
                    or any(not isinstance(v, str) for v in value)
                ):
                    raise ValueError("You can trust up to 100 websites. Remove one first.")
                value = sorted(set(map(domain, value)))
            case "panel":
                from security.verify_message import clean

                value = clean(value)
            case "posted":
                if value is not None:
                    if not isinstance(value, dict) or set(value) != {"channel", "message"}:
                        raise ValueError("Post the verify message again.")
                    value = {name: str(snowflake(item)) for name, item in value.items()}
            case "method":
                if value not in ("command", "web"):
                    raise ValueError("Choose `website` or `command`.")
            case "review":
                from security.web_verification import RULES

                if not isinstance(value, list) or any(rule not in RULES for rule in value):
                    raise ValueError("Choose review rules from: " + ", ".join(RULES) + ".")
                value = [rule for rule in RULES if rule in value]
            case "gates":
                if not isinstance(value, list) or len(value) > 100:
                    raise ValueError("Choose up to 100 channels for verified members.")
                value = sorted({str(snowflake(channel)) for channel in value})
            case "rules":
                value = aliases(value)
                for rule in value:
                    if rule["channel"]:
                        rule["channel"] = str(rule["channel"])
            case "grants":
                if not isinstance(value, dict) or len(value) > 50:
                    raise ValueError("Up to 50 roles can have staff access. Remove one first.")
                for scopes in value.values():
                    if not isinstance(scopes, list) or any(
                        not isinstance(v, str) or v not in SCOPES for v in scopes
                    ):
                        raise ValueError("That isn't one of the staff permissions. `?staff scopes` lists them.")
                value = {
                    str(snowflake(role)): sorted(set(scopes))
                    for role, scopes in value.items()
                }
        out[key] = value
    return out


def moderation_allowed(guild, actor, command, settings):
    policy = settings.get("delegation", {})
    scope = MODERATION_SCOPES.get(command)
    if not scope or not (policy.get("enabled") and policy.get("restrict_moderation")):
        return True
    return access(guild, actor, scope, settings)
