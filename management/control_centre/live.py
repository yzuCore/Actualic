"""Real backends: the bot on this PC and the deployed VPS instances.

Both reuse the existing console operations unchanged, so permissions, release checks and typed
confirmations stay where they already are. Nothing here writes bot data.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import psutil

from management.control_centre.backend import Action, Back, LogLine
from management.control_centre.release_guard import prepare_update, release_version
from management.control_centre.status import CONNECT_GRACE, FATAL_EVENTS, Snapshot

WINDOW = 600  # seconds of errors and warnings that count towards the card's health
LIFECYCLE = frozenset({"Starting", "Connected", "Disconnected", "Stopping", "Stopped", *FATAL_EVENTS})
READ_TIMEOUT = 8
LEGACY_FAILURES = "Recent failures (types only)"
TIMED_FAILURES = "Recent failures (UTC times and types)"


def clock():
    return time.strftime("%H:%M:%S")


class Recent:
    """Errors and warnings seen in the last WINDOW seconds."""

    def __init__(self):
        self.events = {}

    def add(self, when, level):
        if level in ("WARNING", "ERROR", "CRITICAL"):
            bucket = self.events.setdefault(int(when), [0, 0])
            bucket[level == "WARNING"] += 1

    def counts(self, now=None):
        end = int(time.time() if now is None else now)
        self.events = {when: counts for when, counts in self.events.items() if end - WINDOW <= when <= end}
        return (sum(counts[0] for counts in self.events.values()),
                sum(counts[1] for counts in self.events.values()))


def parse_line(line, instance):
    """console.log lines look like '2026-12-12 05:11:01,123 INFO Connected'."""
    parts = line.split(maxsplit=3)
    if len(parts) != 4:
        return None, None
    date, moment, level, event = parts
    try:
        when = datetime.strptime(f"{date} {moment[:8]}", "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return None, None
    significant = level in ("ERROR", "CRITICAL") or event in LIFECYCLE
    return when, LogLine(moment[:8], level, instance, event, significant)


class Jobs:
    """What a running action is doing, so the eye shows it while the action works."""

    def __init__(self):
        self.lock = threading.Lock()
        self.steps = {}
        self.started = {}  # instance -> when this console last started or restarted it

    def run(self, instance, step, work, restarts=False):
        with self.lock:
            self.steps[instance] = (step, time.monotonic())
        try:
            result = work()
            if restarts:
                with self.lock:
                    self.started[instance] = time.monotonic()
            return result
        finally:
            with self.lock:
                self.steps.pop(instance, None)

    def apply(self, snap):
        with self.lock:
            job = self.steps.get(snap.name)
            started = self.started.get(snap.name)
        step = f"{job[0]} · {int(time.monotonic() - job[1])}s" if job else None
        uptime = snap.uptime
        if snap.reachable and snap.service == "active" and uptime is None and started is not None:
            elapsed = time.monotonic() - started
            if elapsed < CONNECT_GRACE:
                uptime = elapsed
        return replace(snap, deploy_step=step or snap.deploy_step, uptime=uptime)


def lines_of(text, emit):
    """Stream a command's reply into the log and return its last line as the result."""
    rows = [row for row in (text or "").splitlines() if row.strip()]
    for row in rows[:-1]:
        emit(row)
    return rows[-1] if rows else None


# This PC ------------------------------------------------------------------------------------------


def test_command(args):
    if not args:
        return False
    name = args[0].replace("\\", "/").rsplit("/", 1)[-1].casefold()
    if re.fullmatch(r"(?:pytest|py\.test)(?:\.exe)?", name):
        return True
    if not re.fullmatch(r"(?:python(?:w|[0-9.]+)?|py)(?:\.exe)?", name):
        return False
    try:
        module = args.index("-m", 1)
    except ValueError:
        return False
    return args[module + 1:module + 2] in (["unittest"], ["pytest"])


