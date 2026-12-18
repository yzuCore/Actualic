"""Try Citrus scripts on your computer, without Discord.

    py -m citrus                                  open the executor (needs textual and numpy)
    py -m citrus open scripts/coinflip.lua        open the executor with this script
    py -m citrus check scripts/coinflip.lua
    py -m citrus run scripts/coinflip.lua coinflip
    py -m citrus run scripts/counter.lua count add 5
"""
import argparse
import json
from pathlib import Path
import sys

from citrus import engine

ORANGE, DIM, RED, RESET = "\033[38;5;208m", "\033[2m", "\033[31m", "\033[0m"


def show(reply):
    if reply.get("kind") == "text":
        print(reply.get("text", ""))
        return
    bar = f"{ORANGE}▌{RESET} "
    for value, style in ((reply.get("title"), "\033[1m"), (reply.get("description"), "")):
        for line in (value or "").splitlines() if value else ():
            print(bar + style + line + RESET)
    for item in reply.get("fields", []):
        print(f"{bar}\033[1m{item.get('name')}{RESET}  {item.get('value')}")
    if reply.get("footer"):
        print(f"{bar}{DIM}{reply['footer']}{RESET}")
    print()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="citrus", description="Check and run Citrus scripts locally.")
    actions = parser.add_subparsers(dest="action")
    opening = actions.add_parser("open", help="Open the executor, optionally with these scripts.")
    opening.add_argument("scripts", nargs="*", type=Path)
    opening.add_argument("--still", action="store_true", help="Keep the orange still.")
    check = actions.add_parser("check", help="Load a script and list its commands.")
    check.add_argument("script", type=Path)
    run = actions.add_parser("run", help="Run one of a script's commands.")
    run.add_argument("script", type=Path)
    run.add_argument("command")
    run.add_argument("words", nargs="*")
    run.add_argument("--store", type=Path, help="A JSON file that keeps the stores between runs.")
    options = parser.parse_args(argv)
    if options.action in (None, "open"):
        try:
            from citrus.executor import run as open_executor
        except ImportError:
            print("The executor needs textual and numpy: py -m pip install textual numpy")
            return 2
        open_executor(getattr(options, "scripts", ()), getattr(options, "still", False))
        return 0
    if not engine.available():
        print("Citrus needs lupa: py -m pip install -r requirements.txt")
        return 2
    source = options.script.read_text(encoding="utf-8")
    try:
        if options.action == "check":
            for command in engine.load_script(source, options.script.name):
                extra = f"  {DIM}needs {command.permission}{RESET}" if command.permission else ""
                print(f"{ORANGE}{command.name}{RESET}  {command.description}{extra}")
            return 0
        saved = json.loads(options.store.read_text(encoding="utf-8")) if options.store and options.store.exists() else {}
        text = " ".join(options.words)
        context = {"args": options.words, "text": text, "prefix": "?",
                   "author": {"id": "1", "name": "you", "display_name": "You", "mention": "@You"},
                   "server": {"id": "1", "name": "Test server", "member_count": 1},
                   "channel": {"id": "1", "name": "general"}}
        result = engine.run_command(source, options.script.name, options.command, context,
                                    saved.get("store"), saved.get("user_store"))
    except engine.ScriptError as error:
        print(f"{RED}× {error}{RESET}")
        return 1
    for line in result.logs:
        print(f"{DIM}print: {line}{RESET}")
    for reply in result.replies:
        show(reply)
    if options.store:
        options.store.write_text(json.dumps({"store": result.store, "user_store": result.user_store}, indent=2),
                                 encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
