"""Refuse stale VPS source uploads through either console."""

import io
import json
import re
import subprocess
import tarfile


def release_version(root) -> str | None:
    try:
        data = json.loads((root / "config/release_notes.json").read_text(encoding="utf-8-sig"))
        return data["version"] if isinstance(data.get("version"), str) else None
    except (OSError, ValueError, AttributeError):
        return None


def version_key(text: object) -> tuple[int, ...] | None:
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"(\d{4})\.(\d{2})\.(\d{2})\.([0-9]{1,9})(?:-dev)?", text or "")
    return tuple(map(int, match.groups())) if match else None


def backwards(folder, local, live, *, same_allowed):
    """Why uploading this folder would replace the live bot with older code, or None if it's newer."""
    live_key = version_key(live)
    local_key = version_key(local)
    if live_key is None:
        return "The live version isn't known yet, so Update can't check it won't go backwards. Try again shortly."
    if local_key is None:
        return f"{folder} has no readable release version in config/release_notes.json."
    if not same_allowed and local.endswith("-dev"):
        return "Production Update requires a production release. Nothing was sent."
    if local_key < live_key or (local_key == live_key and not same_allowed):
        return (f"{folder} is {local}, but the VPS runs {live}. Uploading it would roll the bot back, "
                "so nothing was sent. Package the release from a newer source.")
    return None


def prepare_update(instance, folder, call, archive):
    """Check the target's fresh version and verify the archive before uploading."""
    local = release_version(folder)
    try:
        live = json.loads(call(instance, "status"))["bots"][instance]["version"]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        live = None
    problem = backwards(folder, local, live, same_allowed=instance == "development")
    if problem:
        return None, problem
    package = archive(folder)
    try:
        with tarfile.open(fileobj=io.BytesIO(package), mode="r:gz") as bundle:
            entry = bundle.getmember("config/release_notes.json")
            if not entry.isfile() or entry.size > 65536:
                raise ValueError("Invalid release metadata")
            with bundle.extractfile(entry) as stream:
                packed = json.load(stream)["version"]
    except (OSError, tarfile.TarError, ValueError, KeyError, TypeError, EOFError):
        packed = None
    if packed != local:
        return None, "The archive version differs from the checked source. Build the release again."
    return package, None
