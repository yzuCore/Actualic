"""Run with python -m management.console from the project root."""

import argparse
import time

from rich.console import Console
from rich.table import Table
from rich.live import Live
from rich.text import Text

from core import theme
from management import operations as ops
from management.monitor import LOG

screen = Console(markup=False, highlight=False)


def table(rows):
    result = Table(
        title="Actualic",
        show_header=False,
        border_style=f"#{theme.PRIMARY:06x}",
        title_style=f"bold #{theme.ACCENT:06x}",
    )
    for key, value in rows.items():
        result.add_row(key, value)
    return result


def recent_logs(mode="all"):
    try:
        with LOG.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 65536))
            if size > 65536:
                stream.readline()
            lines = stream.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    levels = {
        "warnings": {"WARNING", "ERROR", "CRITICAL"},
        "errors": {"ERROR", "CRITICAL"},
    }
    return [
        line
        for line in lines
        if len(line.split(maxsplit=3)) == 4
        and (mode == "all" or line.split(maxsplit=3)[2] in levels[mode])
    ][-18:]


def logs(mode="all"):
    screen.print(f"Live logs · {mode.title()} · Ctrl+C returns to the menu")
    try:
        with Live(console=screen, refresh_per_second=1) as live:
            while True:
                lines = recent_logs(mode)
                live.update(Text("\n".join(lines) or "Waiting for bot events…"))
                time.sleep(1)
    except KeyboardInterrupt:
        pass


def release_menu():
    from management import release

    try:
        if release.journal_path().is_file():
            screen.print("An interrupted release needs recovery before new updates.")
            if (
                screen.input(
                    "Type RECOVER to restore the previous production release > "
                ).strip()
                == "RECOVER"
            ):
                release.recover_interrupted(screen.print)
            return
        choices = release.candidates()
        if not choices:
            screen.print("No eligible source changes to release.")
            return
        screen.print(
            "Select only files you have reviewed. Selected production files will be replaced."
        )
        names = list(choices)
        for number, name in enumerate(names, 1):
            screen.print(f"{number:>3}  {name}")
        answer = screen.input(
            "File numbers separated by spaces (Enter to cancel) > "
        ).split()
        if not answer:
            return
        if any(
            not value.isascii()
            or not value.isdecimal()
            or len(value) > 5
            or not 1 <= int(value) <= len(names)
            for value in answer
        ):
            screen.print("Enter numbers from the file list.")
            return
        selected = {
            names[int(value) - 1]: choices[names[int(value) - 1]] for value in answer
        }
        selected = release.bundle(selected, choices)
        screen.print(
            "Deploy these files and dependencies to the main Dropbox bot and restart it?"
        )
        for name in selected:
            screen.print(f"  {name}")
        if screen.input("Type DEPLOY to confirm > ").strip() == "DEPLOY":
            release.deploy(selected, screen.print)
    except RuntimeError as error:
        screen.print(str(error))


