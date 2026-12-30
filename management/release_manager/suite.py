from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PROCESSES = 6
LONGEST = 20 * 60
ALONE = "tests.test_database_load"


def share(index, count, times):
    files = sorted(".".join(path.with_suffix("").parts) for path in Path("tests").rglob("test*.py"))
    units = []
    for name in files:
        if name == ALONE:
            continue
        seconds = times.get(name, 3.0)
        parts = max(1, math.ceil(seconds / 35))
        units += [(seconds / parts, name, part, parts) for part in range(parts)]
    loads, mine = [0.0] * count, []
    for seconds, name, part, parts in sorted(units, key=lambda unit: (-unit[0], *unit[1:])):
        least = loads.index(min(loads))
        loads[least] += seconds
        if least == index:
            mine.append((name, part, parts))
    return mine


def flat(suite):
    for item in suite:
        yield from flat(item) if isinstance(item, unittest.TestSuite) else (item,)


def child(index, count, folder):
    sys.path[0] = os.getcwd()
    folder = Path(folder)
    try:
        times = json.loads((folder / "times.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        times = {}
    took, ran, worked = {}, 0, True
    for name, part, parts in share(index, count, times):
        began = time.perf_counter()
        suite = unittest.defaultTestLoader.loadTestsFromName(name)
        if parts > 1:
            suite = unittest.TestSuite(list(flat(suite))[part::parts])
        result = unittest.TextTestRunner(verbosity=1).run(suite)
        worked &= result.wasSuccessful()
        ran += result.testsRun
        took[name] = round(time.perf_counter() - began, 2)
    (folder / f"share-{index}.json").write_text(json.dumps({"took": took, "ran": ran}), encoding="utf-8")
    return 0 if worked else 1


def quiet():
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    return {"creationflags": flags} if flags else {}


def failures(text):
    out = []
    for block in re.split(r"={20,}\n", text)[1:]:
        name = re.match(r"(?:FAIL|ERROR): (\S+)", block)
        rows = [row.strip() for row in re.split(r"\n-{20,}\nRan ", block)[0].splitlines() if row.strip()]
        if name:
            out.append(f"{name[1]}: {rows[-1][:200]}")
    return out


def run(root, times=None, emit=lambda text: None, processes=PROCESSES):
    root = Path(root)
    environment = {**os.environ, "PYTHON_DOTENV_DISABLED": "1", "PYTHONIOENCODING": "utf-8"}
    environment.pop("PYTHONPATH", None)
    began = time.monotonic()
    ran, wrong = 0, []
    with tempfile.TemporaryDirectory(prefix="actualic-suite-", ignore_cleanup_errors=True) as scratch:
        scratch = Path(scratch)
        known = {}
        if times and Path(times).is_file():
            try:
                known = json.loads(Path(times).read_text(encoding="utf-8"))
            except ValueError:
                known = {}
        (scratch / "times.json").write_text(json.dumps(known), encoding="utf-8")
        jobs = [(f"part {index + 1}", [__file__, str(index), str(processes), str(scratch)]) for index in range(processes)]
        lone = [("load tests", ["-m", "unittest", ALONE])] if (root / (ALONE.replace(".", "/") + ".py")).is_file() else []
        for group in (jobs, lone):
            running = []
            try:
                for name, command in group:
                    log = (scratch / f"{name}.log").open("w+", encoding="utf-8", errors="replace")
                    running.append((name, log, subprocess.Popen([sys.executable, "-B", *command], cwd=root, env=environment,
                                                               stdin=subprocess.DEVNULL, stdout=log, stderr=log, **quiet())))
                for name, log, process in running:
                    left = LONGEST - (time.monotonic() - began)
                    try:
                        code = process.wait(timeout=max(1, left))
                    except subprocess.TimeoutExpired:
                        code = None
                    log.seek(0)
                    text = log.read()
                    if name == "load tests":
                        found = re.findall(r"^Ran (\d+) test", text, re.M)
                        ran += sum(map(int, found))
                    if code:
                        wrong += failures(text) or [f"{name} stopped early: {(text.strip().splitlines() or ['no output'])[-1][:200]}"]
                    elif code is None:
                        wrong.append(f"{name} took too long.")
                    emit(f"Tests: {name} finished.")
            finally:
                for _, log, process in running:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                    log.close()
        fresh = {}
        for index in range(processes):
            path = scratch / f"share-{index}.json"
            if not path.is_file():
                wrong = wrong or [f"part {index + 1} didn't finish."]
                continue
            result = json.loads(path.read_text(encoding="utf-8"))
            ran += result["ran"]
            for name, seconds in result["took"].items():
                fresh[name] = round(fresh.get(name, 0) + seconds, 2)
        if times and fresh:
            Path(times).parent.mkdir(parents=True, exist_ok=True)
            Path(times).write_text(json.dumps({**known, **fresh}), encoding="utf-8")
    if not ran:
        wrong = wrong or ["No tests ran."]
    return ran, wrong


if __name__ == "__main__":
    raise SystemExit(child(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]))
