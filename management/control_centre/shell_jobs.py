"""Background jobs for the shell: end a line with & to run it, then use jobs, fg and cancel.

Each job has its own shell, so its variables, pipes and chosen bot can't mix with what you type meanwhile.
Nobody is watching a job, so it follows the same rule as a script: it can't answer a typed confirmation.
"""

from __future__ import annotations

import threading
import time
from collections import deque

from rich.text import Text

from management.control_centre.palette import AMBER, DIM, GREEN
from management.control_centre.status import duration

MAX_RUNNING = 5
MAX_KEPT = 20
MAX_OUTPUT = 2000


class JobHost:
    """Keeps a job's output until someone looks. The bot it works on is fixed when it starts."""

    def __init__(self, host, job):
        self.host, self.job, self.bot = host, job, host.selected()

    def __getattr__(self, name):
        return getattr(self.host, name)

    def write(self, renderable):
        with self.job.lock:
            self.job.output.append(renderable)
            if self.job.followed:
                self.host.write(renderable)

    def selected(self):
        return self.bot

    def select(self, name):
        self.bot = name

    def clear(self):
        pass

    close = clear


class Job:
    def __init__(self, number, line):
        self.number, self.line = number, line
        self.output, self.lock = deque(maxlen=MAX_OUTPUT), threading.RLock()
        self.followed, self.state, self.shell, self.thread = False, "running", None, None
        self.started, self.ended = time.monotonic(), None

    def row(self):
        seconds = (self.ended or time.monotonic()) - self.started
        row = Text(f"[{self.number}] ", style=DIM)
        row.append(f"{self.state:<10}", style={"running": GREEN, "done": DIM}.get(self.state, AMBER))
        row.append(f"{duration(seconds):<10}", style=DIM)
        row.append(self.line)
        return row


class Jobs:
    """The shell's jobs. Shell supplies the rest."""

    def start_jobs(self):
        self.jobs, self.job_count, self.following, self.in_job = [], 0, None, False

    def running_jobs(self):
        return [job for job in self.jobs if job.state == "running"]

    def start_job(self, line):
        if self.in_job or self.scripts or self.depth:
            self.complain("& works on a line you type yourself, not inside a script or another job.")
            return False
        if len(self.running_jobs()) >= MAX_RUNNING:
            self.complain(f"{MAX_RUNNING} jobs are already running. Type jobs to see them, or cancel one.")
            return False
        self.job_count += 1
        job = Job(self.job_count, line)
        shell = job.shell = type(self)(self.backend, JobHost(self.host, job), self.root, self.runtime)
        shell.home, shell.aliases, shell.variables = self.home, dict(self.aliases), dict(self.variables)
        shell.in_job = True
        self.jobs = [*self.jobs, job]
        while len(self.jobs) > MAX_KEPT:
            self.jobs.remove(next(old for old in self.jobs if old.state != "running"))
        job.thread = threading.Thread(target=self.work, args=(job,), name=f"shell-job-{job.number}", daemon=True)
        job.thread.start()
        self.note(f"[{job.number}] started. Type jobs to check it or fg {job.number} to watch it.")
        return True

    def work(self, job):
        worked = False
        try:
            worked = job.shell.execute(job.line)
        finally:
            with job.lock:
                job.ended = time.monotonic()
                job.state = "cancelled" if job.shell.cancelled else "done" if worked else "failed"
                told = job.followed
            if not told:
                try:
                    self.host.write(job.row())
                except Exception:
                    pass  # The control centre closed first.

    def find_job(self, args):
        if len(args) > 1 or (args and not args[0].lstrip("%").isdigit()):
            raise LookupError("Give one job number, such as 1. Type jobs to list them.")
        if args:
            job = next((job for job in self.jobs if job.number == int(args[0].lstrip("%"))), None)
        else:
            job = next(iter([*reversed(self.running_jobs()), *reversed(self.jobs)]), None)
        if job is None:
            raise LookupError("There's no job with that number." if args else "No jobs yet. End a line with & to start one.")
        return job

    def list_jobs(self, args):
        for job in self.jobs:
            self.say(job.row())
        if not self.jobs:
            self.note("No jobs yet. End a line with & to start one, such as: tests &")

    def foreground(self, args):
        job = self.find_job(args)
        self.note(f"[{job.number}] {job.line}")
        with job.lock:
            for renderable in job.output:
                self.host.write(renderable)
            job.followed, self.following = True, job
        try:
            while job.thread.is_alive():
                job.thread.join(0.1)
        except KeyboardInterrupt:
            self.note(f"[{job.number}] is still running in the background.")
            return
        finally:
            with job.lock:
                job.followed, self.following = False, None
        self.note(job.row())
        self.failed = job.state == "failed"

    def stop_job(self, job):
        job.shell.cancel()
        return True

    def cancel_job(self, args):
        job = self.find_job(args)
        if job.state != "running":
            return self.complain(f"[{job.number}] has already finished.")
        self.stop_job(job)
        self.note(f"Stopping [{job.number}]. A bot action that has begun finishes first.")

    def stop_jobs(self):
        for job in self.running_jobs():
            self.stop_job(job)

    def wait_for_jobs(self):
        for job in self.running_jobs():
            job.thread.join()

    def add_jobs(self, Command):
        self.add(Command("jobs", "What's running in the background", self.list_jobs, "<command> &  then  jobs", "Shell"))
        self.add(Command("fg", "Watch a job until it finishes", self.foreground, "fg [number]", "Shell"))
        self.add(Command("cancel", "Stop a job", self.cancel_job, "cancel [number]", "Shell"))
