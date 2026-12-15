"""Synthetic Discord decisions and temporary-store rehearsals."""

from contextlib import closing
from datetime import date
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from pathlib import Path

from discord import PermissionOverwrite, Permissions

from database.database_backups import backup, checked
from database.storage import DATABASE, get_record, update_record
from management.control_centre.status import Snapshot, classify
from moderation.authorization import blocked_target

FLAGS = ("view_channel", "send_messages", "connect", "manage_channels")
DEMO = [
    {
        "name": "Before opening the station",
        "roles": {"Visitors": ["view_channel"], "Hosts": ["view_channel", "send_messages", "connect"]},
        "channels": [
            {"name": "arrivals", "category": "Public", "kind": "text", "overwrites": {}},
            {"name": "studio", "category": "Crew", "kind": "voice",
             "overwrites": {"@everyone": {"view_channel": False}, "Hosts": {"view_channel": True}}},
        ],
    },
    {
        "name": "After opening the station",
        "roles": {"Visitors": ["view_channel"], "Hosts": ["view_channel", "send_messages", "connect"]},
        "channels": [
            {"name": "arrivals", "category": "Public", "kind": "text",
             "overwrites": {"Visitors": {"send_messages": True}}},
            {"name": "studio", "category": "Crew", "kind": "voice",
             "overwrites": {"@everyone": {"view_channel": False}, "Hosts": {"view_channel": True}}},
            {"name": "listening-room", "category": "Public", "kind": "voice",
             "overwrites": {"Visitors": {"connect": True}}},
        ],
    },
]


