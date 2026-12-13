"""Lifecycle of this project's private loopback Lavalink instance."""

import os
from pathlib import Path
import shutil
import subprocess
import time
import urllib.request
import json
import logging
import psutil
from dotenv import dotenv_values
from core.paths import ROOT, CONFIG

HOME = ROOT / "audio"
PORT = 2334
# The SoundCloud plugin is compiled against this server's bundled lavaplayer.
# Rebuild and retest the plugin (see audio/README.md) before changing either.
LAVALINK_VERSION = "4.2.2"
LAVAPLAYER_VERSION = "2.2.6"
log = logging.getLogger(__name__)


def version_mismatch(info):
    """Describe a Lavalink/lavaplayer version other than the pinned pair, else None."""
    version = info.get("version")
    server = version.get("semver") if isinstance(version, dict) else None
    player = info.get("lavaplayer")
    if (server, player) == (LAVALINK_VERSION, LAVAPLAYER_VERSION):
        return None
    return (
        f"Lavalink {server or 'unknown'} with lavaplayer {player or 'unknown'} is running; "
        f"the SoundCloud plugin is verified with Lavalink {LAVALINK_VERSION} "
        f"and lavaplayer {LAVAPLAYER_VERSION}."
    )


def process():
    jar = str(HOME / "Lavalink.jar")
    for proc in psutil.process_iter(["name"]):
        if proc.info["name"] not in ("java.exe", "javaw.exe", "java"):
            continue
        try:
            if proc.cmdline()[1:] == ["-jar", jar] and Path(proc.cwd()) == HOME:
                return proc
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return None


def executable():
    found = shutil.which("java")
    if found:
        return found
    candidates = []
    if os.getenv("JAVA_HOME"):
        candidates.append(
            Path(os.environ["JAVA_HOME"])
            / ("bin/java.exe" if os.name == "nt" else "bin/java")
        )
    candidates.extend(
        sorted(
            (
                Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Eclipse Adoptium"
            ).glob("jdk-*/bin/java.exe"),
            reverse=True,
        )
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise RuntimeError("Install Java 17 or newer for Lavalink.")


def ready(password):
    port = int(os.getenv("ACTUALIC_LAVALINK_PORT") or PORT)
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/v4/info", headers={"Authorization": password}
    )
    try:
        with urllib.request.urlopen(request, timeout=1) as response:
            info = json.load(response)
        healthy = set(info["sourceManagers"]) == {"soundcloud"} and any(
            p["name"] == "dizzybot-sources" for p in info["plugins"]
        )
        mismatch = healthy and version_mismatch(info)
        if mismatch:
            log.warning(mismatch)
        return healthy
    except (OSError, ValueError, KeyError):
        return False


def start():
    if not (HOME / "Lavalink.jar").exists():
        return False
    password = os.getenv("LAVALINK_PASSWORD") or dotenv_values(CONFIG / ".env").get(
        "LAVALINK_PASSWORD"
    )
    if not password:
        raise RuntimeError("Missing Lavalink password.")
    p = process()
    child = None
    if not p:
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in (
                "SYSTEMROOT",
                "WINDIR",
                "TEMP",
                "TMP",
                "PATH",
                "USERPROFILE",
                "LOCALAPPDATA",
                "APPDATA",
                "PROGRAMDATA",
                "SYSTEMDRIVE",
                "HOME",
                "LANG",
                "TMPDIR",
            )
        }
        env["LOGGING_CONFIG"] = "file:./diagnostics.xml"
        env["LAVALINK_SERVER_PASSWORD"] = password
        child = subprocess.Popen(
            [executable(), "-jar", str(HOME / "Lavalink.jar")],
            cwd=HOME,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    for _ in range(60):
        if child and child.poll() is not None:
            break
        if ready(password) and process() is not None:
            return child is not None
        time.sleep(0.5)
    if child and child.poll() is None:
        child.terminate()
        child.wait(8)
    raise RuntimeError(
        "Private Lavalink startup failed. Check Java, plugins and port 2334."
    )


def stop():
    proc = process()
    if proc:
        proc.terminate()
        proc.wait(10)
