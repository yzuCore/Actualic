"""Local process identity, bounded operational logs and bot heartbeat."""

import asyncio
import atexit
from collections import Counter
import hashlib
import logging
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
import math
import os
from pathlib import Path
from queue import SimpleQueue
import re
import signal
from tempfile import gettempdir
import time
import uuid

import psutil
from core import metrics, supervisor
from core.diagnostic_events import parse_event, record_failure
from core.modules import FAILED as MODULE_FAILED, known_modules
from core.paths import ROOT, RUNTIME
from database.json_files import save_json

STATUS = RUNTIME / "status.json"
LOG = RUNTIME / "console.log"
EVENT_AREAS = {"community": "Community", "dashboard": "Dashboard", "database": "Storage",
               "lastfm": "Last.fm", "moderation": "Moderation", "security": "Security"}


def control_folder(root):
    key = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()[:24]
    if os.name != "nt":
        return Path.home() / ".local/state/actualic/control" / key
    return (
        Path(os.getenv("LOCALAPPDATA") or gettempdir()) / "Actualic" / "control" / key
    )


def lock_instance():

    RUNTIME.mkdir(exist_ok=True)
    handle = (RUNTIME / "instance.lock").open("a+b")
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise SystemExit("Another Actualic instance is running.") from None
    return handle


def gateway_event(record):
    """Why Discord's connection changed, in our own words. Its messages can hold a session ID."""
    message, args = str(record.msg), record.args if isinstance(record.args, tuple) else ()
    if "heartbeat blocked" in message and len(args) > 1 and isinstance(args[1], (int, float)):
        return f"Discord heartbeat blocked for {args[1]:.0f} seconds"
    if "websocket is" in message and "behind" in message:
        return "Discord connection is falling behind"
    if "stopped responding to the gateway" in message:
        return "Discord stopped answering; reconnecting"
    if "session has been invalidated" in message:
        return "Discord ended the session; signing in again"
    if "successfully RESUMED" in message:
        return "Discord connection resumed"
    if message.startswith("Attempting a reconnect") and record.exc_info and record.exc_info[1]:
        error = record.exc_info[1]
        code = getattr(error, "code", None)
        name = type(error).__name__
        if re.fullmatch(r"[A-Za-z_]\w{0,47}", name):
            return f"Connection lost: {name}{f' {code}' if type(code) is int else ''}"
    return "Discord event"


class SafeEvents(logging.Formatter):
    """Allowlist event labels. Never persist message arguments, URLs or tracebacks."""

    def format(self, record):
        area = EVENT_AREAS.get(record.name.partition(".")[0], "Application")
        if record.name == "core.command_input" or record.name == "actualic.lifecycle":
            message = record.args[0] if record.msg == "%s" and isinstance(record.args, tuple) and len(record.args) == 1 else None
            if isinstance(message, str) and parse_event(message):
                return f"{self.formatTime(record)} {logging.getLevelName(record.levelno)} {message}"
        event = (
            record.msg
            if record.name == "actualic.lifecycle"
            and record.msg
            in (
                "Starting",
                "Connected",
                "Disconnected",
                "Stopping",
                "Stopped",
                "Startup failed",
                "Dashboard bind failed",
                "Dashboard origin invalid",
                "Maintenance on",
                "Maintenance off",
                "Slash commands synced",
                "Slash command sync failed; trying again later",
            )
            else (
                gateway_event(record)
                if record.name.startswith("discord.")
                else f"{area} warning (details withheld)" if record.levelno >= logging.WARNING else f"{area} activity"
            )
        )
        if record.name == "actualic.diagnostics" and record.msg in (
            "Diagnostic access denied",
            "Diagnostics disabled",
            "Diagnostic rate limited",
            "Diagnostics enabled",
            "Diagnostic expression blocked",
            "Diagnostic expression rejected",
            "Diagnostic expression timed out",
            "Diagnostic expression completed",
            "Diagnostic command failed",
        ):
            event = record.msg
        if record.name == "actualic.supervisor":
            event = supervisor.plain_message(record) or event
        if record.name == "community.music" and record.msg == "Disconnected from Discord; Lavalink cleanup unavailable":
            event = record.msg
        if record.name == "actualic.modules" and record.msg == MODULE_FAILED:
            # Only a title from the code is kept, never anything else in the record.
            event = next((record.msg % title for title in (module.title for module in known_modules())
                          if record.args == (title,)), event)
        if record.name == "core.command_input" and record.msg == "Command failed: %s (%s).":
            if isinstance(record.args, tuple) and len(record.args) == 2:
                command, error_type = record.args
                if command in ("panel", "play", "music", "disconnect"):
                    if isinstance(error_type, str) and error_type.isascii() and error_type.isidentifier() and len(error_type) <= 48:
                        event = f"Command failed: {command} ({error_type})."
        return (
            f"{self.formatTime(record)} {logging.getLevelName(record.levelno)} {event}"
        )


