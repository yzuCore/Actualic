import tomllib
from os.path import abspath
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
RUNTIME = ROOT / "runtime"


def operator_path(name, fallback=None):
    source = CONFIG / "targets.toml"
    try:
        with source.open("rb") as stream:
            settings = tomllib.load(stream)
    except FileNotFoundError:
        return fallback
    except (OSError, ValueError) as error:
        raise ValueError("Cannot read config/targets.toml.") from error
    value = settings.get(name)
    if value is None:
        return fallback
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} in config/targets.toml must be an absolute path or relative to the checkout.")
    path = Path(value).expanduser()
    return Path(abspath(ROOT / path))
