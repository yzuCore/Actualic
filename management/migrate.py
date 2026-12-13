"""Relocate older local installations, only while the legacy bot is offline."""

from contextlib import closing
from pathlib import Path
import sqlite3

import psutil

from database.storage import DATABASE, STATE_FILES


def legacy_running(root):
    script = root / "actualic_debugged_updates.py"
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() not in {
            "python.exe",
            "pythonw.exe",
            "python3",
            "python",
        }:
            continue
        try:
            argv = p.cmdline()
            if any(
                Path(arg).name == script.name
                and (Path(p.cwd()) / arg).resolve() == script
                for arg in argv[1:]
            ):
                return True
        except psutil.NoSuchProcess, psutil.AccessDenied:
            continue
    return False


def companions(root):
    return [root / (DATABASE + suffix) for suffix in ("-wal", "-shm", "-journal")]


def settle_database(root):
    """Fold leftover WAL or journal files into the database, as SQLite's own recovery does.

    A read-only connection (backups, health checks) that closes last leaves empty WAL
    files behind. Only runs when the legacy bot is offline, and checks integrity first."""
    database = root / DATABASE
    if not any(path.exists() for path in companions(root)) or not database.is_file():
        return
    if legacy_running(root):
        raise RuntimeError("Close the legacy bot before moving its data.")
    with closing(sqlite3.connect(database, timeout=5)) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("The database failed its integrity check. Restore a verified backup first.")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def relocate(root):
    pairs = [
        (root / name, root / "config" / name)
        for name in (".env", "release_notes.json", "update_config.json")
    ]
    pairs += [(root / name, root / "legacy" / name) for name in STATE_FILES]
    pairs += [(root / "json/data.json", root / "legacy/json/data.json")]
    pairs += [
        (root / name, root / "runtime" / name)
        for name in (DATABASE, "actualic_backups")
    ]
    todo = [(src, dst) for src, dst in pairs if src.exists()]
    if todo and legacy_running(root):
        raise RuntimeError("Close the legacy bot before moving its data.")
    settle_database(root)
    if any(path.exists() for path in companions(root)):
        raise RuntimeError(
            "SQLite companion files found. Close the old bot and recover/checkpoint its database before moving it."
        )
    for src, dst in todo:
        if dst.exists() or src.resolve() != src or dst.resolve() != dst:
            raise RuntimeError(
                f"Review conflicting or linked paths for {src.name} before migration."
            )
    for src, dst in todo:
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
    (root / "runtime").mkdir(exist_ok=True)
