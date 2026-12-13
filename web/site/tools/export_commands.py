"""Export Actualic's public command directory for the website.

Loads the bot's real command registry offline (no Discord connection, no
runtime data) and writes web/site/data/commands.json. The website's command
directory is built from that file, and tests/test_public_site.py fails if the
file no longer matches the bot.

Run from the repository root:

    py -3.14 web/site/tools/export_commands.py
"""

import asyncio
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[3]
OUTPUT = ROOT / "web" / "site" / "data" / "commands.json"

# The cogs bot.setup_hook still adds itself; modules (core/modules.py) aren't listed.
# tests/test_public_site.py checks this list against setup_hook so a new cog cannot
# be left out of the directory.
SETUP_HOOK_COGS = (
    "StaffOperations",
    "StaffCommands",
    "Applications",
    "CommunityCommands",
    "Fortnite",
    "MessageEffects",
    "BadWords",
    "MessageRecovery",
    "ChatBackup",
    "ListeningMilestones",
    "EmojiTools",
    "AutoRole",
    "WebVerification",
    "PermissionDoctor",
    "Privacy",
    "Retention",
    "VoiceRooms",
    "MediaDownloads",
    "ImageSafety",
    "Onboarding",
    "Personas",
    "Inspirations",
    "Crowns",
    "Giveaways",
    "Birthdays",
    "Confessions",
    "Social",
)

PERMISSION_NAMES = {
    "read_messages": "View Channels",
    "manage_guild": "Manage Server",
    "moderate_members": "Timeout Members",
    "view_audit_log": "View Audit Log",
}


def _permission_name(name):
    return PERMISSION_NAMES.get(name) or name.replace("_", " ").title()


def _check_permissions(command):
    """User permissions required by the command's own permission decorators."""
    import inspect

    required = []
    for check in command.checks:
        qualname = getattr(check, "__qualname__", "")
        if not qualname.startswith(("has_permissions.", "has_guild_permissions.")):
            continue
        perms = inspect.getclosurevars(check).nonlocals.get("perms") or {}
        required.extend(name for name, value in perms.items() if value)
    return sorted({_permission_name(name) for name in required})


def _owner_only(command):
    from core.command_input import owner_settings_only

    if owner_settings_only(command):
        return True
    return any(
        getattr(check, "__module__", "") == "community.settings" and getattr(check, "__name__", "") == "owner"
        for check in command.checks
    )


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

    use = type("CommandExample", (), {"command": command, "clean_prefix": "?"})()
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

    use = type("CommandHelp", (), {"clean_prefix": "?"})()
    usage, example = _usage(command)
    entry = {
        "name": command.qualified_name,
        "description": ui.command_description(use, command),
        "usage": usage,
        "example": example,
        "aliases": sorted(
            f"{command.parent.qualified_name} {alias}" if command.parent else alias for alias in command.aliases
        ),
        "permissions": _check_permissions(command),
        "owner_only": _owner_only(command),
        "context": _context(command),
        "slash": command.parent is None and command.name in slash_names,
    }
    children = getattr(command, "commands", None)
    if children:
        entry["subcommands"] = [
            _entry(child, slash_names)
            for child in sorted(children, key=lambda child: child.name)
            if ui.public_command(child)
        ]
    return entry


async def _load(bot, root):
    from community.privacy import Privacy
    from community.retention import Retention
    from community.voice_rooms import VoiceRooms
    from utilities.media_download import MediaDownloads
    from security.image_safety import ImageSafety
    from community.personas import Personas
    from community.inspirations import Inspirations
    from lastfm.crowns import Crowns
    from community.giveaways import Giveaways
    from community.birthdays import Birthdays
    from community.confessions import Confessions
    from community.social import Social
    from community.onboarding import Onboarding
    from security.applications import Applications
    from security.badwords import BadWords
    from security.chat_backup import ChatBackup
    from security.permission_doctor import PermissionDoctor
    from lastfm.milestones import ListeningMilestones
    from utilities.emoji_tools import EmojiTools
    from community.auto_role import AutoRole
    from security.web_verification import WebVerification
    from security.message_recovery import MessageRecovery
    from security.ops_cog import StaffOperations
    from security.staff_commands import StaffCommands
    from utilities.community_commands import CommunityCommands
    from utilities.fortnite import Fortnite
    from utilities.message_effects import MessageEffects, install_effects
    from discord import app_commands

    background = (StaffOperations, MessageEffects, MessageRecovery, ChatBackup, ListeningMilestones, Retention, VoiceRooms, MediaDownloads, ImageSafety)
    with contextlib.ExitStack() as stack:
        # cog_load starts databases and background loops; the directory needs neither.
        for cls in background:
            stack.enter_context(patch.object(cls, "cog_load", AsyncMock()))
        operations = StaffOperations(bot, root)
        effects = MessageEffects(bot)
        recovery = MessageRecovery(bot, root)
        cogs = [
            operations,
            StaffCommands(operations),
            Applications(bot),
            CommunityCommands(bot),
            Fortnite(),
            effects,
            BadWords(bot),
            recovery,
            ChatBackup(bot, root),
            ListeningMilestones(bot, None, root),
            EmojiTools(bot),
            AutoRole(bot),
            WebVerification(bot, root),
            PermissionDoctor(bot),
            Privacy(bot),
            Retention(bot, root),
            VoiceRooms(bot),
            MediaDownloads(bot),
            ImageSafety(bot),
            Onboarding(bot),
            Personas(bot),
            Inspirations(bot),
            Crowns(bot, root),
            Giveaways(bot),
            Birthdays(bot),
            Confessions(bot),
            Social(bot),
        ]
        assert [type(cog).__name__ for cog in cogs] == list(SETUP_HOOK_COGS)
        for cog in cogs:
            if bot.get_cog(cog.qualified_name) is None:
                await bot.add_cog(cog)
        install_effects(effects)
        # Modules load exactly as the bot loads them, so they need no list here.
        await bot.module_registry.setup_all(bot, root, offline=True)
        # Context menus are registered in the patched cog_load hooks.
        for cog in cogs:
            for value in vars(cog).values():
                if isinstance(value, app_commands.ContextMenu) and bot.tree.get_command(
                    value.name, type=value.type
                ) is None:
                    bot.tree.add_command(value)


async def collect():
    """Return the public command directory as plain data."""
    sys.path.insert(0, str(ROOT))
    with contextlib.redirect_stdout(io.StringIO()):
        import bot as botmod
    from core import command_ui as ui
    import discord

    bot = botmod.bot
    with tempfile.TemporaryDirectory() as directory:
        await _load(bot, Path(directory))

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
    slash_names = {item["name"] for item in app_commands if item["type"] == "slash"}

    category_of = {name: category for category, names in ui.CATEGORIES.items() for name in names}
    commands = []
    for command in sorted(bot.commands, key=lambda command: command.name):
        if not ui.public_command(command):
            continue
        entry = _entry(command, slash_names)
        entry["category"] = category_of.get(command.name, "Utilities")
        commands.append(entry)

    def count(entries):
        return sum(1 + count(entry.get("subcommands", ())) for entry in entries)

    return {
        "source": "Generated from the Actualic bot's command registry by web/site/tools/export_commands.py.",
        "prefix": "?",
        "categories": list(ui.CATEGORIES),
        "total": count(commands),
        "commands": commands,
        "app_commands": app_commands,
    }


def render(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def main():
    data = asyncio.run(collect())
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(data), encoding="utf-8", newline="\n")
    print(f"{data['total']} public commands, {len(data['app_commands'])} app commands -> {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