def local_regression_running(root):
    root = root.resolve()
    for process in psutil.process_iter(("cmdline",)):
        try:
            if test_command(process.info["cmdline"]) and Path(process.cwd()).resolve().is_relative_to(root):
                return True
        except (psutil.Error, OSError):
            continue
    return False


class LocalBackend:
    title = "management console"
    demo = False
    keeps_readings = True  # for the shell's graph command
    classic = True
    instances = ("local",)
    poll_interval = 2.0

    def __init__(self):
        from core.paths import ROOT, RUNTIME
        from management import operations
        from management.monitor import LOG

        self.root = ROOT
        self.runtime = RUNTIME
        self.ops = operations
        self.log_path = LOG
        self.offset = None
        self.log_identity = None
        self.recent = Recent()
        self.last_event = None
        self.process = None
        self.jobs = Jobs()
        self.action_status = self.jobs.apply

    def snapshots(self):
        ops = self.ops
        p = ops.bot_process()
        snap = Snapshot("local", version=release_version(self.root))
        errors, warnings = self.recent.counts()
        snap.recent_errors, snap.recent_warnings = errors, warnings
        if p is None:
            self.process = None
            snap.service = "inactive"
            snap.discord = False
        else:
            try:
                created = p.create_time()
                info = ops.heartbeat()
                fresh = ops.fresh_heartbeat(p, info)
            except psutil.NoSuchProcess:
                self.process = None
                snap.service, snap.discord = "inactive", False
            else:
                snap.service = "active"
                snap.discord = bool(fresh and info.get("ready"))
                snap.uptime = time.time() - created
                if fresh:
                    snap.latency_ms = info.get("latency")
                    snap.maintenance = info.get("maintenance") is True
                    snap.maintenance_reason = info.get("maintenance_reason") if snap.maintenance else None
                self.read_process_metrics(p, created, snap)
        if self.last_event and not snap.discord:
            when, event = self.last_event
            if event in FATAL_EVENTS and time.time() - WINDOW <= when:
                if snap.uptime is None or when >= int(time.time() - snap.uptime):
                    snap.fatal_event = event
        if local_regression_running(self.root):
            snap.tests = "running"
        return {"local": self.jobs.apply(snap)}

    def read_process_metrics(self, process, created, snap):
        identity = (process.pid, created)
        try:
            if self.process is None or self.process[0] != identity:
                process.cpu_percent(None)  # prime the first reading for this process
                self.process = (identity, process)
            else:
                snap.cpu_percent = self.process[1].cpu_percent(None)
            snap.memory_bytes = process.memory_info().rss
        except psutil.Error:
            pass

    def logs(self):
        try:
            with self.log_path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                identity = (stat.st_dev, stat.st_ino)
                size = stream.seek(0, 2)
                first = self.offset is None
                rotated = identity != self.log_identity or (not first and size < self.offset)
                start = max(0, size - 65536) if first or rotated else self.offset
                stream.seek(start)
                if (first or rotated) and start:
                    stream.seek(start - 1)
                    boundary = stream.read(1)
                    if boundary != b"\n":
                        stream.readline()
                start = stream.tell()
                data = stream.read(size - start if start <= size else 0)
                end = data.rfind(b"\n") + 1
                data = data[:end]  # a half-written last line is read whole on the next poll
                self.offset = start + end
                self.log_identity = identity
        except OSError:
            return []
        out = []
        for raw in data.decode("utf-8", errors="replace").splitlines():
            when, line = parse_line(raw, "local")
            if line is None:
                continue
            self.recent.add(when, line.level)
            if line.text in LIFECYCLE:
                self.last_event = when, line.text
            if first:
                line = LogLine(line.stamp, line.level, line.instance, line.text, False)
            out.append(line)
        return out[-60:] if first else out

    def actions(self):
        from management import console
        from management.release import available

        ops = self.ops
        jobs = self.jobs

        def start(instance, emit):
            return jobs.run(instance, "Starting", ops.start, restarts=True)

        def stop(instance, emit):
            return jobs.run(instance, "Stopping", ops.stop)

        def restart(instance, emit):
            def work():
                emit(ops.stop())
                return ops.start()
            return jobs.run(instance, "Restarting", work, restarts=True)

        def backup(instance, emit):
            return ops.backup_today()

        def diagnostics(instance, emit):
            rows = ops.diagnostics()
            for key, value in rows.items():
                emit(f"{key}: {value}")
            return "Diagnostics finished; results are in the log."

        def servers(instance, emit):
            console.run("servers")

        def export(instance, emit):
            console.export_source()

        def release(instance, emit):
            console.release_menu()  # keeps its own file selection, DEPLOY and RECOVER prompts

        def vps(instance, emit):
            subprocess.run([sys.executable, "-B", "-m", "management.control_centre", "--vps"],
                           cwd=self.root, check=True)

        def maintenance(instance, emit):
            from management import maintenance as switch

            current = switch.heartbeat_state(self.runtime)
            on = not (current and current[0])
            switch.write_request(self.runtime, on, "work" if on else "manual")
            if ops.bot_process() is None:
                return f"The bot isn't running. Maintenance will be {'on' if on else 'off'} when it starts."
            state = jobs.run(instance, "Switching maintenance", lambda: switch.wait_for(self.runtime, on))
            return switch.describe(state)

        actions = [
            Action("s", "Start", start, instances=self.instances),
            Action("x", "Stop", stop, confirm="STOP", instances=self.instances,
                   warning="Stops the bot on this PC."),
            Action("r", "Restart", restart, confirm="RESTART", instances=self.instances,
                   warning="Stops the bot on this PC, then starts it again."),
            Action("k", "Backup", backup, instances=self.instances),
            Action("n", "Maintenance", maintenance, instances=self.instances),
            Action("g", "Diagnostics", diagnostics, instances=self.instances),
            Action("l", "Servers", servers, instances=self.instances, terminal=True),
            Action("e", "Export", export, instances=self.instances, terminal=True),
        ]
        if console.vps_console_path():
            actions.append(Action("o", "VPS", vps, instances=self.instances, terminal=True, pause=False))
        elif available():
            actions.append(Action("d", "Release", release, instances=self.instances, terminal=True))
        return actions