def vps_console_path():
    import json
    from core.paths import CONFIG, operator_path
    from pathlib import Path

    override = operator_path("vps_console")
    if override is not None:
        return override if override.is_file() else None
    path = CONFIG / "vps-console.local.json"
    try:
        target = Path(json.loads(path.read_text(encoding="utf-8-sig"))["entrypoint"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return target if target.is_absolute() and target.is_file() else None


def export_source():
    import json
    import subprocess
    import sys
    from core.paths import CONFIG

    binding = CONFIG / "vps-console.local.json"
    try:
        settings = json.loads(binding.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        settings = {}
    if not isinstance(settings, dict):
        raise ValueError("Invalid VPS console configuration.")
    instance = settings.get("export_instance")
    if instance is not None:
        target = vps_console_path()
        if instance != "development" or target is None:
            raise ValueError("Invalid development VPS export configuration.")
        subprocess.run(
            [sys.executable, "-B", str(target), "--instance", instance, "export"],
            check=True,
        )
        return

    from management.export import source_export

    screen.print("Exporting this local installation. Use VPS Console → Export for deployed source.")
    screen.print(str(source_export()))


def run(action, log_filter="all"):
    if action == "vps":
        import subprocess
        import sys

        target = vps_console_path()
        if target is None:
            raise RuntimeError("VPS console is not configured on this PC.")
        subprocess.run([sys.executable, "-B", str(target)], check=True)
    elif action == "release":
        release_menu()
    elif action == "start":
        screen.print(ops.start())
    elif action == "stop":
        screen.print(ops.stop())
    elif action == "restart":
        ops.stop()
        screen.print(ops.start())
    elif action == "logs":
        logs(log_filter)
    elif action == "export":
        export_source()
    elif action == "backup":
        screen.print(ops.backup_today())
    elif action == "diagnostics":
        screen.print(table(ops.diagnostics()))
    elif action == "servers":
        title, rows = ops.connected_servers()
        if not rows:
            screen.print(title)
            return
        result = Table(title=title)
        for label in ("Server", "Server ID", "Owner ID", "Members", "Joined (UTC)"):
            result.add_column(label, overflow="fold")
        for row in rows:
            name = "".join(ch if ch.isprintable() else " " for ch in row["name"])
            result.add_row(
                Text(name),
                str(row["id"]),
                str(row["owner"] or "Unknown"),
                str(row["members"] if row["members"] is not None else "Unknown"),
                row["joined"] or "Unknown",
            )
        screen.print(result)
    elif action == "status":
        screen.print(table(ops.stats()))


def centre():
    """Opens the animated control centre where it can run. False means use the menu instead."""
    import importlib.util

    # Releases leave the control centre out, so an installed copy goes straight to the menu.
    if importlib.util.find_spec("management.control_centre") is None:
        return False
    try:
        from management.control_centre.__main__ import available, launch

        if not available():
            return False
        from management.control_centre.live import LocalBackend

        return launch(LocalBackend()) != "classic"
    except Exception as error:
        screen.print(
            f"The control centre couldn't start ({type(error).__name__}); using the menu."
        )
        return False


def main():
    from management.release import available

    actions = (
        "status",
        "start",
        "stop",
        "restart",
        "logs",
        "backup",
        "diagnostics",
        "servers",
        "export",
        *(("release",) if available() and not vps_console_path() else ()),
        *(("vps",) if vps_console_path() else ()),
        "quit",
    )
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", choices=actions)
    parser.add_argument(
        "--filter",
        choices=("all", "warnings", "errors"),
        default="all",
        help="Severity filter for live logs",
    )
    parser.add_argument(
        "--classic", action="store_true", help="Use this menu instead of the control centre"
    )
    args = parser.parse_args()
    if not args.action and not args.classic and centre():
        return
    while True:
        try:
            if args.action:
                run(args.action, args.filter)
                return
            screen.print(table(ops.stats()))
            screen.print(
                "  ".join(
                    f"{i} {action.title()}" for i, action in enumerate(actions, 1)
                )
            )
            screen.print("Shortcuts: l logs · s servers · d diagnostics · q quit")
            answer = screen.input("Action or number > ").strip().lower()
            answer = {"l": "logs", "s": "servers", "d": "diagnostics", "q": "quit"}.get(
                answer, answer
            )
            action = (
                actions[int(answer) - 1]
                if answer in tuple(str(i) for i in range(1, len(actions) + 1))
                else answer
            )
            if action == "quit":
                return
            if action in actions:
                log_filter = "all"
                if action == "logs":
                    log_filter = (
                        screen.input("Filter [all/warnings/errors] > ").strip().lower()
                        or "all"
                    )
                    if log_filter not in {"all", "warnings", "errors"}:
                        screen.print("Choose all, warnings, or errors.")
                        continue
                run(action, log_filter)
            else:
                screen.print("Choose a listed action.")
        except KeyboardInterrupt, EOFError:
            return
        except Exception as error:
            screen.print(
                f"Operation failed ({type(error).__name__}). Check the bot process, file permissions and diagnostics."
            )
            if args.action:
                raise SystemExit(1) from None


if __name__ == "__main__":
    main()
