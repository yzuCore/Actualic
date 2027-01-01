import asyncio
import contextlib
import io
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUTPUT = ROOT / "web" / "site" / "data" / "commands.json"
READABLE = ROOT / "COMMANDS.md"

PERMISSION_NAMES = {
    "read_messages": "View Channels",
    "manage_guild": "Manage Server",
    "moderate_members": "Timeout Members",
    "view_audit_log": "View Audit Log",
}


def _permission_name(name):
    return PERMISSION_NAMES.get(name) or name.replace("_", " ").title()


def _check_permissions(command):
    import inspect

    required = []
    for check in command.checks:
        qualname = getattr(check, "__qualname__", "")
        if qualname.startswith("staff_permissions."):
            required.extend(check.perms)
            continue
        if not qualname.startswith(("has_permissions.", "has_guild_permissions.")):
            continue
        perms = inspect.getclosurevars(check).nonlocals.get("perms") or {}
        required.extend(name for name, value in perms.items() if value)
    return sorted({_permission_name(name) for name in required})


def _context(command):
    names = {getattr(check, "__qualname__", "").split(".")[0] for check in command.checks}
    if "dm_only" in names:
        return "dm"
    if "guild_only" in names or command.root_parent is not None and "guild_only" in {
        getattr(check, "__qualname__", "").split(".")[0] for check in command.root_parent.checks
    }:
        return "server"
    return "any"


def _usage(command):
    from core import command_ui as ui

    use = type("CommandExample", (), {"command": command, "clean_prefix": "."})()
    text = ui.command_usage(use)
    usage = example = None
    for line in text.splitlines():
        if line.startswith("Usage: `") and line.endswith("`"):
            usage = line[len("Usage: `") : -1]
        elif line.startswith("Example: `") and line.endswith("`"):
            example = line[len("Example: `") : -1]
    return usage, example


def _entry(command, slash_names):
    from core import command_ui as ui
    from core.aliases import other_names
    from core.command_input import owner_only

    use = type("CommandHelp", (), {"clean_prefix": "."})()
    usage, example = _usage(command)
    entry = {
        "name": command.qualified_name,
        "description": ui.command_description(use, command),
        "usage": usage,
        "example": example,
        "aliases": sorted(other_names(command)),
        "permissions": _check_permissions(command),
        "owner_only": owner_only(command),
        "context": _context(command),
        "slash": slash_names.get(command.qualified_name, ""),
    }
    children = getattr(command, "commands", None)
    if children:
        entry["subcommands"] = [
            _entry(child, slash_names)
            for child in sorted(children, key=lambda child: child.name)
            if ui.public_command(child)
        ]
    return entry


async def collect():
    sys.path.insert(0, str(ROOT))
    with contextlib.redirect_stdout(io.StringIO()):
        import bot as botmod
    from core import command_ui as ui
    from core.help_catalogue import CATEGORIES
    import discord

    bot = botmod.bot
    with tempfile.TemporaryDirectory() as directory:
        await bot.setup_features(Path(directory), offline=True)

    app_commands = []
    for command in bot.tree.get_commands():
        kind = getattr(command, "type", discord.AppCommandType.chat_input)
        app_commands.append(
            {
                "name": command.name,
                "type": {
                    discord.AppCommandType.chat_input: "slash",
                    discord.AppCommandType.message: "message",
                    discord.AppCommandType.user: "user",
                }[kind],
                "description": getattr(command, "description", "") or "",
            }
        )
    app_commands.sort(key=lambda item: (item["type"], item["name"].casefold()))
    from core.slash_commands import PATHS

    slash_names = {name: f"/{path}" for name, path in PATHS.items()}

    category_of = {name: category for category, names in CATEGORIES.items() for name in names}
    commands = []
    for command in sorted(bot.commands, key=lambda command: command.name):
        if not ui.public_command(command):
            continue
        entry = _entry(command, slash_names)
        entry["category"] = category_of[command.name]
        commands.append(entry)

    def count(entries):
        return sum(1 + count(entry.get("subcommands", ())) for entry in entries)

    return {
        "source": "Generated from the Actualic bot's command registry by web/site/tools/export_commands.py.",
        "prefix": ".",
        "categories": list(CATEGORIES),
        "total": count(commands),
        "commands": commands,
        "app_commands": app_commands,
    }


def render(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _cell(text):
    return " ".join((text or "").split()).replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def _code(text):
    return "`" + text.replace("|", "\\|") + "`" if text else ""


def _rows(entry):
    who = "Server owner" if entry["owner_only"] else ", ".join(entry["permissions"])
    others = ", ".join(_code(f".{name}") for name in entry["aliases"])
    yield (f"| {_code(entry['usage'] or '.' + entry['name'])} | {_cell(entry['description'])}"
           f"{'<br>Also ' + others if others else ''} | {_cell(who)} |")
    for child in entry.get("subcommands", ()):
        yield from _rows(child)


def markdown(data):
    groups = {name: [entry for entry in data["commands"] if entry["category"] == name] for name in data["categories"]}
    groups = {name: entries for name, entries in groups.items() if entries}
    lines = [
        "# Every command", "",
        f"All {data['total']} commands and subcommands. The prefix is `.` until a server changes it, and most also work with `/`.", "",
        "`<this>` is needed and `[this]` is optional. The last column is the Discord permission you need. Blank means anyone can use it, "
        "unless a server has limited it with `.access`.", "",
        "You can also search them [on the website](https://actualic.net/commands), or read the [command guide](COMMAND_GUIDE.md) "
        "for how things work together.", "",
    ]
    for name in groups:
        lines.append(f"- [{name}](#{re.sub(r'[^a-z0-9 -]', '', name.casefold()).replace(' ', '-')})")
    lines.append("- [Right-click menus](#right-click-menus)")
    for name, entries in groups.items():
        lines += ["", f"## {name}", "", "| Command | What it does | Needs |", "| --- | --- | --- |"]
        for entry in entries:
            lines += _rows(entry)
    lines += ["", "## Right-click menus", "", "Right-click a message or a member, then choose **Apps**.", "",
              "| Name | On a |", "| --- | --- |"]
    lines += [f"| {_cell(item['name'])} | {'Member' if item['type'] == 'user' else 'Message'} |"
              for item in data["app_commands"] if item["type"] != "slash"]
    lines += ["", "<sub>Made from the bot itself by `web/site/tools/export_commands.py`. Don't edit it by hand.</sub>"]
    return "\n".join(lines) + "\n"


def main():
    data = asyncio.run(collect())
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(data), encoding="utf-8", newline="\n")
    READABLE.write_text(markdown(data), encoding="utf-8", newline="\n")
    print(f"{data['total']} public commands, {len(data['app_commands'])} app commands -> {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
