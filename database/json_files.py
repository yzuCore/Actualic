import json, os, tempfile
from pathlib import Path


def load_json(path):
    path = Path(path)
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError, OSError:
        raise RuntimeError(
            f"Cannot load {path.name}; restore or repair before starting."
        ) from None
    if not isinstance(value, dict):
        raise RuntimeError(f"{path.name} must contain a JSON object")
    return value


def save_json(path, value):
    """Write a JSON object atomically. Refuses anything load_json would later refuse to read."""
    path = Path(path)
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    # NaN and Infinity aren't JSON; other tools (and strict readers) can't load a file holding them.
    text = json.dumps(value, indent=4, ensure_ascii=False, allow_nan=False)
    if path.exists():
        load_json(path)
    fd, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=path.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
