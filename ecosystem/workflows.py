"""Read-only adapters for automation rehearsals and saved Lavalink reports."""

from management.audio_node import version_mismatch
from security.ops_policy import aliases, automation_matches, integer


def composer(payload=None):
    if payload is None:
        payload = {
            "rules": [{"template": "rules"}, {"template": "welcome", "channel": "100"}],
            "trigger": "command", "content": "rules", "accountDays": 45,
        }
    if not isinstance(payload, dict):
        raise ValueError("Provide rules and a synthetic event.")
    rules = aliases(payload.get("rules"))
    trigger, content = payload.get("trigger"), payload.get("content", "")
    days = integer(payload.get("accountDays", 0), 0, 36500)
    if trigger not in ("command", "keyword", "join") or not isinstance(content, str) or len(content) > 2000:
        raise ValueError("Use a supported trigger and content of up to 2,000 characters.")
    actions = [rule["action"] if automation_matches(rule, trigger, content, days) else "No match" for rule in rules]
    for rule in rules:
        if rule["channel"] is not None:
            rule["channel"] = str(rule["channel"])
    return {"rules": rules, "trigger": trigger, "content": content, "accountDays": days, "matches": actions}


def frequencies(payload=None):
    if payload is None:
        payload = {
            "info": {"version": {"semver": "4.2.2"}, "lavaplayer": "2.2.6", "sourceManagers": ["soundcloud"],
                     "plugins": [{"name": "dizzybot-sources", "version": "1.1.1"}]},
            "stats": {"players": 1, "playingPlayers": 1, "uptime": 112000},
            "queue": [{"title": "Night Signal", "author": "Arc Station", "durationMs": 155000}],
        }
    if not isinstance(payload, dict):
        raise ValueError("Provide saved info, stats and queue data.")
    info, stats, queue = payload.get("info", {}), payload.get("stats", {}), payload.get("queue", [])
    if not isinstance(info, dict) or not isinstance(stats, dict) or not isinstance(queue, list):
        raise ValueError("Info and stats must be objects, and queue must be a list.")
    plugins = info.get("plugins", [])
    sources = info.get("sourceManagers", [])
    if not isinstance(plugins, list) or not isinstance(sources, list) or len(queue) > 500:
        raise ValueError("Expected sources, plugins and up to 500 queued tracks.")
    version = info.get("version")
    safe_version = {"semver": short(version.get("semver"))} if isinstance(version, dict) else {}
    safe_info = {"version": safe_version, "lavaplayer": short(info.get("lavaplayer"))}
    return {
        "version": safe_version.get("semver") or "Unknown",
        "player": safe_info["lavaplayer"] or "Unknown",
        "warning": version_mismatch(safe_info),
        "sources": [short(source) for source in sources[:50] if isinstance(source, str)],
        "plugins": [{"name": short(plugin.get("name")), "version": short(plugin.get("version"))}
                    for plugin in plugins[:50] if isinstance(plugin, dict)],
        "stats": {key: value for key, value in stats.items()
                  if key in {"players", "playingPlayers", "uptime"} and type(value) is int and 0 <= value < 2**53},
        "queue": [{"title": short(track.get("title")), "author": short(track.get("author")),
                   "durationMs": track["durationMs"] if type(track.get("durationMs")) is int
                   and 0 <= track["durationMs"] < 2**53 else None}
                  for track in queue if isinstance(track, dict)],
    }


def short(value):
    return value[:200] if isinstance(value, str) else ""
