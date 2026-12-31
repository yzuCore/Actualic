"""Open Actualic Studio's apps, each in its own terminal, on live data where they can reach it, or on samples."""

import argparse
from html import escape
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sqlite3

HERE = Path(__file__).resolve().parent


def home_of(folder):
    inside = folder.parts[-4:-1]
    return folder.parents[3] if inside == ("runtime", "shell", "packages") else folder


FOLDER = "ACTUALIC_STUDIO_FOLDER"
ROOT = Path(os.environ[FOLDER]) if os.environ.get(FOLDER) else home_of(HERE.parent)
MAX_INPUT = 2 * 1024 * 1024
APPS = {
    "laboratory": ("Laboratory", "Rehearse a failure and inspect the recovery."),
    "atlas": ("Atlas", "Inspect the rooms, roles and permission changes in a server plan."),
    "blueprint": ("Blueprint", "Trace commands, imports, schema and tests through the source."),
    "archive": ("Archive", "Explore a personal listening export on this device."),
    "frequencies": ("Frequencies", "Inspect a saved Lavalink node report and playback queue."),
    "composer": ("Composer", "Arrange automation rules and rehearse a trigger."),
    "timeline": ("Timeline", "Explore aggregated server events by date."),
}

TERMINAL_ONLY = ("museum",)


def load_input(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        raise ValueError("Choose a JSON input smaller than 2 MiB.")
    return json.loads(data)


def app_data(app, payload, compare):
    if app == "laboratory":
        from ecosystem.simulation import laboratory

        return laboratory()
    if app == "atlas":
        from ecosystem.simulation import atlas

        return atlas(payload)
    if app == "blueprint":
        from ecosystem.blueprint import blueprint

        return blueprint(ROOT, compare)
    if app in {"frequencies", "composer"}:
        from ecosystem.workflows import composer, frequencies

        return (composer if app == "composer" else frequencies)(payload)
    return None


def build(app, destination, *, payload=None, compare=None):
    name, subtitle = APPS[app]
    data = json.dumps(app_data(app, payload, compare), ensure_ascii=False, allow_nan=False)
    data = data.replace("<", r"\u003c")
    destination.mkdir(parents=True, exist_ok=True)
    (destination / f"{app}.html").write_text(
        (HERE / "page.html").read_text(encoding="utf-8").format(
            app=app, name=escape(name), subtitle=escape(subtitle), data=data,
            css=(HERE / "style.css").read_text(encoding="utf-8"),
            script=(HERE / "app.js").read_text(encoding="utf-8"),
        ),
        encoding="utf-8",
    )


def studio_app(args, payload):
    from ecosystem.studio.launch import build as build_studio
    from ecosystem.studio.sources import Sources
    from management.control_centre.__main__ import reduced_motion_enabled

    sources = None if getattr(args, "sample", True) else Sources(ROOT)
    return build_studio(args.app or "home", payload, root=ROOT, store=args.store, compare=args.compare,
                        export=args.export, reduced_motion=reduced_motion_enabled(args.reduced_motion),
                        source=args.input.name if args.input else None, sources=sources)


def separate_app(args, payload):
    from ecosystem.apps.open import make
    from ecosystem.studio.sources import Sources
    from management.control_centre.__main__ import reduced_motion_enabled

    sources = None if getattr(args, "sample", True) else Sources(ROOT)
    return make(args.app or "studio", root=ROOT, sample=sources is None, payload=payload, store=args.store, compare=args.compare,
                export=args.export, source=args.input.name if args.input else None, sources=sources,
                still=reduced_motion_enabled(args.reduced_motion), prefs_home=ROOT / "runtime" / "studio")


def run_app(args, payload):
    if args.app == "classic":
        args.app = None
        return studio_app(args, payload).run()
    from ecosystem.apps.open import name_window

    app = separate_app(args, payload)
    name_window(args.app)
    app.run()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", nargs="?", choices=(*APPS, *TERMINAL_ONLY, "classic", "all"),
                        help="the app to open; leave out for the launcher, or use classic for the older Studio with rooms")
    parser.add_argument("--out", type=Path, help="generate a legacy offline HTML export")
    parser.add_argument("--input", type=Path, help="read a local JSON file")
    parser.add_argument("--compare", help="Git revision for Blueprint's change view")
    parser.add_argument("--store", type=Path, help="private Archive SQLite database")
    parser.add_argument("--export", type=Path, help="new JSON export path for Composer")
    parser.add_argument("--reduced-motion", action="store_true", help="show no animation")
    parser.add_argument("--sample", action="store_true", help="show sample data instead of live sources")
    args = parser.parse_args(argv)
    allowed_input = {"atlas", "composer", "frequencies"}
    if args.out is None:
        allowed_input.update(("archive", "timeline"))
    if args.out is not None and args.app is None:
        parser.error("Choose an app, or all, to export.")
    if args.out is not None and args.app == "classic":
        parser.error("The older Studio opens in the terminal only.")
    if args.out is not None and args.app in TERMINAL_ONLY:
        parser.error("The Museum opens in the terminal only.")
    if args.input and args.app not in allowed_input:
        parser.error("This app does not use a JSON input in the selected mode.")
    if args.compare and args.app not in {"blueprint", "all"}:
        parser.error("--compare is for Blueprint.")
    if args.store and (args.app != "archive" or args.out):
        parser.error("--store is for the terminal Archive.")
    if args.export and (args.app != "composer" or args.out):
        parser.error("--export is for the terminal Composer.")
    if args.out is None:
        if args.app == "all":
            parser.error("Studio opens one app at a time. Use all only with --out.")
        if not all(find_spec(name) for name in ("textual", "numpy")):
            parser.error("Install the optional packages in config/requirements-console.txt.")
    try:
        payload = load_input(args.input) if args.input else None
        if args.out is None:
            run_app(args, payload)
        else:
            for app in APPS if args.app == "all" else (args.app,):
                build(app, args.out, payload=payload, compare=args.compare)
                print(args.out / f"{app}.html")
    except sqlite3.Error:
        parser.error("Archive could not open or update the local database. Check the file and permissions.")
    except (OSError, ValueError, RecursionError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
