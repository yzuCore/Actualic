import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import sqlite3
import tempfile

from discord.ext import tasks
from database.storage import DATABASE
from core import metrics

log = logging.getLogger(__name__)


def checked(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("SQLite integrity check failed")
    if db.execute("PRAGMA user_version").fetchone() != (1,):
        raise RuntimeError("Unexpected Actualic database version")
    db.execute("SELECT collection, record_key, value FROM state LIMIT 0")


def backup(root, day, *, manual=False):
    folder = root / "actualic_backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    final = folder / f"actualic-{day.isoformat()}.sqlite3"
    if manual:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%S.%fZ")
        final = folder / f"manual-{stamp}.sqlite3"
    with closing(
        sqlite3.connect((root / DATABASE).as_uri() + "?mode=ro", uri=True)
    ) as source:
        checked(source)
        if final.exists():
            try:
                with closing(
                    sqlite3.connect(final.as_uri() + "?mode=ro", uri=True)
                ) as existing:
                    checked(existing)
                return final
            except sqlite3.DatabaseError, RuntimeError:
                pass  # Replace today's damaged copy only after verifying its replacement.
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".tmp", delete=False) as f:
            staging = Path(f.name)
        try:
            with closing(sqlite3.connect(staging)) as target:
                source.backup(target, pages=128)
                checked(target)
            staging.replace(final)
        finally:
            staging.unlink(missing_ok=True)
    copies = sorted(
        folder.glob("actualic-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].sqlite3")
    )
    for group in (copies, sorted(folder.glob("manual-*.sqlite3"))):
        for old in group[:-7]:
            old.unlink(missing_ok=True)
    return final


def install_backups(bot, root):
    @tasks.loop(hours=6)
    async def maintain():
        from database.cases import CASE_HISTORY_RETENTION_DAYS, prune_case_history

        success = True
        try:
            cutoff = datetime.now(timezone.utc) - timedelta(
                days=CASE_HISTORY_RETENTION_DAYS
            )
            await asyncio.to_thread(prune_case_history, root, cutoff.isoformat())
        except OSError, RuntimeError, sqlite3.Error:
            success = False
            log.warning("Case edit history retention could not run.")
        try:
            await asyncio.to_thread(backup, root, datetime.now(timezone.utc).date())
        except sqlite3.Error, RuntimeError, OSError:
            success = False
            log.exception("Actualic database check or backup failed")
        metrics.event(
            "database_maintenance_success" if success else "database_maintenance_error"
        )

    @tasks.loop(seconds=60)
    async def recover():
        from database.data_manager import recover_actions

        try:
            failed = await asyncio.to_thread(recover_actions, root)
        except OSError, RuntimeError, sqlite3.Error:
            failed = True
            log.warning("Could not read the moderation recovery queue.")
        metrics.event(
            "moderation_recovery_error" if failed else "moderation_recovery_success"
        )

    async def ready():
        if not recover.is_running():
            recover.start()
        if not maintain.is_running():
            maintain.start()

    bot.moderation_recovery = recover
    bot.database_maintenance = maintain
    bot.add_listener(ready, "on_ready")