def label(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80:
        raise ValueError("Use labels of 1–80 characters.")
    return value


def permission_flags(values):
    names = (*FLAGS, "administrator")
    if not isinstance(values, list) or any(flag not in names for flag in values):
        raise ValueError("Use only the supported Atlas permission names.")
    return Permissions(**dict.fromkeys(values, True))


def channel_access(default, roles, masks, kind, member=None):
    base, allow, deny = default.value, 0, 0
    for name, role in roles.items():
        base |= role.value
        added, removed = masks.get(name, (0, 0)) if name != "@everyone" else (0, 0)
        allow |= added
        deny |= removed
    perms = Permissions(base)
    if not perms.administrator:
        perms.handle_overwrite(*masks.get("@everyone", (0, 0)))
        perms.handle_overwrite(allow, deny)
        if member is not None:
            perms.handle_overwrite(*masks.get(member, (0, 0)))
    applicable = (flag for flag in FLAGS if (flag != "connect" or kind == "voice")
                  and (flag != "send_messages" or kind == "text"))
    return [flag for flag in applicable if perms.administrator or (perms.view_channel and getattr(perms, flag))]


def atlas(payload=None):
    snapshots = DEMO if payload is None else payload
    if not isinstance(snapshots, list) or not 1 <= len(snapshots) <= 12:
        raise ValueError("Provide a list of 1–12 Atlas snapshots.")
    result = []
    for snap in snapshots:
        if not isinstance(snap, dict):
            raise ValueError("Each Atlas snapshot needs a name, roles and channels.")
        roles, channels = snap.get("roles"), snap.get("channels")
        if not isinstance(roles, dict) or not 1 <= len(roles) <= 50:
            raise ValueError("Use 1–50 roles per snapshot.")
        if not isinstance(channels, list) or len(channels) > 200:
            raise ValueError("Use up to 200 channels per snapshot.")
        role_flags = {label(name): permission_flags(flags) for name, flags in roles.items()}
        default = role_flags.get("@everyone", Permissions.none())
        members = snap.get("members", {})
        if not isinstance(members, dict) or len(members) > 100:
            raise ValueError("Use up to 100 named members per snapshot.")
        member_roles = {}
        for name, assigned in members.items():
            name = label(name)
            if (name == "@everyone" or name in roles or not isinstance(assigned, list)
                    or any(not isinstance(role, str) or role not in roles for role in assigned)):
                raise ValueError("Member names must be distinct from roles. Assign only listed roles.")
            member_roles[name] = {role: role_flags[role] for role in assigned}
        rooms = {}
        for channel in channels:
            if not isinstance(channel, dict):
                raise ValueError("Each channel needs a name, category and kind.")
            name, category = label(channel.get("name")), label(channel.get("category"))
            kind, overwrites = channel.get("kind"), channel.get("overwrites", {})
            identity = (category, name, kind)
            if kind not in ("text", "voice") or identity in rooms:
                raise ValueError("Use unique channel labels within each category and kind.")
            if not isinstance(overwrites, dict) or set(overwrites) - ({"@everyone"} | roles.keys() | members.keys()):
                raise ValueError("Channel overwrites must point to a listed role, member or @everyone.")
            masks = {}
            for role, flags in overwrites.items():
                if not isinstance(flags, dict) or any(key not in FLAGS or type(val) is not bool
                                                       for key, val in flags.items()):
                    raise ValueError("Use supported permission names and boolean overwrites.")
                allow, deny = PermissionOverwrite(**flags).pair()
                masks[role] = (allow.value, deny.value)
            rooms[identity] = {
                "name": name, "category": category, "kind": kind,
                "roles": {role: channel_access(default, {role: flags}, masks, kind)
                          for role, flags in role_flags.items()},
                "members": {member: channel_access(default, assigned, masks, kind, member)
                            for member, assigned in member_roles.items()},
            }
        result.append({"name": label(snap.get("name")), "roles": list(roles), "channels": list(rooms.values())})
    return result


def hierarchy(actor_role, target_role, bot_role, *, target_owner=False):
    roles = (actor_role, target_role, bot_role)
    if any(type(role) is not int or not 0 <= role <= 250 for role in roles):
        raise ValueError("Enter role positions from 0 to 250.")
    actor = SimpleNamespace(id=2, top_role=actor_role)
    guild = SimpleNamespace(owner_id=1, me=SimpleNamespace(id=9, top_role=bot_role))
    member = SimpleNamespace(id=1 if target_owner else 3, top_role=target_role)
    return [
        ["Moderator", f"Role {actor_role}"],
        ["Target", "Server owner" if target_owner else f"Role {target_role}"],
        ["Actualic", f"Role {bot_role}"],
        ["Hierarchy check", "Blocked" if blocked_target(guild, actor, member) else "Within hierarchy"],
    ]


def laboratory():
    scenarios = {}
    for name, role in (
        ("Member below moderator", 10), ("Member with equal role", 30), ("Server owner", 50),
    ):
        scenarios[name] = hierarchy(30, role, 60, target_owner=name == "Server owner")
    for name, kwargs in (
        ("Discord reconnect", {"service": "active", "discord": False, "uptime": 10}),
        ("Discord still unavailable", {"service": "active", "discord": False, "uptime": 120}),
        ("Host unavailable", {"reachable": False}),
    ):
        snap = Snapshot("synthetic", **kwargs)
        scenarios[name] = [["Service", snap.service or "Unknown"], ["Console state", classify(snap).value]]
    with TemporaryDirectory(prefix="actualic-lab-") as directory:
        root = Path(directory)
        state = root / "community_settings.json"
        update_record(state, 1, lambda _: {"enabled": True})
        checkpoint = backup(root, date(2026, 1, 1))

        def interrupt(_):
            raise InterruptedError

        try:
            update_record(state, 1, interrupt)
        except InterruptedError:
            pass
        scenarios["Interrupted SQLite write"] = [
            ["Transaction", "Interrupted"], ["Reopened store", str(get_record(state, 1)["enabled"])],
        ]
        update_record(state, 1, lambda _: {"enabled": False})
        restored = root / "restored"
        restored.mkdir()
        with closing(sqlite3.connect(checkpoint)) as source, closing(sqlite3.connect(restored / DATABASE)) as target:
            source.backup(target)
            checked(target)
        scenarios["Restore a database checkpoint"] = [
            ["Current store", str(get_record(state, 1)["enabled"])],
            ["Restored store", str(get_record(restored / state.name, 1)["enabled"])],
            ["Integrity and schema", "Verified"],
        ]
    return scenarios
