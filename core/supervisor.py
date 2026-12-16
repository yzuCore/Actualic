"""Looks after the bot's own background jobs, and notices when the whole bot has frozen.

discord.py stops a repeating job for good when it meets an error it doesn't expect. The supervisor
starts it again, waiting longer each time, and reports any job that is down.
"""

import asyncio
import logging
import os
from pathlib import Path
import re
import sys
from threading import Event, Thread, get_ident
from time import monotonic

from discord.ext import tasks

from core.paths import ROOT

LOG = logging.getLogger("actualic.supervisor")
CHECK_EVERY = 30
WAITS = (30, 120, 600, 3600)  # seconds before each new attempt at the same job
SETTLED = 3600  # a job that has run this long since its last failure starts again from the shortest wait

# management/monitor.py only writes these messages to the log, and only with plain names and numbers in them.
JOB_STOPPED = "Background job stopped: %s (%s)"
JOB_RESTARTED = "Background job started again: %s"
FROZEN = "Not responding for %s seconds, at %s"
RECOVERED = "Responding again after %s seconds"
GIVING_UP = "Frozen for %s seconds; stopping so the service can restart"
MESSAGES = {JOB_STOPPED, JOB_RESTARTED, FROZEN, RECOVERED, GIVING_UP}
PLAIN = re.compile(r"[\w./ -]{1,120}")


def plain_message(record):
    """The finished message when it holds only a name from the code, or None."""
    args = record.args if isinstance(record.args, tuple) else (record.args,)
    if record.msg not in MESSAGES or not all(PLAIN.fullmatch(str(arg)) for arg in args):
        return None
    return record.msg % args


def job_name(loop):
    return f"{loop.coro.__module__}.{loop.coro.__name__}"


def repeating_jobs(bot):
    """Every repeating job on the bot, its cogs and its feature services."""
    holders = [bot, *getattr(bot, "cogs", {}).values()]
    holders += [value for value in vars(bot).values()
                if type(value).__module__.partition(".")[0] in {"community", "security", "lastfm", "moderation", "utilities"}]
    seen = set()
    for holder in holders:
        for value in list(getattr(holder, "__dict__", {}).values()):
            if isinstance(value, tasks.Loop) and id(value) not in seen:
                seen.add(id(value))
                yield value


class Supervisor:
    def __init__(self, bot, *, clock=monotonic):
        self.bot, self.clock = bot, clock
        self.checked = None
        self.attempts = {}  # job name: (times started again, when it last stopped, when to try next)
        self.down = {}

    def check(self):
        """Start again any job that failed. Cheap enough to call on every heartbeat."""
        now = self.clock()
        if self.checked is not None and now - self.checked < CHECK_EVERY:
            return
        self.checked = now
        for loop in list(repeating_jobs(self.bot)):
            name = job_name(loop)
            if not loop.failed() or loop.is_running():
                self.down.pop(name, None)
                continue
            count, stopped, due = self.attempts.get(name, (0, None, now))
            if name not in self.down:
                if stopped is not None and now - stopped > SETTLED:
                    count = 0
                task = loop.get_task()
                error = task.exception() if task and task.done() and not task.cancelled() else None
                self.down[name] = type(error).__name__ if error else "Unknown"
                due = now + WAITS[min(count, len(WAITS) - 1)]
                LOG.error(JOB_STOPPED, name, self.down[name])
            if now >= due:
                count += 1
                loop.start()
                self.down.pop(name)
                LOG.warning(JOB_RESTARTED, name)
                stopped = now
            self.attempts[name] = (count, stopped if stopped is not None else now, due)
        self.start_workers()

    def start_workers(self):
        """The Last.fm import isn't a repeating job, but it stops in the same way."""
        service = getattr(self.bot, "lastfm_service", None)
        worker = getattr(service, "sync_worker", None)
        if worker is not None and worker.done() and not worker.cancelled():
            LOG.warning(JOB_RESTARTED, "lastfm.sync_worker")
            service.start_sync_worker()

    def report(self):
        """For the status file: names from the code and counts, nothing else."""
        return {"down": dict(self.down), "restarts": sum(count for count, *_ in self.attempts.values())}


def where(thread, root=ROOT):
    """The line of Actualic's own code a thread is on, such as community/music.py line 12 in sweep."""
    frame, nearest = sys._current_frames().get(thread), "an unknown place"
    while frame is not None:
        path = Path(frame.f_code.co_filename)
        if path.is_relative_to(root) and ".venv" not in path.parts:
            return f"{path.relative_to(root).as_posix()} line {frame.f_lineno} in {frame.f_code.co_name.strip('<>')}"
        if nearest == "an unknown place":
            nearest = f"{path.name} line {frame.f_lineno}"
        frame = frame.f_back
    return nearest


class Watchdog:
    """A thread that asks the event loop to answer. It sees a freeze that nothing on the loop could.

    Missed answers are counted, not timed, so a server that was paused and resumed isn't called frozen.
    """

    def __init__(self, loop, *, every=5, notice=3, give_up=36, stop_process=None):
        self.loop, self.every, self.notice, self.give_up = loop, every, notice, give_up
        self.stop_process = stop_process
        self.answered, self.stopped = Event(), Event()
        self.thread_id = get_ident()
        self.missed = 0

    def start(self):
        self.ask()
        Thread(target=self.run, name="actualic-watchdog", daemon=True).start()
        return self

    def stop(self):
        self.stopped.set()

    def ask(self):
        self.answered.clear()
        self.loop.call_soon_threadsafe(self.answered.set)

    def run(self):
        while not self.stopped.wait(self.every):
            try:
                self.step()
            except RuntimeError:
                return  # The loop has closed: the bot is stopping.

    def step(self):
        if self.answered.is_set():
            if self.missed >= self.notice:
                LOG.warning(RECOVERED, self.missed * self.every)
            self.missed = 0
            self.ask()
            return
        self.missed += 1
        if self.missed == self.notice:
            LOG.error(FROZEN, self.missed * self.every, where(self.thread_id))
        if self.missed == self.give_up and self.stop_process:
            LOG.critical(GIVING_UP, self.missed * self.every)
            self.stop_process()


def under_systemd():
    """Only there is something waiting to start the bot again."""
    return bool(os.getenv("INVOCATION_ID")) and os.name != "nt"


async def finish(step, seconds=5):
    """Run one closing step. One that fails or hangs must not keep the rest from running."""
    try:
        async with asyncio.timeout(seconds):
            await step
    except (Exception, asyncio.CancelledError) as error:
        current = asyncio.current_task()
        if isinstance(error, asyncio.CancelledError) and current and current.cancelling():
            raise
        if not isinstance(error, asyncio.CancelledError):
            LOG.warning(JOB_STOPPED, "closing", type(error).__name__)
