from __future__ import annotations

import argparse
import importlib.util
import os
import sys


def plain(backend):
    from rich.console import Console

    from management.control_centre.status import LABELS, classify, duration

    screen = Console(highlight=False)
    snaps = backend.snapshots()
    first = backend.instances[0]
    mood = classify(snaps[first])
    try:
        from management.control_centre import eye
        from management.control_centre.animator import AMBER, STYLES
    except ImportError:
        eye = None
    if eye is not None and screen.color_system:
        draw(screen, eye, mood, first, AMBER, STYLES)
    if backend.demo:
        screen.print("DEMO DATA: nothing here touches a real bot.")
    for name in backend.instances:
        snap = snaps[name]
        label, meaning = LABELS[classify(snap)]
        screen.print(f"{name:<11} {label:<16} {meaning:<26} {snap.version or '-':<20} up {duration(snap.uptime)}")


def draw(screen, eye, mood, first, AMBER, STYLES):
    from rich.text import Text
    from .animator import SCENES
    from .eye_preferences import load_scene, load_theme

    form, background = load_scene()
    width = max(40, min(screen.width, 110))
    look = eye.Look(iris=STYLES[mood].iris, openness=STYLES[mood].openness, pupil=STYLES[mood].pupil,
                    squint=STYLES[mood].squint, accent=AMBER if first == "beta" else None, theme=load_theme(),
                    form=form, background=SCENES[mood] if background == "auto" else background, still=True)
    frame = eye.render(width, max(12, width // 4), look, 0.0)
    for y in range(frame.chars.shape[0]):
        line = Text()
        for x in range(frame.chars.shape[1]):
            style = "#{:02x}{:02x}{:02x}".format(*frame.rgb[y, x])
            if frame.bg is not None and frame.bg[y, x].any():
                style += " on #{:02x}{:02x}{:02x}".format(*frame.bg[y, x])
            line.append(frame.chars[y, x], style=style)
        screen.print(line, no_wrap=True, crop=True)


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM") != "dumb"


def available():
    return interactive() and all(importlib.util.find_spec(name) for name in ("textual", "numpy"))


def reduced_motion_enabled(requested=False):
    return requested or os.environ.get("ACTUALIC_REDUCED_MOTION") == "1"


def launch(backend, reduced_motion=False, quality=None, record=False, releases=False):
    from management.control_centre.accounts import needed
    from management.control_centre.app import ControlCentre

    reduced = reduced_motion_enabled(reduced_motion)
    return ControlCentre(backend, reduced_motion=reduced, quality=quality, record=record, accounts=needed(backend),
                         releases=releases).run()


def guarded(backend):
    from management.control_centre.accounts import ViewOnly, needed, terminal_sign_in

    accounts = needed(backend)
    if accounts is None:
        return backend
    if not interactive():
        return ViewOnly(backend)
    person = terminal_sign_in(accounts)
    return None if person is None else backend if person[1] == "owner" else ViewOnly(backend)


def recording_path(name):
    from pathlib import Path

    from core.paths import RUNTIME
    from management.control_centre.replay import folder

    path = Path(name)
    return path if path.is_file() else folder(RUNTIME) / name


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m management.control_centre")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--vps", action="store_true", help="the deployed production and beta bots")
    source.add_argument("--demo", action="store_true", help="simulated data, for previewing the interface")
    source.add_argument("--replay", metavar="FILE", help="play back a recording (record start in the shell)")
    source.add_argument("--eye", action="store_true", help="just the eye, filling the terminal")
    parser.add_argument("--speed", type=float, default=1.0, help="replay speed, e.g. 4 for four times as fast")
    parser.add_argument("--record", action="store_true", help="record this session for replay")
    parser.add_argument("--shell", action="store_true", help="the line-based shell instead of the interface")
    parser.add_argument("-c", "--command", help="with --shell: run these commands (separated by ;) and leave")
    parser.add_argument("--plain", action="store_true", help="print a static summary instead")
    parser.add_argument("--releases", action="store_true", help="with --vps: open the release manager")
    parser.add_argument("--accounts", action="store_true", help="add people, change roles and passwords")
    parser.add_argument("--reduced-motion", action="store_true", help="no drifting, blinking or flicker")
    parser.add_argument("--quality", choices=("high", "medium", "low"), help="fix the animation quality")
    args = parser.parse_args(argv)

    if args.accounts:
        from management.control_centre.accounts import Accounts, manage

        raise SystemExit(manage(Accounts()))
    if args.eye:
        if not available():
            raise SystemExit("The eye needs a normal terminal, and: pip install -r config/requirements-console.txt")
        from management.control_centre.eye_screen import EyeApp

        EyeApp(reduced_motion_enabled(args.reduced_motion), args.quality).run()
        return
    if args.replay:
        from management.control_centre.replay import ReplayBackend

        try:
            backend = ReplayBackend(recording_path(args.replay), speed=args.speed)
        except (OSError, ValueError) as error:
            raise SystemExit(f"Can't play {args.replay}: {error}") from None
    elif args.demo:
        from management.control_centre.demo import DemoBackend

        backend = DemoBackend()
    elif args.vps:
        from management.control_centre.live import VpsBackend

        try:
            backend = VpsBackend()
        except RuntimeError as error:
            raise SystemExit(str(error)) from None
    else:
        from management.control_centre.live import LocalBackend

        backend = LocalBackend()

    if args.shell or args.command:
        from management.control_centre.shell import repl, split_commands

        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        backend = guarded(backend)
        if backend is None:
            raise SystemExit(1)
        repl(backend, split_commands(args.command) if args.command else None)
        return
    if args.plain or not available():
        if not args.plain and interactive():
            print("Textual or numpy isn't installed, so here is the plain view. "
                  "Install them with: pip install -r config/requirements-console.txt")
        backend = guarded(backend)
        if backend is None:
            raise SystemExit(1)
        plain(backend)
        return
    if launch(backend, args.reduced_motion, args.quality, args.record, args.releases) == "classic":
        classic(backend)


def classic(backend):
    if hasattr(backend, "vps"):
        sys.argv = [sys.argv[0]]
        backend.vps.main()
    elif not backend.demo:
        from management import console

        sys.argv = [sys.argv[0], "--classic"]
        console.main()


if __name__ == "__main__":
    main()