# VPS ----------------------------------------------------------------------------------------------


REMOTE = {"production": "production", "beta": "development"}
MAINTENANCE_UNSUPPORTED = ("The VPS helper couldn't switch maintenance. The bot may be stopped or on a release "
                           "from before 2026.12.12.9; use ?panel in Discord instead.")
BADGES = ("developer", "contributor", "early-supporter", "legacy", "beta-tester")  # as in the VPS console


def load_vps_console():
    """Import the configured VPS console without changing it: its SSH settings stay in one place."""
    from management.console import vps_console_path

    path = vps_console_path()
    if path is None:
        raise RuntimeError("The VPS console isn't configured on this PC (config/vps-console.local.json).")
    folder = str(path.parent)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    spec = importlib.util.spec_from_file_location("actualic_vps_console", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def quiet_ssh(command, *, data=b"", timeout=READ_TIMEOUT, check=True):
    common = sys.modules["vps_common"]
    return subprocess.run(
        ["ssh.exe", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={READ_TIMEOUT}",
         *common.OPTS, common.HOST, command],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=check,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def quiet_remote(vps):
    """The VPS console's remote(), run without access to this console.

    ssh.exe that shares the console switches it out of the mode the interface needs and reads its
    input, so mouse movement was echoed as text and keys could be swallowed. Same host, key, known
    hosts file and command as the VPS console.
    """
    def remote(instance, action, data=None):
        if instance not in REMOTE.values() or action not in vps.ACTIONS[:8]:
            raise ValueError("Unknown VPS action")
        # Cutting SSH mid-release could leave the VPS half switched, so changes wait for the VPS to answer.
        timeout = {"status": READ_TIMEOUT, "logs": READ_TIMEOUT}.get(action)
        result = quiet_ssh(
            f"sudo -n {vps.COMMAND} {instance} {action}", data=data or b"", timeout=timeout,
        )
        return result.stdout.decode("utf-8", errors="replace")

    return remote


def process_ages():
    """Seconds each VPS process has run, from a read-only ps; the status reply has no per-bot uptime."""
    def ages(pids):
        listed = ",".join(str(int(pid)) for pid in pids)  # only integers reach the remote shell
        result = quiet_ssh(f"ps -o pid=,etimes= -p {listed}", check=False)
        # ps exits 1 without diagnostics if the requested processes have gone.
        if result.returncode != 1 or result.stderr:
            result.check_returncode()
        return parse_ages(result.stdout.decode("utf-8", "replace"))

    return ages


def parse_ages(text):
    ages = {}
    for row in text.splitlines():
        parts = row.split()
        if len(parts) == 2 and all(part.isdigit() for part in parts):
            ages[int(parts[0])] = int(parts[1])
    return ages


def parse_vps_regression_processes(text):
    roots = {"ubuntu": ("beta", "/home/ubuntu/Actualic-development/"),
             "actualic-prod": ("production", "/srv/actualic-production/")}
    running = set()
    for row in text.splitlines():
        # A release or rollback, wherever it was started, shows as "<name>:update" or "<name>:rollback".
        job = re.fullmatch(r"/opt/actualic-management/remote\.py (production|development) (update|rollback)",
                           row.strip())
        if job:
            running.add(f"{'beta' if job[1] == 'development' else 'production'}:{job[2]}")
            continue
        fields = row.split()
        if not fields:
            continue
        user, *args = fields
        if user in roots and test_command(args):
            name, root = roots[user]
            if args[0].startswith(root):
                running.add(name)
    return running


def vps_regression_processes():
    # Send only matching process identities, never unrelated command arguments.
    command = (
        "ps -ww -u ubuntu,actualic-prod -o user:32=,args= | "
        "awk '$2 ~ /^\\/(home\\/ubuntu\\/Actualic-development|srv\\/actualic-production)\\// "
        "{ for (i=3; i<NF; i++) if ($i == \"-m\" && $(i+1) ~ /^(unittest|pytest)$/) "
        "{ print $1, $2, $i, $(i+1); break } }'; "
        # remote.py runs as root through sudo; grep -o returns only the script, bot and action.
        "ps -ww -eo args= | grep -oE '/opt/actualic-management/remote\\.py (production|development) "
        "(update|rollback)( |$)' || true"
    )
    result = quiet_ssh(command)
    return parse_vps_regression_processes(result.stdout.decode("utf-8", "replace").strip())


def github_regressions():
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    token = env.get("ACTUALIC_GITHUB_ACTIONS_TOKEN")
    if not token:
        try:
            result = subprocess.run(
                ["git", "credential", "fill"],
                input="protocol=https\nhost=github.com\npath=yzuCore/Actualic-Development.git\n\n",
                text=True, capture_output=True, env=env, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return {}
        if result.returncode == 0:
            token = next((line[9:] for line in result.stdout.splitlines()
                          if line.startswith("password=")), None)
    if not token:
        return {}

    states = {}
    for instance, branch in (("production", "main"), ("beta", "development")):
        query = urlencode({"branch": branch, "status": "completed", "per_page": 1})
        request = Request(
            "https://api.github.com/repos/yzuCore/Actualic-Development/actions/workflows/tests.yml/runs?" + query,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "Actualic-Control-Centre"},
        )
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with urlopen(request, timeout=5) as response:
                runs = json.loads(response.read(512 * 1024))["workflow_runs"]
            conclusion = runs[0]["conclusion"] if runs else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
            continue
        if conclusion in ("failure", "timed_out"):
            states[instance] = "failed"
        elif conclusion == "success":
            states[instance] = "passed"
    return states


class VpsBackend:
    title = "vps console"
    demo = False
    keeps_readings = True  # for the shell's graph command
    classic = True
    instances = ("production", "beta")
    poll_interval = 5.0
    github_checks = staticmethod(github_regressions)
    LOG_EVERY = 3  # SSH round trips are slow; logs refresh every third status poll

    def __init__(self, vps=None, ages=None, regression_processes=None):
        self.vps = vps or load_vps_console()
        self.quiet = hasattr(self.vps, "ssh")
        self.remote = quiet_remote(self.vps) if self.quiet else self.vps.remote
        self.ages = ages or (process_ages() if self.quiet else None)
        self.regression_processes = regression_processes or (vps_regression_processes if self.quiet else None)
        self.starts = {}  # pid -> when it started; a process start never changes, so each pid is asked once
        self.retry_ages_at = 0.0
        self.last = {name: Snapshot(name) for name in self.instances}
        self.seen_active = {}
        self.polls = 0
        self.previous_logs = {}
        self.recent = {name: Recent() for name in self.instances}
        self.failures = {name: {} for name in self.instances}
        self.log_failed = set()
        self.jobs = Jobs()
        self.action_status = self.jobs.apply

    def source_folder(self, instance):
        """The folder Update uploads for this bot."""
        from core.paths import operator_path

        if REMOTE[instance] == "development":
            return operator_path("development_source", self.vps.D)
        return operator_path("production_source", self.vps.P)

    def snapshots(self):
        try:
            data = json.loads(self.remote("development", "status"))
            bots = data["bots"]
            if not all(isinstance(bots[REMOTE[name]], dict) for name in self.instances):
                raise ValueError("Invalid bot status")
            title = host_summary(data)
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
            return self.status_readings(reachable=False)
        self.title = "vps console · " + title
        self.learn_starts(data)
        try:
            testing = self.regression_processes() if self.regression_processes else set()
        except (OSError, subprocess.SubprocessError):
            testing = set()
        out = {}
        for name in self.instances:
            bot = bots[REMOTE[name]]
            snap = Snapshot(
                name,
                service=bot.get("service"),
                discord=bot.get("discord"),
                version=bot.get("version"),
                latency_ms=bot.get("latency_ms"),
                memory_bytes=bot.get("memory_bytes"),
                cpu_percent=bot.get("cpu_percent"),
                maintenance=bot.get("maintenance") is True,
                maintenance_reason=bot.get("maintenance_reason") if bot.get("maintenance") is True else None,
                tests="running" if name in testing else None,
            )
            for action, step in (("update", "Deploying release"), ("rollback", "Rolling back")):
                if f"{name}:{action}" in testing:
                    snap.deploy_step = f"{step} (started elsewhere)"
            pid = bot.get("pid")
            if isinstance(pid, int) and pid in self.starts and snap.service == "active":
                snap.uptime = time.time() - self.starts[pid]
            # The status reply has no per-bot uptime, so a start seen while watching gives Discord its grace period.
            with self.jobs.lock:
                if snap.service != "active":
                    self.jobs.started.pop(name, None)
                elif self.seen_active.get(name) is False:
                    self.jobs.started[name] = time.monotonic()
            self.seen_active[name] = snap.service == "active"
            out[name] = snap
        self.last = out
        return self.status_readings(reachable=True)

    def status_readings(self, reachable):
        out = {}
        now = time.time()
        for name, snap in self.last.items():
            errors, warnings = self.recent[name].counts(now)
            warnings += sum(now - WINDOW <= when <= now for when in self.failures[name].values())
            out[name] = self.jobs.apply(replace(snap, reachable=reachable, recent_errors=errors,
                                                recent_warnings=warnings))
        return out

    def learn_starts(self, data):
        pids = {bot.get("pid") for bot in (data.get("bots") or {}).values() if isinstance(bot, dict)}
        pids = {pid for pid in pids if isinstance(pid, int) and pid > 0}
        self.starts = {pid: start for pid, start in self.starts.items() if pid in pids}
        missing = pids - self.starts.keys()
        if not missing or self.ages is None or time.monotonic() < self.retry_ages_at:
            return
        try:
            ages = self.ages(sorted(missing))
        except (OSError, subprocess.SubprocessError):
            ages = {}
        if missing - ages.keys():
            self.retry_ages_at = time.monotonic() + 60
        now = time.time()
        for pid, age in ages.items():
            if pid in missing:
                self.starts[pid] = now - age

    def logs(self):
        self.polls += 1
        if (self.polls - 1) % self.LOG_EVERY:
            return []
        out = []
        for name in self.instances:
            try:
                reply = self.remote(REMOTE[name], "logs")
            except (OSError, subprocess.SubprocessError):
                if name not in self.log_failed:
                    self.log_failed.add(name)
                    out.append(LogLine(clock(), "WARNING", name, "Could not read the VPS log. Retrying."))
                continue
            self.log_failed.discard(name)
            journal, failures = split_failures(reply)
            first = name not in self.previous_logs
            new = new_lines(self.previous_logs.get(name, []), journal)
            self.previous_logs[name] = journal
            now = time.time()
            self.failures[name] = failure_times(failures, self.failures[name], now)
            for row in new:
                when, text = journal_entry(row)
                level = journal_level(text)
                observed = when if when is not None else now
                if when is not None or not first:
                    self.recent[name].add(observed, level)
                significant = (not first and now - WINDOW <= observed <= now
                               and (level != "INFO" or text.startswith(("Started", "Stopped"))))
                stamp = time.strftime("%H:%M:%S", time.localtime(observed))
                out.append(LogLine(stamp, level, name, text, significant))
            current_failures = [label for label, when in self.failures[name].items() if now - WINDOW <= when <= now]
            if first and current_failures:
                out.append(LogLine(clock(), "WARNING", name, "Recent failures: " + ", ".join(current_failures)))
        return out

    def actions(self):
        vps = self.vps
        jobs = self.jobs
        call = self.remote

        def remote(action, step=None, restarts=False, data=None):
            def run(instance, emit):
                work = lambda: call(REMOTE[instance], action, data() if callable(data) else data)
                reply = jobs.run(instance, step, work, restarts) if step else work()
                return lines_of(reply, emit)
            return run

        def update(instance, emit):
            folder = self.source_folder(instance)
            package, problem = prepare_update(REMOTE[instance], folder, call, vps.archive)
            if problem:
                return problem
            emit(f"Uploading {folder}")
            work = lambda: call(REMOTE[instance], "update", package)
            return lines_of(jobs.run(instance, "Deploying release", work, restarts=True), emit)

        def badges(instance, emit, ask=input):
            def step(prompt):
                answer = ask(f"{prompt} (Enter to go back) > ").strip()
                if not answer:
                    raise Back
                return answer

            print("Custom badges on beta. Press Enter on an empty line at any step to go back.\n")
            user_id = step("Discord user ID")
            if not re.fullmatch(r"[0-9]{1,20}", user_id):
                return "Enter a Discord user ID: numbers only."
            action = step("Badge action [list/add/remove]").lower()
            if action not in {"list", "add", "remove"}:
                return "Choose list, add or remove."
            badge = ""
            if action != "list":
                badge = step(f"Badge [{", ".join(BADGES)}]").lower()
                if badge not in BADGES:
                    return "Choose a listed badge."
            command = f"sudo -n {vps.COMMAND} development badges {action} {user_id} {badge}"
            reply = quiet_ssh(command, timeout=30).stdout if self.quiet else vps.ssh(command, capture=True)
            return reply.decode("utf-8", errors="replace").strip()

        def export(instance, emit):
            vps.execute(REMOTE[instance], "export")

        def maintenance(instance, emit):
            on = not self.last[instance].maintenance
            command = f"sudo -n {vps.COMMAND} {REMOTE[instance]} maintenance {'on work' if on else 'off'}"

            def work():
                if self.quiet:
                    result = quiet_ssh(command, timeout=45, check=False)
                    return result.returncode, result.stdout.decode("utf-8", errors="replace")
                return 0, vps.ssh(command, capture=True).decode("utf-8", errors="replace")

            code, reply = jobs.run(instance, "Switching maintenance", work)
            if code:
                return MAINTENANCE_UNSUPPORTED
            return lines_of(reply, emit) or f"Maintenance {'on' if on else 'off'} requested."

        def update_details(instance):
            from management import release_diff

            live = self.last[instance].version
            return release_diff.describe(release_diff.build(live, folder=self.source_folder(instance)), limit=6)

        def update_warning():
            return ("The release preview shows which source folder will be uploaded. "
                    "Production needs a newer production version. Beta can reinstall its current version. "
                    "Deployed config, databases and dependencies stay in place, and the VPS runs the "
                    "regression suite and takes a rollback point before switching.")

        return [
            Action("s", "Start", remote("start", "Starting", restarts=True)),
            Action("x", "Stop", remote("stop", "Stopping"), confirm="STOP",
                   warning="Stops the bot on the VPS. Members lose it until it is started again."),
            Action("r", "Restart", remote("restart", "Restarting", restarts=True), confirm="RESTART",
                   warning="Restarts the bot on the VPS. It is offline for a few seconds."),
            Action("k", "Backup", remote("backup", "Backing up")),
            Action("n", "Maintenance", maintenance, confirm="MAINTENANCE", confirm_on=("production",),
                   warning="Switches maintenance on or off. While it's on, commands are paused in every "
                           "server and members see a maintenance notice."),
            Action("d", "Update", update, confirm="DEPLOY", warning=update_warning(), details=update_details),
            Action("z", "Rollback", remote("rollback", "Rolling back", restarts=True), confirm="ROLLBACK",
                   warning="Restores the previous VPS source release. The current database stays in place."),
            Action("g", "Badges", badges, instances=("beta",), terminal=True),
            Action("e", "Export", export, terminal=True),
        ]


def host_summary(data):
    def gib(value):
        return "-" if value is None else f"{value / 2**30:.1f}"

    from management.control_centre.status import duration

    return (f"host cpu {data.get('cpu_percent', 0):.0f}% · ram {gib(data.get('used_ram'))}/"
            f"{gib(data.get('total_ram'))} GB · up {duration(data.get('uptime_seconds'))}")


def split_failures(reply):
    """Split the journal from the legacy or timestamped failure summary."""
    rows = [row for row in reply.splitlines() if row.strip()]
    for cut, row in enumerate(rows):
        if row in (LEGACY_FAILURES, TIMED_FAILURES):
            return rows[:cut], rows[cut + 1:]
    return rows, []


def journal_entry(row):
    stamp, sep, text = row.partition("\t")
    if sep:
        try:
            moment = datetime.fromisoformat(stamp)
            if moment.tzinfo is not None:
                return moment.timestamp(), text
        except ValueError:
            pass
    return None, row


def failure_times(rows, previous, now):
    failures = {}
    for row in rows:
        when, label = journal_entry(row)
        if not re.fullmatch(r"[A-Za-z.]+(?:Error|Exception)", label):
            continue
        if when is None:
            # A legacy label can stay in the journal indefinitely on a quiet bot.
            when = previous.get(label, now)
        failures[label] = max(when, failures.get(label, when))
    return failures


def new_lines(previous, current):
    """Keep the new tail of the journal, including repeats within that tail."""
    if len(current) < len(previous):
        for start in range(len(previous) - len(current) + 1):
            if previous[start:start + len(current)] == current:
                return []
    for overlap in range(min(len(previous), len(current)), 0, -1):
        if previous[-overlap:] == current[:overlap]:
            return current[overlap:]
    return current


def journal_level(text):
    from core.diagnostic_events import parse_event

    event = parse_event(text)
    if event:
        return event["severity"]
    lowered = text.lower()
    if lowered.startswith(("started ", "stopped ", "stopping ", "logged in as ")):
        return "INFO"
    if re.search(r"\b(?:failed|traceback)\b|\bstatus=[1-9]\d*\b", lowered):
        return "ERROR"
    if "dashboard unavailable" in lowered or re.search(r"\bwarning\b|\btimed out\b", lowered):
        return "WARNING"
    return "INFO"
