import json
import logging
import re
import uuid


MARKER = "Actualic diagnostic "
ROOTS = {
    "MUSIC": "play music disconnect queue library join skip pause resume volume filter",
    "LISTEN": "fm wk wkt wka gwk gwkt gwka artist album milestone",
    "STAFF": "staff applications modmail",
    "SEC": "security protection antinuke automod badwords scam wl modules permissiondoctor permscan",
    "REC": "recovermessages recoverchannel chatbackup",
    "SETUP": "autosetup setup",
    "MOD": "ban unban kick mute unmute warn quarantine case cases role nickname purge",
    "TICKET": "ticket ticketpanel tickets",
    "VOICE": "voice voiceroom",
    "OPS": "panel doctor maintenance",
}
COMMANDS = {name: family for family, names in ROOTS.items() for name in names.split()}
STAGES = {"service": "01", "discord": "02", "execute": "03", "persist": "04"}
NEXT = {
    "MUSIC": "Check that you and Actualic are in the same voice channel, then run the command again.",
    "REC": "Check the recovery status before you try again.",
    "SEC": "Check the settings and Actualic’s permissions before you try again.",
    "SETUP": "Nothing else was changed. Open the setup again to see what's on.",
    "TICKET": "Check whether a ticket opened and whether Actualic can manage the ticket category.",
    "VOICE": "Check the room is still there, then try again.",
    "OPS": "Look up the reference below in the Control Centre.",
}


def record_failure(command, error, stage, *, surface="prefix", logger=None):
    name = getattr(command, "qualified_name", getattr(command, "name", "")) or ""
    root = name.partition(" ")[0] if isinstance(name, str) else ""
    family = COMMANDS.get(root, "CMD")
    event = {
        "code": f"ACT-{family}-{STAGES[stage]}", "reference": uuid.uuid4().hex[:16],
        "operation": root if root in COMMANDS else "invoke", "surface": surface,
        "stage": stage, "exception": type(error).__name__,
        "severity": "ERROR" if stage in {"execute", "persist"} else "WARNING",
        "outcome": "unconfirmed",
    }
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", event["exception"]):
        event["exception"] = "Exception"
    (logger or logging.getLogger("core.command_input")).log(
        getattr(logging, event["severity"]), "%s", MARKER + json.dumps(event, separators=(",", ":")),
    )
    return event


def parse_event(text):
    if not text.startswith(MARKER) or len(text) > 500:
        return None
    try:
        event = json.loads(text[len(MARKER):])
    except (ValueError, RecursionError):
        return None
    patterns = {
        "code": r"ACT-(?:[A-Z]{2,6})-0[1-4]", "reference": r"[a-f0-9]{16}",
        "operation": r"[a-z][a-z0-9-]{0,29}", "surface": r"prefix|slash|control|system",
        "stage": r"service|discord|execute|persist", "exception": r"[A-Za-z_][A-Za-z0-9_]{0,47}",
        "severity": r"WARNING|ERROR", "outcome": r"unconfirmed",
    }
    if not isinstance(event, dict) or set(event) != patterns.keys():
        return None
    if not all(isinstance(event[key], str) and re.fullmatch(pattern, event[key]) for key, pattern in patterns.items()):
        return None
    return event if event["operation"] in COMMANDS or event["operation"] == "invoke" else None


def describe_event(event):
    return (f"{event['code']} · {event['operation']} ({event['surface']}) · {event['stage']} · "
            f"{event['exception']} · {event['outcome']} · ref {event['reference']}")


def incident_message(command, error, stage, *, surface="prefix", detail=None):
    event = record_failure(command, error, stage, surface=surface)
    family = event["code"].split("-")[1]
    guidance = NEXT.get(family, "Check whether it worked before you try again.")
    detail = detail or ("Discord didn’t finish that." if stage == "discord" else "Actualic couldn’t finish that.")
    return (f"{detail}\n{guidance}\n"
            f"-# If it keeps happening, send support this: `{event['code']}` `{event['reference']}`")
