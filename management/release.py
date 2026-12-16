"""Deploy selected source changes between the two local Actualic installations."""

import ast
from importlib.util import resolve_name
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Thread
import time

from dotenv import dotenv_values

from core.paths import ROOT, operator_path
from database.database_backups import checked
from database.json_files import load_json, save_json

DEVELOPMENT = operator_path("development_source", Path.home() / "Downloads" / "Actualic-development")
PRODUCTION = operator_path("production_source", Path.home() / "Downloads" / "Dropbox")
MANIFEST = "management/source-manifest.txt"
SOURCE = re.compile(
    r"(?:community|core|dashboard|lastfm|moderation|security|tests|utilities)"
    r"/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.(?:py|js|css|html)"
    # Brand files the dashboard serves (dashboard/server.py ASSETS).
    r"|web/brand/(?:assets/)?[a-zA-Z0-9_-]+\.(?:css|js|png|ico)"
)
BLOCKED = {
    "utilities/diagnostic_eval.py",
    "tests/test_diagnostic_eval.py",
    "community/music.py",
    "community/music_controls.py",
}
PROBE = """
import sys
from dotenv import dotenv_values
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import urlsplit
from management import operations as ops
p = ops.bot_process()
info = ops.heartbeat()
ready = bool(p and ops.fresh_heartbeat(p, info) and info.get('ready'))
cfg = dotenv_values(ops.CONFIG / ".env")
password = cfg.get("LAVALINK_PASSWORD")
audio = bool(password and ops.audio_node.process() and ops.audio_node.ready(password))
if sys.argv[1] == 'ready':
    if not ready or (sys.argv[2] == 'required' and not audio):
        sys.exit(1)
    if cfg.get("ACTUALIC_DASHBOARD_SECRET"):
        origin = urlsplit(cfg.get("ACTUALIC_DASHBOARD_ORIGIN") or "http://127.0.0.1:8765")
        try:
            with urlopen(Request("http://127.0.0.1:8765/", headers={"Host": origin.netloc}), timeout=2) as response:
                if response.status != 200 or b"Actualic" not in response.read(65536):
                    sys.exit(2)
            try:
                with urlopen(Request("http://127.0.0.1:8765/api/servers", headers={"Host": origin.netloc}), timeout=2):
                    sys.exit(2)
            except HTTPError as denied:
                if denied.code != 401:
                    sys.exit(2)
        except OSError:
            sys.exit(2)
    sys.exit(0)
sys.exit(0 if audio else 1)
"""


def available():
    return ROOT == DEVELOPMENT and DEVELOPMENT != PRODUCTION and DEVELOPMENT.resolve() == DEVELOPMENT


def source_path(root, name):
    path = root / name
    if (
        not name
        or "\\" in name
        or not path.is_relative_to(root)
        or path.resolve() != path
        or not path.is_file()
        or path.stat().st_nlink != 1
    ):
        raise RuntimeError("A release source is missing or linked.")
    return path


def manifest(root):
    return set(source_path(root, MANIFEST).read_text(encoding="utf-8-sig").splitlines())


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def candidates():
    if not available() or PRODUCTION.resolve() != PRODUCTION:
        raise RuntimeError(
            "Open the console from the local Actualic-development folder."
        )
    result = {}
    installed = manifest(PRODUCTION)
    for name in sorted(manifest(DEVELOPMENT)):
        if SOURCE.fullmatch(name) and name not in BLOCKED:
            target = PRODUCTION / name
            if target.exists() and name not in installed:
                raise RuntimeError(
                    f"Unmanaged production source conflicts with {name}."
                )
            before = (
                digest(source_path(PRODUCTION, name)) if name in installed else None
            )
            after = digest(source_path(DEVELOPMENT, name))
            if before != after:
                result[name] = (before, after)
    return result


