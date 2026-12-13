"""Local, reviewed full-release cutover. No configuration or live data travels in the bundle."""

from datetime import datetime, timezone
import json
from time import time

from database.json_files import save_json
from management import release


def verify_registration(root, *, bot_id, prefix, slash, started):
    """Verify the running bot's identity and inventory from its fresh heartbeat."""
    path = release.source_path(root, "runtime/status.json")
    heartbeat = json.loads(path.read_text(encoding="utf-8"))
    if (
        not heartbeat.get("ready")
        or heartbeat.get("bot_id") != str(bot_id)
        or not started <= heartbeat.get("updated", 0) <= time()
        or time() - heartbeat["updated"] > 15
    ):
        raise RuntimeError(
            "Bot identity or fresh Discord readiness could not be verified."
        )
    if not set(prefix) <= set(heartbeat.get("prefix_commands", ())):
        raise RuntimeError("Expected prefix command registration is missing.")
    if not set(slash) <= set(heartbeat.get("slash_commands", ())):
        raise RuntimeError("Expected Discord slash command sync is missing.")
    return heartbeat


def cutover(stage, changes, *, preflight, verify, show):
    """Deploy exact source hashes after the caller's offline and live gates.

    preflight must raise if any gate fails and returns whether audio is required.
    verify checks the newly started target identity and all required services.
    """
    prod = release.PRODUCTION
    if not release.available() or prod.resolve() != prod or not changes:
        raise RuntimeError(
            "Full releases must run from the local development checkout."
        )
    path = release.journal_path()
    with release.release_lock(path.parent):
        if path.exists():
            raise RuntimeError("Recover the interrupted release before continuing.")
        # All paths and contents are checked before backup or service mutations.
        for name, (before, after) in changes.items():
            if not release.release_path(name, full=True):
                raise RuntimeError(f"Full release includes a protected file: {name}.")
            if release.digest(release.source_path(stage, name)) != after:
                raise RuntimeError(f"Staged file changed: {name}.")
            target = prod / name
            actual = (
                release.digest(release.source_path(prod, name))
                if target.exists()
                else None
            )
            if target.resolve() != target or actual != before:
                raise RuntimeError(f"Target source changed: {name}.")
        if (stage / "sessions").exists() or any(
            name.startswith("sessions/") for name in release.manifest(stage)
        ):
            raise RuntimeError("Sessions is excluded from the full release.")
        required_audio = preflight()
        backups = path.parent / "actualic_backups"
        if backups.resolve() != backups:
            raise RuntimeError("The cutover backup directory is linked.")
        version = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = backups / f"release-local-{version}"
        backup.mkdir(parents=True)
        release.snapshot(backup / "before-cutover.sqlite3")
        for name, (before, _) in changes.items():
            if before is None:
                continue
            target = backup / "source" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            release.publish(release.source_path(prod, name), target)
            if release.digest(target) != before:
                raise RuntimeError("Source backup failed verification.")
        state = {
            "kind": "full",
            "backup": backup.name,
            "changes": changes,
            "audio": required_audio,
        }
        save_json(backup / "files.json", state)
        save_json(path, state)
        show(f"Verified full release backup {backup.name}.")
        try:
            release.operation("stop")
            if release.run(
                prod,
                "-c",
                "from management.operations import bot_process; raise SystemExit(bool(bot_process()))",
            ):
                raise RuntimeError("The previous bot process did not exit.")
            release.snapshot(backup / "after-stop.sqlite3")
            for name, (before, after) in changes.items():
                target = prod / name
                current = (
                    release.digest(release.source_path(prod, name))
                    if target.exists()
                    else None
                )
                source = release.source_path(stage, name)
                if (
                    target.resolve() != target
                    or current != before
                    or release.digest(source) != after
                ):
                    raise RuntimeError(f"Source changed before cutover: {name}.")
                target.parent.mkdir(parents=True, exist_ok=True)
                release.publish(source, target)
                if release.digest(target) != after:
                    raise RuntimeError(
                        f"Installed file did not match the reviewed hash: {name}."
                    )
            release.operation("start")
            release.wait_ready(required_audio)
            verify()
            release.snapshot()
        except (Exception, KeyboardInterrupt):
            show("Full-release check failed. Restoring the previous working source.")
            release.restore_cutover(backup, changes, required_audio, full=True)
            path.unlink()
            raise RuntimeError(
                "Full release rolled back. Previous source and SQLite verified."
            ) from None
        path.unlink()
        return backup
