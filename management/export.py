from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED
from core.paths import ROOT


MANIFEST = "management/source-manifest.txt"
EXPORT_METADATA = "source-export.json"


def write_source(archive, root):
    manifest = root / MANIFEST
    if manifest.resolve() != manifest:
        raise ValueError("Unsafe source manifest")
    names = dict.fromkeys([*manifest.read_text(encoding="utf-8-sig").splitlines(), MANIFEST])
    for name in filter(None, names):
        path = PurePosixPath(name)
        source = root / name
        if (
            path.as_posix() != name
            or "\\" in name
            or any(part.startswith(".") or part in {"runtime", "legacy", "node_modules"} for part in path.parts)
            or name in {"config/session.key", "config/update_config.json", "audio/application.yml"}
            or name == EXPORT_METADATA
            or source.suffix in {".key", ".pem", ".fernet", ".log", ".sqlite", ".sqlite3"}
            or name.endswith(("-wal", "-shm", "-journal"))
            or not source.is_relative_to(root)
            or source.resolve() != source
            or not source.is_file()
            or source.stat().st_nlink != 1
        ):
            raise ValueError("Unsafe source path")
        archive.write(source, name)


def write_export_metadata(archive, root):
    # Read the validated file from disk: on Windows, ZipFile.write keeps a
    # backslash orig_filename, so reading it back from an open archive fails.
    notes = json.loads((root / "config/release_notes.json").read_text(encoding="utf-8-sig"))
    commit = notes.get("source_commit")
    if not commit and (root / ".git").exists():
        try:
            status = subprocess.check_output(
                ["git", "-C", str(root), "status", "--porcelain"], text=True, stderr=subprocess.DEVNULL
            )
            if not status.strip():
                commit = subprocess.check_output(
                    ["git", "-C", str(root), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL
                ).strip()
        except (OSError, subprocess.CalledProcessError):
            pass
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        commit = None
    archive.writestr(EXPORT_METADATA, json.dumps({
        "version": notes["version"],
        "commit": commit,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }, indent=2) + "\n")


def source_export(root=ROOT):
    root = root.absolute()
    destination = root.parent / (root.name + "-source.zip")
    import tempfile

    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        with ZipFile(temp, "w", ZIP_DEFLATED, strict_timestamps=False) as archive:
            write_source(archive, root)
            if "config/release_notes.json" in archive.namelist():
                write_export_metadata(archive, root)
        temp.replace(destination)
    finally:
        temp.unlink(missing_ok=True)
    return destination