def bundle(selection, choices):
    """Include changed imports and companion tests from the reviewed inventory."""
    result = dict(selection)
    pending = list(result)
    allowed = manifest(DEVELOPMENT)
    installed = manifest(PRODUCTION)
    while pending:
        name = pending.pop()
        if not name.endswith(".py"):
            continue
        path = source_path(DEVELOPMENT, name)
        package = name.rsplit("/", 1)[0].replace("/", ".")
        dependencies = {name for name in allowed if name.startswith("tests/")
                        and Path(name).name == f"test_{path.stem}.py"}
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package)
                modules = [base, *(base + "." + alias.name for alias in node.names)]
            else:
                continue
            for module in modules:
                parts = module.split(".")
                for i in range(1, len(parts) + 1):
                    prefix = "/".join(parts[:i])
                    dependencies.update((prefix + ".py", prefix + "/__init__.py"))
        for dependency in sorted(dependencies & allowed):
            if dependency in choices and dependency not in result:
                result[dependency] = choices[dependency]
                pending.append(dependency)
            elif dependency not in installed and dependency not in choices:
                raise RuntimeError(f"{name} depends on excluded source {dependency}.")
    return dict(sorted(result.items()))


def publish(source, target):
    with NamedTemporaryFile(dir=target.parent, delete=False) as file:
        candidate = Path(file.name)
    try:
        candidate.write_bytes(source.read_bytes())
        candidate.replace(target)
        if digest(source) != digest(target):
            raise RuntimeError("The updated file could not be verified.")
    finally:
        candidate.unlink(missing_ok=True)


def environment():
    allowed = {
        "SYSTEMROOT",
        "WINDIR",
        "PATH",
        "PATHEXT",
        "SYSTEMDRIVE",
        "PROGRAMFILES",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "PROGRAMDATA",
        "HOME",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LANG",
        "JAVA_HOME",
    }
    return {key: value for key, value in os.environ.items() if key.upper() in allowed}


def run(root, *args, timeout=120):
    return subprocess.run(
        [sys.executable, "-B", *args],
        cwd=root,
        env=environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
    ).returncode


SUITE_RUNNER = r"""
import ast
from pathlib import Path
import sys
import unittest

loader = unittest.TestLoader()
suite = loader.discover("tests", top_level_dir=".")
def flatten(group):
    for item in group:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item.id()
observed = list(flatten(suite))
expected = set()
for path in Path("tests").rglob("test_*.py"):
    module = ".".join(path.with_suffix("").parts)
    tree = ast.parse(path.read_bytes(), filename=str(path))
    for cls in tree.body:
        if isinstance(cls, ast.ClassDef):
            for method in cls.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name.startswith("test_"):
                    expected.add(f"{module}.{cls.name}.{method.name}")
if (not expected or loader.errors or not expected.issubset(observed)
        or len(set(observed)) != len(observed)):
    print("ACTUALIC REGRESSION DISCOVERY INCOMPLETE", flush=True)
    sys.exit(1)
result = unittest.TextTestRunner(verbosity=1).run(suite)
if not result.wasSuccessful() or result.testsRun != len(observed) or result.testsRun <= len(result.skipped):
    sys.exit(1)
print(f"ACTUALIC REGRESSION COMPLETE {result.testsRun}", flush=True)
"""


