"""Fixed local operations shared by the Rich console and Windows launchers."""

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

import psutil
from core.paths import CONFIG, ROOT, RUNTIME
from database.database_backups import backup, checked
from database.storage import DATABASE
from management import audio_node
from management.monitor import STATUS, control_folder


def heartbeat():
    try:
        data = json.loads(STATUS.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except OSError, ValueError:
        return {}


def bot_process():
    for p in psutil.process_iter(["name"]):
        if not re.fullmatch(
            r"pythonw?(?:3(?:\.[0-9]+)?)?(?:\.exe)?", p.info["name"] or "", re.I
        ):
            continue
        try:
            argv = p.cmdline()
            if (
                len(argv) == 2
                and (Path(p.cwd()) / argv[1]).resolve() == ROOT / "bot.py"
            ):
                return p
        except psutil.NoSuchProcess, psutil.AccessDenied, OSError:
            continue
    return None


def start():
    if bot_process():
        try:
            started = audio_node.start()
        except (RuntimeError, OSError) as error:
            return f"Bot running. Music unavailable ({type(error).__name__}). Check Java, port 2334 and LAVALINK_PASSWORD."
        return "Bot running. Audio server started." if started else "Already running."
    try:
        started = audio_node.start()
    except (RuntimeError, OSError) as error:
        # Music is optional. Other modules can operate while the node is offline.
        return f"{_launch_bot()} Music unavailable ({type(error).__name__}). Check Java, port 2334 and LAVALINK_PASSWORD."
    try:
        return _launch_bot()
    except Exception:
        if started:
            audio_node.stop()
        raise


def _launch_bot():
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "bot.py")],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        code = proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return "Process started. The dashboard shows when Discord connects."
    raise RuntimeError(
        f"Startup exited with code {code}. Open Logs in the management console for the recorded startup error."
    )


def matching(p, info):
    return info.get("pid") == p.pid and info.get("created") == p.create_time()


def stop():
    p = bot_process()
    if not p:
        audio_node.stop()
        return "Already stopped."
    info = heartbeat()
    nonce = info.get("instance", "")
    if (
        matching(p, info)
        and isinstance(nonce, str)
        and re.fullmatch("[0-9a-f]{32}", nonce)
    ):
        (control_folder(ROOT) / ("stop-" + nonce)).touch()
        try:
            p.wait(8)
            audio_node.stop()
            return "Stopped."
        except psutil.TimeoutExpired:
            pass
    # Check the current executable arguments again before terminating a stalled startup.
    if bot_process() == p:
        p.terminate()
    p.wait(5)
    audio_node.stop()
    return "Stopped."


def fresh_heartbeat(p, info):
    return matching(p, info) and 0 <= time.time() - info.get("updated", 0) < 15


def connected_servers():
    p = bot_process()
    if not p:
        return "Actualic is offline.", []
    info = heartbeat()
    if not fresh_heartbeat(p, info) or not info.get("ready"):
        return "Waiting for a current Discord connection.", []
    if "server_list" not in info:
        return "Restart the bot to enable the connected servers view.", []
    rows = sorted(
        info["server_list"], key=lambda row: (row["name"].casefold(), row["id"])
    )
    return ("Connected servers" if rows else "No available servers."), rows


def stats():
    p = bot_process()
    if p is None:
        return {"Process": "Offline"}
    info = heartbeat()
    fresh = fresh_heartbeat(p, info)
    rows = {
        "Process": (
            "Connected"
            if fresh and info.get("ready")
            else "Running · waiting for Discord or heartbeat"
        ),
        "Uptime": str(int(time.time() - p.create_time())) + " s",
        "CPU / RAM": f"{p.cpu_percent(0.15):.1f}% / {p.memory_info().rss/1048576:.1f} MiB",
    }
    if fresh and info.get("ready"):
        rows.update(
            {
                "Latency": (
                    f"{info['latency']} ms"
                    if info.get("latency") is not None
                    else "Pending"
                ),
                "Servers": str(info["servers"]),
            }
        )
        for name, label in (("command", "Command p95"), ("sqlite", "SQLite p95")):
            stats = info.get("metrics", {}).get(name, {})
            if stats:
                rows[label] = f"{stats['p95_ms']} ms · {stats['samples']} samples"
        delay = info.get("metrics", {}).get("loop_delay", {})
        if delay:
            rows["Event loop delay"] = f"{delay['p95_ms']} ms p95 · {delay['max_ms']} ms longest"
        jobs = info.get("jobs")
        if isinstance(jobs, dict):
            down = ", ".join(jobs.get("down") or {})
            rows["Background jobs"] = f"Stopped: {down}" if down else "All running"
        if info.get("slash_synced") is False:
            rows["Slash commands"] = "Waiting to sync with Discord"
        memory = info.get("metrics", {}).get("memory", {})
        if memory:
            first, peak = (memory[key] / 1048576 for key in ("first", "peak"))
            rows["Memory since start"] = f"{first:.1f} MiB at start · {peak:.1f} MiB highest"
        for key, label in (
            ("antinuke", "Anti-nuke"),
            ("automod", "Automod"),
            ("recovery", "Recovery"),
            ("raid_mode", "Join alerts"),
        ):
            modes = info.get("protection", {}).get(key, {})
            rows[label] = (
                ", ".join(f"{mode}: {count}" for mode, count in modes.items())
                or "No servers"
            )
    return rows


def diagnostics():
    rows = {
        "Python": sys.version.split()[0],
        "Bot file": "Present" if (ROOT / "bot.py").is_file() else "Missing",
        "Configuration": "Present" if (CONFIG / ".env").is_file() else "No .env file",
    }
    db = RUNTIME / DATABASE
    if db.exists():
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            checked(conn)
        rows["SQLite"] = "Integrity check passed"
    else:
        rows["SQLite"] = "Awaiting first startup"
    backups = RUNTIME / "actualic_backups"
    candidates = [
        *backups.glob("actualic-*.sqlite3"),
        *backups.glob("manual-*.sqlite3"),
        *backups.glob("release-*/before-cutover.sqlite3"),
    ]
    dated = []
    for path in candidates:
        try:
            dated.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue
    latest = max(dated)[1] if dated else None
    pending = RUNTIME / "pending_moderation"
    rows["Moderation journal"] = (
        f"{sum(1 for _ in pending.glob('*.json'))} pending · "
        f"{sum(1 for _ in pending.glob('*.intent'))} need audit log review"
    )
    rows["Private Lavalink"] = "Running" if audio_node.process() else "Stopped"
    rows["Latest backup"] = str(latest.relative_to(backups)) if latest else "None yet"
    return rows


def backup_today():
    path = backup(RUNTIME, datetime.now(timezone.utc).date(), manual=True)
    return f"Verified backup saved to {path}."
