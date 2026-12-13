"""Simulated backend for previewing the control centre. Everything here is made up and labelled so."""

from __future__ import annotations

import threading
import time

from management.control_centre.backend import Action, LogLine
from management.control_centre.status import Mood, Snapshot

LOOP = 76.0


class DemoBackend:
    title = "Demo"
    demo = True
    instances = ("production", "beta")
    poll_interval = 0.5

    def __init__(self, tour=True, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.tour = tour
        self.begun = clock()
        self.done = set()
        self.lap = 0
        self.jobs = {}
        self.out = []
        self.focus_hint = None
        self.started = {}
        self.snap = {}
        self._reset()

    # Backend protocol ---------------------------------------------------------------------------

    def snapshots(self):
        with self.lock:
            now = self.clock()
            if self.tour:
                self._run_tour(now)
            self._run_jobs(now)
            for name, snap in self.snap.items():
                begun = self.started.get(name)
                snap.uptime = now - begun if begun is not None else None
                if snap.service == "active" and snap.discord:
                    wobble = (now * (1.7 if name == "beta" else 1.1)) % 10
                    snap.latency_ms = (38 if name == "production" else 52) + abs(wobble - 5) * 3
                    snap.cpu_percent = (2.1 if name == "production" else 3.4) + abs(wobble - 5) * 0.4
                    snap.memory_bytes = (212 if name == "production" else 188) * 1024 * 1024
                else:
                    snap.latency_ms = snap.cpu_percent = snap.memory_bytes = None
            return {name: Snapshot(**vars(snap)) for name, snap in self.snap.items()}

    def logs(self):
        with self.lock:
            lines, self.out = self.out, []
            return lines

    def actions(self):
        return [
            Action("s", "Start", self.start),
            Action("x", "Stop", self.stop),
            Action("r", "Restart", self.restart),
            Action("t", "Run tests", self.run_tests),
            Action("k", "Backup", self.backup),
            Action("n", "Maintenance", self.maintenance),
            Action("d", "Deploy", self.deploy, confirm="DEPLOY",
                   warning="Replaces the selected bot's release and restarts it."),
            Action("z", "Rollback", self.rollback, confirm="ROLLBACK",
                   warning="Restores the previous release and restarts the bot."),
        ]

    # Demo controls ------------------------------------------------------------------------------

    def force(self, name, mood):
        """Put one instance straight into a mood, for previewing it."""
        with self.lock:
            self.tour = False
            self.jobs.pop(name, None)
            snap = self.snap[name]
            self._steady(name)
            if mood == Mood.OFFLINE:
                self._down(name)
            elif mood == Mood.STARTING:
                snap.deploy_step, snap.deploy_progress = "Restarting service", 0.6
            elif mood == Mood.MAINTENANCE:
                snap.maintenance = True
            elif mood == Mood.TESTING:
                snap.tests, snap.tests_done, snap.tests_total = "running", 512, 905
            elif mood == Mood.ERROR:
                snap.tests, snap.tests_done, snap.tests_total = "failed", 905, 905
            elif mood == Mood.LOST:
                snap.reachable = False
            self._log("INFO", name, f"Demo: forced {mood.value}", True)

    def set_tour(self, on):
        with self.lock:
            if on and not self.tour:
                self._reset()
                self.begun = self.clock()
                self.done.clear()
                self.lap = 0
            self.tour = on

    # Actions (run on a worker thread) -----------------------------------------------------------

    def start(self, name, emit):
        with self.lock:
            if self.snap[name].service == "active":
                return f"{name} is already running."
            self._boot(name)
        return f"Starting {name}."

    def stop(self, name, emit):
        with self.lock:
            self.jobs.pop(name, None)
            self._down(name)
            self._log("INFO", name, "Stopped", True)
        return f"{name} stopped."

    def restart(self, name, emit):
        with self.lock:
            self._down(name)
            self._log("INFO", name, "Stopping", False)
            self._boot(name)
        return f"Restarting {name}."

    def run_tests(self, name, emit):
        with self.lock:
            self._tests(name, fail=False)
        return f"Running regression tests on {name}."

    def backup(self, name, emit):
        for step in ("Copying database", "Encrypting archive", "Verifying archive"):
            emit(f"{step}…")
            time.sleep(0.5)
        with self.lock:
            self._log("INFO", name, "Backup verified (demo)", False)
        return f"Backup of {name} verified."

    def maintenance(self, name, emit):
        with self.lock:
            snap = self.snap[name]
            snap.maintenance = not snap.maintenance
            self._log("WARNING", name, f"Maintenance mode {'on' if snap.maintenance else 'off'}", True)
            return f"Maintenance mode {'on' if snap.maintenance else 'off'} for {name}."

    def deploy(self, name, emit):
        with self.lock:
            self._deploy(name, "2026.12.13.1" if name == "production" else "2026.12.13.1-dev")
        return f"Deploying to {name}."

    def rollback(self, name, emit):
        with self.lock:
            self._deploy(name, "2026.12.12.3" if name == "production" else "2026.12.12.2-dev", rollback=True)
        return f"Rolling back {name}."

    # Internals (lock held) ----------------------------------------------------------------------

    def _reset(self):
        now = self.clock()
        self.jobs.clear()
        self.snap = {
            "production": Snapshot("production", service="active", discord=True, version="2026.12.12.3"),
            "beta": Snapshot("beta", service="active", discord=True, version="2026.12.12.2-dev"),
        }
        self.started = {"production": now - 3 * 86400 - 4 * 3600 - 1260, "beta": now - 5 * 3600 - 720}

    def _steady(self, name):
        snap = self.snap[name]
        snap.reachable, snap.service, snap.discord = True, "active", True
        snap.maintenance = False
        snap.tests = snap.tests_done = snap.tests_total = None
        snap.deploy_step = snap.deploy_progress = None
        snap.recent_errors = snap.recent_warnings = 0
        snap.fatal_event = None
        if self.started.get(name) is None:
            self.started[name] = self.clock()

    def _down(self, name):
        snap = self.snap[name]
        snap.service, snap.discord = "inactive", False
        snap.deploy_step = snap.deploy_progress = None
        snap.tests = None
        self.started[name] = None

    def _log(self, level, name, text, significant=False):
        self.out.append(LogLine(time.strftime("%H:%M:%S"), level, name, text, significant))
        if significant:
            self.focus_hint = name

    def _boot(self, name):
        snap = self.snap[name]
        snap.reachable, snap.service, snap.discord = True, "activating", False
        self._log("INFO", name, "Starting", True)
        self.jobs[name] = dict(kind="boot", begun=self.clock(), seconds=3.5)

    def _tests(self, name, fail):
        snap = self.snap[name]
        snap.tests, snap.tests_done, snap.tests_total = "running", 0, 905
        self._log("INFO", name, "Regression tests started", True)
        self.jobs[name] = dict(kind="tests", begun=self.clock(), seconds=7.0, fail=fail)

    def _deploy(self, name, version, rollback=False):
        snap = self.snap[name]
        snap.deploy_step, snap.deploy_progress = "Preparing release", 0.0
        self._log("INFO", name, "Rollback started" if rollback else f"Deploy of {version} started", True)
        self.jobs[name] = dict(kind="deploy", begun=self.clock(), seconds=11.0, version=version)

    def _run_jobs(self, now):
        for name, job in list(self.jobs.items()):
            snap = self.snap[name]
            k = min(1.0, (now - job["begun"]) / job["seconds"])
            if job["kind"] == "tests":
                snap.tests_done = int(905 * k)
                if k >= 1:
                    del self.jobs[name]
                    if job["fail"]:
                        snap.tests = "failed"
                        snap.tests_done = 871
                        self._log("ERROR", name, "Regression tests failed: 3 of 905", True)
                    else:
                        snap.tests = "passed"
                        self._log("INFO", name, "Regression tests passed: 905 of 905", True)
            elif job["kind"] == "boot":
                if k >= 1:
                    del self.jobs[name]
                    self._steady(name)
                    self.started[name] = now
                    self._log("INFO", name, "Connected", True)
            elif job["kind"] == "deploy":
                steps = ((0.0, "Uploading release"), (0.18, "Running 822 regression tests"),
                         (0.62, "Restarting service"), (0.82, "Waiting for Discord"))
                step = [label for start, label in steps if k >= start][-1]
                if step != snap.deploy_step:
                    self._log("INFO", name, step, False)
                snap.deploy_step, snap.deploy_progress = step, k
                if k >= 1:
                    del self.jobs[name]
                    self._steady(name)
                    snap.version = job["version"]
                    self.started[name] = now
                    self._log("INFO", name, f"Connected on {job['version']}", True)

    def _run_tour(self, now):
        elapsed = now - self.begun
        lap = int(elapsed // LOOP)
        if lap != self.lap:
            self.lap = lap
            self.done.clear()
            self._reset()
            self._log("INFO", None, "Demo tour restarted", False)
        at = elapsed % LOOP
        script = (
            (5, lambda: self._tests("beta", fail=False)),
            (16, lambda: self._deploy("production", "2026.12.13.1")),
            (30, lambda: self._warn("production", 1)),
            (31.5, lambda: self._warn("production", 2)),
            (33, lambda: self._warn("production", 3)),
            (36, lambda: self._tests("beta", fail=True)),
            (47, lambda: self._maint("beta", True)),
            (54, lambda: self._lost("production")),
            (61, lambda: self._offline("production")),
            (66, lambda: self._boot("production")),
            (72, lambda: self._maint("beta", False)),
        )
        for index, (when, event) in enumerate(script):
            if at >= when and index not in self.done:
                self.done.add(index)
                event()

    def _warn(self, name, count):
        self.snap[name].recent_warnings = count
        self._log("WARNING", name, "Discord rate limit hit; retrying", count == 1)

    def _maint(self, name, on):
        snap = self.snap[name]
        snap.tests = None
        snap.maintenance = on
        self._log("WARNING", name, f"Maintenance mode {'on' if on else 'off'}", True)

    def _lost(self, name):
        self.snap[name].reachable = False
        self.snap[name].recent_warnings = 0
        self._log("ERROR", name, "Status heartbeat missed; host not answering", True)

    def _offline(self, name):
        self.snap[name].reachable = True
        self._down(name)
        self._log("INFO", name, "Stopped", True)
