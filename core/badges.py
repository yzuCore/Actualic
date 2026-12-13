from core import application_emojis as icons
from database.storage import update_record

BADGES = {
    "developer": ("Developer", "diag_bug", "🛠️"),
    "contributor": ("Contributor", "reply_success", "✅"),
    "early-supporter": ("Early Supporter", "lastfm_loved", "💜"),
    "legacy": ("Legacy", "diag_uptime", "🕰️"),
    "beta-tester": ("Beta Tester", "reply_info", "🧪"),
}


def change_badges(root, user_id, action, badge=None):
    if not isinstance(user_id, int) or not 0 < user_id < 2**64:
        raise ValueError("Invalid Discord user ID.")
    if action not in {"add", "remove", "list"} or (action != "list" and badge not in BADGES):
        raise ValueError("Choose a supported custom badge.")
    from database.storage import _connection
    import json

    if action == "list":
        with _connection(root) as db:
            row = db.execute(
                "SELECT value FROM state WHERE collection=? AND record_key=?",
                ("operator_badges.json", str(user_id)),
            ).fetchone()
            return json.loads(row[0]) if row else []
    def change(current):
        labels = set(current or ())
        if action == "add":
            labels.add(badge)
        else:
            labels.discard(badge)
        return sorted(labels) or None
    return update_record(root / "operator_badges.json", user_id, change) or []


def badge_labels(custom, *, owner=False, official_bot=False, use_emojis=True):
    badges = []
    if owner:
        badges.append(("Actualic Official", "starboard_featured", "✦"))
    if official_bot:
        badges.append(("Official Bot", "diag_server", "🤖"))
    badges.extend(BADGES[key] for key in custom if key in BADGES)
    return " · ".join(f"{icons.icon(icon, fallback) if use_emojis else fallback} {name}" for name, icon, fallback in badges)