def start_logging():
    handler = RotatingFileHandler(LOG, maxBytes=262144, backupCount=2, encoding="utf-8")
    # A thread writes the file, so a slow disk can't hold up the bot. Lines are cleaned before they're queued.
    lines = QueueHandler(SimpleQueue())
    lines.setFormatter(SafeEvents())
    writer = QueueListener(lines.queue, handler)
    writer.start()
    atexit.register(writer.stop)
    logging.getLogger().addHandler(lines)
    logging.getLogger().setLevel(logging.INFO)
    return writer


def online(bot):
    """Whether Discord is really connected. is_ready() stays true after the connection drops."""
    return bool(bot.is_ready() and not bot.is_closed() and math.isfinite(bot.latency))


def server_details(guild):
    member = guild.me
    joined = member.joined_at if member else None
    return dict(
        name=guild.name,
        id=guild.id,
        owner=guild.owner_id,
        members=guild.member_count,
        joined=joined.date().isoformat() if joined else None,
    )


async def apply_maintenance_request(bot, logger, runtime=None):
    """Apply a request from management.maintenance. Returns the new state, or None if there was none."""
    from management.maintenance import take_request

    state = getattr(bot, "feature_state", None)
    if state is None:
        return None
    wanted = await asyncio.to_thread(take_request, runtime or RUNTIME)
    if wanted is None:
        return None
    before = bool(state.data.get("maintenance"))
    try:
        now = await state.set_maintenance(wanted["on"], wanted["reason"], wanted["only_if"])
    except (OSError, RuntimeError) as error:
        from types import SimpleNamespace

        record_failure(SimpleNamespace(name="maintenance"), error, "persist", surface="system", logger=logger)
        return None
    if now != before:
        logger.info("Maintenance on" if now else "Maintenance off")
    return now


def stop_frozen():
    """End a frozen process so systemd starts a new one. Nothing on the event loop can be asked to."""
    time.sleep(1)  # Let the log thread write why.
    os._exit(75)


def close_on_stop_signal(bot, logger):
    """systemd stops the bot with SIGTERM, which would otherwise end it without saving or leaving voice."""
    def stopping():
        if getattr(bot, "stopping", None) is None:
            logger.info("Stopping")
            bot.stopping = asyncio.create_task(bot.close())

    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stopping)
    except (NotImplementedError, RuntimeError, ValueError):
        pass  # Windows has no such signal; the console asks through a file instead.


def install_monitor(bot):
    identity = uuid.uuid4().hex
    process = psutil.Process()
    controls = control_folder(ROOT)
    controls.mkdir(parents=True, exist_ok=True)
    request = controls / f"stop-{identity}"
    logger = logging.getLogger("actualic.lifecycle")

    async def monitor():
        jobs = supervisor.Supervisor(bot)
        close_on_stop_signal(bot, logger)
        watchdog = supervisor.Watchdog(
            asyncio.get_running_loop(), stop_process=stop_frozen if supervisor.under_systemd() else None
        ).start()
        try:
            while not bot.is_closed():
                if request.exists():
                    request.unlink()
                    logger.info("Stopping")
                    await bot.close()
                    return
                await apply_maintenance_request(bot, logger)
                jobs.check()
                ready = online(bot)
                modes = {
                    key: dict(
                        Counter(bot.protection.config(g.id)[key] for g in bot.guilds)
                    )
                    for key in ("antinuke", "automod", "recovery", "raid_mode")
                }
                latency = bot.latency
                metrics.memory(process.memory_info().rss)
                await asyncio.to_thread(
                    save_json,
                    STATUS,
                    dict(
                        pid=process.pid,
                        created=process.create_time(),
                        instance=identity,
                        updated=time.time(),
                        ready=ready,
                        maintenance=bool(
                            getattr(getattr(bot, "feature_state", None), "data", {}).get(
                                "maintenance"
                            )
                        ),
                        maintenance_reason=getattr(
                            getattr(bot, "feature_state", None), "maintenance_reason", None
                        ),
                        bot_id=str(bot.user.id) if bot.user else None,
                        prefix_commands=sorted(
                            c.qualified_name for c in bot.walk_commands()
                        ),
                        slash_commands=sorted(getattr(bot, "release_synced_slash", ())),
                        servers=len(bot.guilds),
                        server_list=(
                            [server_details(g) for g in bot.guilds if not g.unavailable]
                            if ready
                            else []
                        ),
                        protection=modes,
                        metrics=metrics.snapshot(),
                        jobs=jobs.report(),
                        slash_synced=hasattr(bot, "release_synced_slash"),
                        latency=round(latency * 1000) if ready and math.isfinite(latency) else None,
                    ),
                )
                await metrics.measure_loop_delay(2)
        finally:
            watchdog.stop()
            logger.info("Stopped")

    async def ready():
        logger.info("Connected")

    async def disconnected():
        logger.info("Disconnected")

    bot.add_listener(ready, "on_ready")
    bot.add_listener(disconnected, "on_disconnect")
    return monitor
