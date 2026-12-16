"""Check this machine can run and release Actualic: one line per finding, with how to fix it.

Read-only. Settings are reported by name only; no value from config/.env is ever shown or logged.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from core.paths import CONFIG, ROOT, RUNTIME

OK, INFO, WARN, FAIL = "ok", "info", "warn", "fail"
MANIFEST = "management/source-manifest.txt"
PIN = re.compile(r"^([A-Za-z0-9_.\-]+)\s*(==|>=)\s*([^\s;#]+)")
# Settings that only work together: some set and some empty means the feature stays off.
TOGETHER = {
    "Last.fm": ("LASTFM_API_KEY", "LASTFM_API_SECRET"),
    "Twitch alerts": ("TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET"),
    "Web verification": ("ACTUALIC_VERIFY_ORIGIN", "ACTUALIC_VERIFY_EDGE_KEY",
                         "ACTUALIC_TURNSTILE_SITE_KEY", "ACTUALIC_TURNSTILE_SECRET"),
    "Dashboard tunnel": ("ACTUALIC_DASHBOARD_CLOUD_ORIGIN", "ACTUALIC_DASHBOARD_CLOUD_KEY"),
}
EXTRAS = {  # requirements file: what goes missing without it
    "config/requirements-console.txt": "the animated control centre (plain menus still work)",
    "config/requirements-image.txt": "ImageScan",
    "config/requirements-music.txt": "music playback",
}


@dataclass(frozen=True)
class Finding:
    level: str
    area: str
    message: str
    fix: str | None = None


def pins(path):
    found = []
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        match = PIN.match(line.strip())
        if match:
            found.append(match.groups())
    return found


def installed(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def check_python():
    version = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info < (3, 12):
        return [Finding(FAIL, "python", f"Python {version} is too old.", "Install Python 3.14 and run with py -3.14.")]
    return [Finding(OK, "python", f"Python {version}.")]


def check_packages(root=ROOT, version_of=installed):
    out = []
    required = root / "config/requirements.txt"
    missing, different = [], []
    for name, operator, wanted in pins(required):
        have = version_of(name)
        if have is None:
            missing.append(name)
        elif operator == "==" and have != wanted:
            different.append(f"{name} {have} (releases use {wanted})")
    if missing:
        out.append(Finding(FAIL, "packages", f"Missing: {', '.join(missing)}.",
                           "py -3.14 -m pip install -r config/requirements.txt"))
    if different:
        out.append(Finding(WARN, "packages", "Different from the release: " + "; ".join(different) + ".",
                           "Tests here may not match the VPS. py -3.14 -m pip install -r config/requirements.txt"))
    if not missing and not different:
        out.append(Finding(OK, "packages", "Core packages match config/requirements.txt."))
    for name, feature in EXTRAS.items():
        path = root / name
        if not path.is_file():
            continue
        absent = [package for package, _, _ in pins(path) if version_of(package) is None]
        if absent:
            out.append(Finding(INFO, "packages", f"Without {', '.join(absent)}: no {feature} on this machine.",
                               f"python -m pip install -r {name}"))
        else:
            out.append(Finding(OK, "packages", f"Optional packages installed for {feature}."))
    return out


def read_env(path):
    """Names of settings with a value. Values are read only to test for emptiness."""
    if not path.is_file():
        return None
    from dotenv import dotenv_values

    return {name for name, value in dotenv_values(path).items() if value and value.strip()}


def documented(example):
    if not example.is_file():
        return set()
    return set(re.findall(r"^([A-Z][A-Z0-9_]+)=", example.read_text(encoding="utf-8-sig"), re.MULTILINE))


def check_settings(config=CONFIG):
    env = read_env(config / ".env")
    if env is None:
        return [Finding(FAIL, "settings", "config/.env doesn't exist.",
                        "Run `python -m management.cli setup` for guided setup.")]
    out = []
    if "DISCORD_TOKEN" not in env:
        out.append(Finding(FAIL, "settings", "DISCORD_TOKEN is empty, so the bot can't sign in.",
                           "Add the bot token from the Discord Developer Portal to config/.env."))
    else:
        out.append(Finding(OK, "settings", "DISCORD_TOKEN is set."))
    for feature, names in TOGETHER.items():
        have = [name for name in names if name in env]
        if have and len(have) < len(names):
            empty = [name for name in names if name not in env]
            out.append(Finding(WARN, "settings", f"{feature} is half set up: {', '.join(empty)} empty.",
                               f"Fill in {', '.join(empty)} in config/.env, or clear the others."))
    if "ACTUALIC_VERIFY_ORIGIN" in env and "ACTUALIC_DASHBOARD_SECRET" not in env:
        out.append(Finding(WARN, "settings", "Web verification needs ACTUALIC_DASHBOARD_SECRET too.",
                           "Add the dashboard secret, or clear the verification settings."))
    unknown = sorted(env - documented(config / ".env.example"))
    if unknown:
        out.append(Finding(INFO, "settings", f"Not in .env.example: {', '.join(unknown)}.",
                           "Check these for typos; Actualic ignores names it doesn't use."))
    return out


def check_modules(discover=None):
    from core.modules import Registry

    try:
        reg = discover() if discover else Registry.discover()
    except Exception as error:
        return [Finding(FAIL, "modules", f"The module list doesn't load: {type(error).__name__}: {error}",
                        "Run: scripts\\actualic.bat module check")]
    off = []
    for module in reg.modules:
        if not reg.ready(module):
            off.append(f"{module.name} ({reg.states[module.name]})")
    if off:
        return [Finding(INFO, "modules", f"Off here: {'; '.join(off)}.", "Each line says what it needs.")]
    return [Finding(OK, "modules", f"All {len(reg.modules)} modules load here.")]


def check_manifest(root=ROOT):
    path = root / MANIFEST
    if not path.is_file():
        return [Finding(FAIL, "release", f"{MANIFEST} is missing, so nothing can be released.")]
    names = [line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    out = []
    sessions = [name for name in names if name.split("/")[0] in ("sessions", "actualic_sessions")]
    if sessions:
        out.append(Finding(FAIL, "release", f"Sessions files are listed for release: {', '.join(sessions[:3])}.",
                           "Actualic Sessions is development-only. Remove them from the manifest."))
    missing = [name for name in names if not (root / name).is_file()]
    if missing:
        more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
        out.append(Finding(FAIL, "release", f"Listed but missing: {', '.join(missing[:5])}{more}.",
                           "Restore the files or remove them from the manifest."))
    if not out:
        out.append(Finding(OK, "release", f"All {len(names)} release files are present."))
    notes = root / "config/release_notes.json"
    try:
        version = json.loads(notes.read_text(encoding="utf-8-sig"))["version"]
        out.append(Finding(OK, "release", f"Release notes are for {version}."))
    except (OSError, ValueError, KeyError, TypeError):
        out.append(Finding(FAIL, "release", "config/release_notes.json is missing or has no version.",
                           "Every release needs a new version in the release notes."))
    return out


def check_runtime(runtime=RUNTIME, root=ROOT):
    out = []
    if not runtime.exists():
        out.append(Finding(INFO, "runtime", "runtime/ doesn't exist yet; the bot creates it on first start."))
    elif os.access(runtime, os.W_OK):
        out.append(Finding(OK, "runtime", "runtime/ is writable."))
    else:
        out.append(Finding(FAIL, "runtime", "runtime/ isn't writable.",
                           "Check the folder's permissions; the bot keeps its databases there."))
    free = shutil.disk_usage(runtime if runtime.exists() else root).free
    if free < 2**30:
        out.append(Finding(WARN, "runtime", f"Only {free / 2**20:.0f} MB free on this drive.",
                           "Backups and SQLite need room to write. Free some space."))
    try:
        from security.image_classifier import MODEL_PATH, MODEL_SIZE
    except Exception:
        MODEL_PATH = MODEL_SIZE = None
    if MODEL_PATH is not None:
        if not MODEL_PATH.is_file():
            out.append(Finding(INFO, "runtime", "The ImageScan model isn't downloaded here.",
                               "It downloads on first use after ?imagescan is turned on."))
        elif MODEL_PATH.stat().st_size != MODEL_SIZE:
            out.append(Finding(WARN, "runtime", "The ImageScan model is the wrong size; it'll be refused.",
                               f"Delete {MODEL_PATH.name} from runtime/models so it downloads again."))
    leftovers = [path for path in root.glob("tmp*") if path.is_dir()]
    if leftovers:
        out.append(Finding(INFO, "runtime", f"{len(leftovers)} leftover tmp* folders in the repository.",
                           "Old test runs left them; they're safe to delete."))
    return out


def check_tools(root=ROOT, run=subprocess.run):
    out = []
    try:
        from management.console import vps_console_path

        configured = vps_console_path()
    except Exception:
        configured = None
    if configured:
        out.append(Finding(OK, "tools", "The VPS console is configured."))
    else:
        out.append(Finding(INFO, "tools", "No VPS console here, so the control centre manages this PC only.",
                           "Add config/vps-console.local.json to manage the VPS bots."))
    if shutil.which("git") is None:
        out.append(Finding(INFO, "tools", "git isn't on PATH, so release diffs are unavailable."))
        return out
    try:
        status = run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return out
    if status.returncode:
        out.append(Finding(INFO, "tools", "This folder isn't a git checkout, so release diffs are unavailable."))
        return out
    changed = [row for row in status.stdout.splitlines() if row.strip()]
    if changed:
        out.append(Finding(INFO, "tools", f"{len(changed)} uncommitted change{'s' * (len(changed) != 1)}.",
                           "Releases are built from commits; commit what should ship."))
    else:
        out.append(Finding(OK, "tools", "No uncommitted changes."))
    return out


CHECKS = (check_python, check_packages, check_settings, check_modules, check_manifest, check_runtime, check_tools)


def run_checks(checks=CHECKS):
    findings = []
    for check in checks:
        try:
            findings += check()
        except Exception as error:  # one broken check mustn't hide the rest
            findings.append(Finding(WARN, check.__name__.removeprefix("check_"),
                                    f"This check failed: {type(error).__name__}."))
    return findings


MARKS = {OK: "✓", INFO: "·", WARN: "▲", FAIL: "✗"}


def report(findings):
    lines = []
    for item in findings:
        lines.append(f"{MARKS[item.level]} {item.area:<9} {item.message}")
        if item.fix and item.level != OK:
            lines.append(f"  {'':<9} → {item.fix}")
    counts = {level: sum(item.level == level for item in findings) for level in (FAIL, WARN)}
    lines.append(f"{counts[FAIL]} problem{'s' * (counts[FAIL] != 1)}, {counts[WARN]} warning{'s' * (counts[WARN] != 1)}.")
    return lines
