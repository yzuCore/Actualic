import logging
from threading import RLock
from uuid import uuid4

from database.json_files import load_json as read_file, save_json as write_file
from datetime import datetime, timezone
from database import cases
from database.storage import load_json, save_json, update_record

from core.paths import RUNTIME

RUNTIME.mkdir(exist_ok=True)
DATA_FILE = RUNTIME / "data.json"


def load_data():
    result = load_json(DATA_FILE)
    for key in ("user_warnings", "moderator_stats", "guild_cases"):
        result.setdefault(key, {})
        if not isinstance(result[key], dict):
            raise RuntimeError(f"Invalid {key} in data.json")
    return result


def save_data(value):
    save_json(DATA_FILE, value)


data = load_data()


def get_cases(guild_id, user_id):
    # Legacy global records remain intact but cannot safely be attributed to a guild.
    return cases.read(DATA_FILE.parent, guild_id, user_id)


def add_case(
    user_id,
    severity,
    reason="No reason provided.",
    moderator_id=None,
    *,
    guild_id,
    action=None,
):
    case = {
        "severity": severity,
        "reason": reason,
        "moderator_id": moderator_id,
        "guild_id": guild_id,
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
    }

    if action is not None:
        case["action"] = action
    return cases.append(DATA_FILE.parent, guild_id, user_id, case)


def log_moderator_action(server_id, moderator_id, action):
    if action not in {"warns", "mutes", "kicks", "bans"}:
        raise ValueError("Unknown moderation action")

    def increment(current):
        current = current or {}
        stats = current.setdefault(str(server_id), {}).setdefault(
            str(moderator_id), {"warns": 0, "mutes": 0, "kicks": 0, "bans": 0}
        )
        stats[action] = stats.get(action, 0) + 1
        return current

    data["moderator_stats"] = update_record(DATA_FILE, "moderator_stats", increment)


_log = logging.getLogger(__name__)
_pending_lock = RLock()


def record_action(
    root, *, guild_id, member, moderator, severity, action, reason, counters
):
    """Journal the confirmed action before committing its case and counters."""
    record = action_record(
        guild_id=guild_id,
        member=member,
        moderator=moderator,
        severity=severity,
        action=action,
        reason=reason,
        counters=counters,
    )
    return commit_record(root, record)


def action_record(*, guild_id, member, moderator, severity, action, reason, counters):
    return {
        "id": uuid4().hex,
        "guild_id": guild_id,
        "member": member,
        "case": {
            "severity": severity,
            "reason": reason,
            "moderator_id": moderator,
            "guild_id": guild_id,
            "action": action,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        },
        "counters": counters,
    }


def prepare_intent(root, **fields):
    record = action_record(**fields)
    folder = root / "pending_moderation"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / (record["id"] + ".intent")
    write_file(path, record)
    return path


def abandon_intent(path):
    """Remove a definitively rejected operation without masking Discord's error."""
    _remove_pending(path)


def confirm_intent(path, *, evidence=None):
    root = path.parent.parent
    with _pending_lock:
        try:
            record = read_file(path)
            if evidence is not None:
                record["case"]["reconciliation"] = evidence
                write_file(path, record)
            confirmed = path.with_suffix(".json")
            path.replace(confirmed)
        except (OSError, RuntimeError):
            _log.error("Moderation succeeded but its intent could not be confirmed.")
            return None, "Outcome applied. Review the local moderation journal."
        return commit_record(root, record, journaled=True)


def commit_record(root, record, *, journaled=False):
    folder = root / "pending_moderation"
    path = folder / (record["id"] + ".json")
    with _pending_lock:
        try:
            folder.mkdir(mode=0o700, exist_ok=True)
            if not journaled:
                write_file(path, record)
                journaled = True
        except (OSError, RuntimeError):
            _log.error("Could not write a moderation recovery record.")
        try:
            number = cases.append_with_stats(root, record)
        except (OSError, RuntimeError, ValueError, TypeError):
            _log.error(
                "Could not commit moderation case and counters. Journaled: %s",
                journaled,
            )
            return None, (
                "Queued for recovery"
                if journaled
                else "Unavailable. Record this action manually."
            )
        _remove_pending(path)
        return number, None


def _remove_pending(path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        _log.warning("Could not remove a committed moderation recovery record.")


# Last journal name each sweep attempted, per data root. Sweeps resume after it
# so records that keep failing cannot starve later entries; it resets on restart.
_recovery_cursor = {}


def _recovery_batch(root, limit):
    names = sorted(path.name for path in (root / "pending_moderation").glob("*.json"))
    cursor = _recovery_cursor.get(str(root), "")
    start = next((i for i, name in enumerate(names) if name > cursor), 0)
    ordered = names[start:] + names[:start]
    return [root / "pending_moderation" / name for name in ordered[:limit]]


def recover_actions(root, *, limit=100):
    failed = False
    with _pending_lock:
        for path in _recovery_batch(root, limit):
            _recovery_cursor[str(root)] = path.name
            try:
                record = read_file(path)
                if record["id"] != path.stem:
                    raise ValueError("Invalid moderation recovery ID")
                cases.append_with_stats(root, record)
            except (KeyError, OSError, RuntimeError, ValueError, TypeError):
                failed = True
                _log.warning("Could not replay a moderation recovery record.")
                continue
            _remove_pending(path)
    return failed