def run_suite(stage, diagnostic):
    """Keep only bounded diagnostic data and write fixed, sanitised summaries."""
    if sys.version_info[:2] != (3, 14):
        return 1
    tail = bytearray()
    process = subprocess.Popen(
        [sys.executable, "-B", "-c", SUITE_RUNNER],
        cwd=stage,
        env=environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    def drain():
        with process.stdout as output:
            while block := output.read(4096):
                tail.extend(block)
                del tail[:-32768]

    reader = Thread(target=drain, daemon=True)
    reader.start()
    try:
        code = process.wait(timeout=120)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        diagnostic("Regression suite timed out after 120 seconds.")
        return 1
    except KeyboardInterrupt:
        process.kill()
        process.wait()
        raise
    finally:
        reader.join(timeout=2)
    report = tail.decode("utf-8", errors="replace")
    match = re.search(r"(?m)^Ran ([0-9]{1,6}) tests? in [0-9.]+s\r?$", report)
    count = match[1] if match else "unknown"
    diagnostic(
        f"Regression suite exited with code {code}. Reported test count {count}."
    )
    # Test names are constrained to Python unittest identifiers; test output and
    # exception messages can contain secrets and never enter the release log.
    for name in re.findall(
        r"(?m)^(?:FAIL|ERROR): (test_[a-z0-9_]{1,80})(?= \()", report
    )[:8]:
        diagnostic("Review " + name)
    completion = re.search(
        r"(?m)^ACTUALIC REGRESSION COMPLETE ([1-9][0-9]{0,5})\r?$", report
    )
    if code == 0 and (not match or not completion or match[1] != completion[1]):
        diagnostic(
            "Release blocked because complete regression execution could not be verified."
        )
        return 1
    if "ACTUALIC REGRESSION DISCOVERY INCOMPLETE" in report:
        diagnostic(
            "Test discovery missed declared tests, found duplicates, or found no tests."
        )
    return code


def operation(action):
    if run(PRODUCTION, "-m", "management.console", action):
        raise RuntimeError(f"Production could not {action}. Check its local console.")


def wait_ready(require_audio):
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        if (
            run(
                PRODUCTION,
                "-c",
                PROBE,
                "ready",
                "required" if require_audio else "optional",
                timeout=8,
            )
            == 0
        ):
            return
        time.sleep(2)
    raise RuntimeError("Production readiness checks timed out.")


def snapshot(target=None):
    runtime = PRODUCTION / "runtime"
    source = source_path(PRODUCTION, "runtime/actualic.sqlite3")
    if target is not None and target.parent.parent.parent != runtime:
        raise RuntimeError("Unexpected backup directory.")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        checked(db)
        if target is not None:
            with closing(sqlite3.connect(target)) as duplicate:
                db.backup(duplicate, pages=256)
                checked(duplicate)


@contextmanager
def release_lock(runtime):
    guard = runtime / "local-release.guard"
    if guard.resolve() != guard or guard.is_symlink():
        raise RuntimeError("The release lock path is linked.")
    with guard.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RuntimeError("Another release console is active.") from None
        else:
            import fcntl

            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError("Another release console is active.") from None
        yield


def journal_path():
    path = PRODUCTION / "runtime" / "local-release-pending.json"
    if path.resolve() != path:
        raise RuntimeError("The release journal path is linked.")
    return path


def release_path(name, *, full=False):
    if name == MANIFEST:
        return True
    if SOURCE.fullmatch(name) and name not in BLOCKED:
        return True
    if not full:
        return False
    if name in {
        "bot.py",
        "community/music.py",
        "community/music_controls.py",
        "config/release_notes.json",
        "config/requirements.txt",
        "config/requirements-dev.txt",
        "config/requirements-music.txt",
    }:
        return True
    if re.fullmatch(r"(?:release notes/)?[A-Z0-9_]+\.md", name):
        return True
    return bool(
        re.fullmatch(r"(?:database|management)/[A-Za-z0-9_-]+\.py", name)
        and name not in {"management/audio_node.py", "management/migrate.py"}
    )


def restore_cutover(backup, changes, audio, *, full=False):
    """Restore source only. Validate every backup and target before changing either."""
    if backup.resolve() != backup or not backup.is_dir() or not changes:
        raise RuntimeError("The cutover backup is unavailable.")
    pending = []
    for name, (before, after) in changes.items():
        if not release_path(name, full=full):
            raise RuntimeError("The cutover journal contains an excluded file.")
        target = PRODUCTION / name
        actual = digest(source_path(PRODUCTION, name)) if target.exists() else None
        if target.resolve() != target or actual not in (before, after):
            raise RuntimeError(
                f"Source changed after the interrupted release: {name}. Review the backup manually."
            )
        previous = None
        if before is not None:
            previous = source_path(backup / "source", name)
            if digest(previous) != before:
                raise RuntimeError(f"Backup verification failed for {name}.")
        if actual != before:
            pending.append((target, previous, name))
    operation("stop")
    for target, previous, name in reversed(pending):
        if previous is not None:
            publish(previous, target)
        else:
            saved = backup / "rolled-back" / name
            if saved.resolve() != saved:
                raise RuntimeError("The rollback destination is linked.")
            saved.parent.mkdir(parents=True, exist_ok=True)
            target.replace(saved)
    for name, (before, _) in changes.items():
        target = PRODUCTION / name
        restored = digest(source_path(PRODUCTION, name)) if target.exists() else None
        if target.resolve() != target or restored != before:
            raise RuntimeError(f"Could not verify restored source: {name}.")
    operation("start")
    wait_ready(audio)
    snapshot()


def recover_interrupted(show):
    if not available() or PRODUCTION.resolve() != PRODUCTION:
        raise RuntimeError("Open the local development console to recover a release.")
    path = journal_path()
    with release_lock(path.parent):
        if not path.is_file():
            raise RuntimeError("No interrupted release was found.")
        state = load_json(path)
        backup = state.get("backup")
        if not isinstance(backup, str) or not re.fullmatch(
            r"release-local-[0-9TZ]+", backup
        ):
            raise RuntimeError("The interrupted release journal needs manual review.")
        restore_cutover(
            path.parent / "actualic_backups" / backup,
            state["changes"],
            state["audio"],
            full=state.get("kind") == "full",
        )
        path.unlink()
    show("Previous release restored and verified.")


def deploy(selection, show):
    current = candidates()
    if (
        not selection
        or bundle(selection, current) != selection
        or any(current.get(name) != versions for name, versions in selection.items())
    ):
        raise RuntimeError("The selected files changed. Reopen the release preview.")
    tokens = [
        dotenv_values(source_path(root, "config/.env")).get("DISCORD_TOKEN")
        for root in (DEVELOPMENT, PRODUCTION)
    ]
    if not all(tokens) or tokens[0] == tokens[1]:
        raise RuntimeError(
            "Development and production must have separate configured bot tokens."
        )

    runtime = PRODUCTION / "runtime"
    if runtime.resolve() != runtime:
        raise RuntimeError("The production runtime folder is linked.")
    with release_lock(runtime), TemporaryDirectory(
        prefix="actualic-release-"
    ) as folder:
        journal = journal_path()
        if journal.exists():
            raise RuntimeError(
                "Recover the interrupted release before starting another."
            )
        stage = Path(folder).resolve()
        previous_manifest = source_path(PRODUCTION, MANIFEST)
        manifest_hash = digest(previous_manifest)
        additions = {name for name, (before, _) in selection.items() if before is None}
        baseline = {}
        for name in manifest(PRODUCTION) | set(selection) | {MANIFEST}:
            # The manifest also contains documentation and test fixtures, never runtime configuration.
            if not re.fullmatch(
                r"release notes/[A-Z_]+\.md", name
            ) and not re.fullmatch(
                r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_.-]+)*\.[a-zA-Z0-9]+", name
            ):
                raise RuntimeError(
                    "The production source manifest contains an invalid path."
                )
            if name.split("/")[0] in {"legacy", "runtime", "sessions"} or (
                name.startswith("config/")
                and not re.fullmatch(r"config/requirements[-a-z]*\.txt", name)
            ):
                raise RuntimeError(
                    "The production source manifest contains an excluded path."
                )
            src = source_path(DEVELOPMENT if name in selection else PRODUCTION, name)
            dest = stage / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            staged_content = src.read_bytes()
            dest.write_bytes(staged_content)
            if name not in selection:
                baseline[name] = sha256(staged_content).hexdigest()
        if additions:
            path = stage / MANIFEST
            path.write_text(
                path.read_text(encoding="utf-8").rstrip()
                + "\n"
                + "\n".join(sorted(additions))
                + "\n",
                encoding="utf-8",
            )
        for name, (_, after) in selection.items():
            if digest(stage / name) != after:
                raise RuntimeError("Staged content differs from the preview.")
        log_path = DEVELOPMENT / "runtime" / "release-check.log"
        if (
            log_path.resolve() != log_path
            or log_path.parent.resolve() != log_path.parent
        ):
            raise RuntimeError("The local release log path is linked.")
        summary = []

        def diagnostic(message):
            summary.append(message)
            show(message)

        show("Testing the selected changes against a clean copy of production…")
        try:
            failed = run_suite(stage, diagnostic)
        finally:
            with NamedTemporaryFile(dir=log_path.parent, delete=False) as output:
                output.write(("\n".join(summary) + "\n").encode())
            Path(output.name).replace(log_path)
        if failed:
            raise RuntimeError(
                "Release tests failed. Review runtime/release-check.log, check Python 3.14 and verify the included files."
            )
        current = candidates()
        if any(current.get(name) != versions for name, versions in selection.items()):
            raise RuntimeError("The selected files changed during testing.")

        backups = runtime / "actualic_backups"
        if backups.resolve() != backups:
            raise RuntimeError("The production backup folder is linked.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = backups / f"release-local-{stamp}"
        backup.mkdir(parents=True)
        snapshot(backup / "before-cutover.sqlite3")
        for name, (before, _) in selection.items():
            if before is None:
                continue
            target = backup / "source" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            publish(source_path(PRODUCTION, name), target)
            if digest(target) != before:
                raise RuntimeError("The production backup differs from the preview.")
        if additions:
            target = backup / "source" / MANIFEST
            target.parent.mkdir(parents=True, exist_ok=True)
            publish(previous_manifest, target)
            if digest(target) != manifest_hash:
                raise RuntimeError("The production manifest changed during staging.")
        (backup / "files.json").write_text(
            json.dumps(
                {
                    "updated": [name for name in selection if name not in additions],
                    "added": sorted(additions),
                    "manifest_updated": bool(additions),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        (backup / "ROLLBACK.txt").write_text(
            "Stop the production bot. Restore each file in files.json from the "
            "source folder to its matching project path. Move added files aside and restore "
            "the production manifest if changed, then start production. "
            "Keep the current database unless an offline database restore is needed "
            "and you have reviewed writes made since cutover.\n",
            encoding="utf-8",
        )
        show(f"Verified database and source backup saved to {backup}")
        for name, old_hash in baseline.items():
            if digest(source_path(PRODUCTION, name)) != old_hash:
                raise RuntimeError(
                    "Production source changed during testing. Reopen the preview."
                )
        # Configured services are release requirements. A failed preflight is
        # actionable and must not downgrade a requested service to optional.
        audio = bool(dotenv_values(PRODUCTION / "config/.env").get("LAVALINK_PASSWORD"))
        if audio and run(PRODUCTION, "-c", PROBE, "audio") != 0:
            raise RuntimeError("Configured Lavalink did not pass preflight.")
        changes = dict(selection)
        if additions:
            changes[MANIFEST] = (manifest_hash, digest(stage / MANIFEST))
        save_json(journal, {"backup": backup.name, "changes": changes, "audio": audio})
        try:
            operation("stop")
            snapshot(backup / "after-stop.sqlite3")
            for name, (before, _) in selection.items():
                target = PRODUCTION / name
                if before is None:
                    if target.exists() or target.resolve() != target:
                        raise RuntimeError("An added file collides with production.")
                    target.parent.mkdir(parents=True, exist_ok=True)
                elif digest(source_path(PRODUCTION, name)) != before:
                    raise RuntimeError("Production changed before cutover.")
                publish(stage / name, target)
            if additions:
                if digest(previous_manifest) != manifest_hash:
                    raise RuntimeError(
                        "The production manifest changed before cutover."
                    )
                publish(stage / MANIFEST, previous_manifest)
            operation("start")
            wait_ready(audio)
            snapshot()
        except (Exception, KeyboardInterrupt):
            show(
                "Deployment interrupted or health check failed. Restoring the previous source…"
            )
            restore_cutover(backup, changes, audio)
            journal.unlink()
            raise RuntimeError("Previous release restored and verified.") from None
        journal.unlink()
        show("Production is ready with the selected changes.")
