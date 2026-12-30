import asyncio
import re

from discord.ext import commands
from discord.ext.commands.view import StringView

from core import theme
from core.command_input import owner_settings_only
from core.command_ui import BriefUsageError, UsageError, card, public_command, safe
from core.modules import Module
from core.permissions import has_permission

SECTION = "command_aliases"
LIMIT = 40
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")
SHORTCUTS = {"unjail": "quarantine release"}


def approved(command):
    root = command.root_parent or command
    owners = any(getattr(check, "__qualname__", "").startswith("is_owner.")
                 for part in (command, *command.parents) for check in part.checks)
    return public_command(command) and not owners and root.name not in {"alias", "citrus"}


def server_aliases(bot, guild_id):
    community = getattr(bot, "community", None)
    saved = community.config(guild_id).get(SECTION) if community is not None and guild_id is not None else None
    if not isinstance(saved, dict):
        return {}
    return {name: target for name, target in saved.items() if isinstance(target, str) and NAME.fullmatch(name)}


def automation_has(bot, guild, name):
    ops = getattr(bot, "staff_ops", None) or getattr(bot.get_cog("StaffOperations"), "ops", None)
    if guild is None or ops is None or not ops.enabled(guild, "automation"):
        return False
    rules = ops.config(guild).get("automation", {}).get("rules", ())
    return any(rule.get("trigger") == "command" and rule.get("match") == name for rule in rules)


def exact(bot, words):
    command = bot.get_command(words) if words else None
    return command if command and len(command.qualified_name.split()) == len(words.split()) else None


def find(bot, guild_id, words):
    words = " ".join(words.casefold().split())
    command = bot.get_command(words)
    if command is None and words:
        first, _, rest = words.partition(" ")
        target = SHORTCUTS.get(first) or server_aliases(bot, guild_id).get(first)
        command = bot.get_command(f"{target} {rest}".strip()) if target else None
    return command


def other_names(command):
    parent = f"{command.parent.qualified_name} " if command.parent else ""
    return [parent + alias for alias in command.aliases] + [
        name for name, target in SHORTCUTS.items() if target == command.qualified_name]


def names_here(bot, guild_id, command):
    return sorted(name for name, target in server_aliases(bot, guild_id).items() if exact(bot, target) is command)


def apply(ctx):
    if getattr(ctx, "interaction", None) is not None or not ctx.prefix or not ctx.invoked_with:
        return ctx
    name = ctx.invoked_with.casefold()
    if ctx.command is not None:
        if name != ctx.command.name and automation_has(ctx.bot, ctx.guild, name):
            ctx.command = None
        return ctx
    target = SHORTCUTS.get(name) or server_aliases(ctx.bot, ctx.guild.id if ctx.guild else None).get(name)
    command = exact(ctx.bot, target)
    if command is None or not approved(command) or automation_has(ctx.bot, ctx.guild, name):
        return ctx
    root = target.split()[0]
    ctx.view = StringView(target + ctx.view.buffer[ctx.view.index:])
    ctx.view.index = ctx.view.previous = len(root)
    ctx.command, ctx.invoked_with = ctx.bot.get_command(root), root
    return ctx


def typed(ctx, words):
    return " ".join(words.casefold().split()).removeprefix((ctx.clean_prefix or "").casefold()).removeprefix("?").strip()


class Aliases(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    def show(self, ctx, name):
        return f"`{ctx.clean_prefix}{name}`"

    def target(self, ctx, words):
        words = typed(ctx, words)
        first, _, rest = words.partition(" ")
        through = SHORTCUTS.get(first) or server_aliases(self.bot, ctx.guild.id).get(first)
        if through and self.bot.get_command(first) is None:
            words = f"{through} {rest}".strip()
        command = exact(self.bot, words)
        if command is None:
            started = self.bot.get_command(first)
            if started is not None and rest:
                raise UsageError(f"An alias stands for a command's name only, so leave out anything after it. "
                                 f"{self.show(ctx, words[:80])} isn't a command on its own.")
            raise UsageError(f"There's no command called {self.show(ctx, safe(words, 60))}. Find one with {self.show(ctx, 'help')}.")
        if not approved(command):
            raise UsageError(f"{self.show(ctx, command.qualified_name)} can't have an alias.")
        return command

    def check_name(self, ctx, name, command):
        goal = self.show(ctx, command.qualified_name)
        taken = self.bot.get_command(name) or (self.bot.get_command(SHORTCUTS[name]) if name in SHORTCUTS else None)
        if taken is command:
            raise BriefUsageError(f"{self.show(ctx, name)} already runs {goal}, so there's nothing to add.")
        if taken is not None:
            raise UsageError(f"{self.show(ctx, name)} is already Actualic's name for {self.show(ctx, taken.qualified_name)}. Pick another.")
        if automation_has(self.bot, ctx.guild, name):
            raise UsageError(f"This server already has its own automation command called {self.show(ctx, name)}. Pick another name.")

    @commands.group(name="alias", aliases=["aliases"], invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def alias(self, ctx):
        """See this server's own names for commands."""
        await self.listing(ctx)

    @alias.command(name="list")
    @commands.guild_only()
    async def list_aliases(self, ctx):
        """See this server's own names for commands."""
        await self.listing(ctx)

    async def listing(self, ctx):
        saved = server_aliases(self.bot, ctx.guild.id)
        lines = []
        for name, target in sorted(saved.items()):
            command = exact(self.bot, target)
            line = f"{self.show(ctx, name)} → {self.show(ctx, command.qualified_name if command else target)}"
            now = self.bot.get_command(name)
            if command is None:
                line += " · that command has gone"
            elif now is not None or name in SHORTCUTS:
                line += " · now one of Actualic's own names"
            lines.append(line)
        embed = card("🏷️ Command aliases", "\n".join(lines) or "This server hasn't added any yet.", colour=theme.INFORMATION)
        if has_permission(ctx.author, "administrator"):
            embed.set_footer(text=f"{ctx.clean_prefix}alias add gone disconnect" if not lines else
                             f"{len(lines)} of {LIMIT} · {ctx.clean_prefix}alias remove <name>")
        await ctx.send(embed=embed)

    @alias.command(name="add")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def add(self, ctx, name: str, *, command: str):
        """Give a command another name in this server."""
        name = typed(ctx, name)
        if not NAME.fullmatch(name):
            raise UsageError("Use up to 24 letters, numbers, - or _ for the new name, with no spaces.")
        found = self.target(ctx, command)
        self.check_name(ctx, name, found)

        def save(current):
            current = current or {}
            entries = current.setdefault(SECTION, {})
            if name in entries:
                old = self.bot.get_command(entries[name])
                if old is found:
                    raise BriefUsageError(f"{self.show(ctx, name)} already runs {self.show(ctx, found.qualified_name)}, "
                                          "so there's nothing to add.")
                raise UsageError(f"{self.show(ctx, name)} already runs {self.show(ctx, old.qualified_name if old else entries[name])} "
                                 f"here. Remove it first with {self.show(ctx, 'alias remove ' + name)}.")
            if len(entries) >= LIMIT:
                raise UsageError(f"This server already has {LIMIT} aliases. Remove one first.")
            entries[name] = found.qualified_name
            return current

        await asyncio.to_thread(self.bot.community.state.mutate, ctx.guild.id, save)
        note = "" if not owner_settings_only(found) else "\n-# Only the server owner can use it, as before."
        await ctx.send(embed=card(None, f"✅ {self.show(ctx, name)} now runs {self.show(ctx, found.qualified_name)}.{note}",
                                  colour=theme.SUCCESS))

    @alias.command(name="remove", aliases=["delete"])
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def remove(self, ctx, name: str):
        """Take away one of this server's own names for a command."""
        name = typed(ctx, name)
        if name not in server_aliases(self.bot, ctx.guild.id):
            if self.bot.get_command(name) or name in SHORTCUTS:
                raise UsageError(f"{self.show(ctx, name)} is one of Actualic's own names, so it can't be removed.")
            raise UsageError(f"There's no alias called {self.show(ctx, safe(name, 24))} here. See them with {self.show(ctx, 'alias list')}.")
        await self.bot.community.change_entries(ctx.guild.id, SECTION, remove=(name,))
        await ctx.send(embed=card(None, f"✅ {self.show(ctx, name)} is gone. The command itself still works.", colour=theme.SUCCESS))


def previews():
    return [("An alias added", card(None, "✅ `.gone` now runs `.disconnect`.", colour=theme.SUCCESS))]


MODULE = Module(
    name="command-aliases",
    title="Command aliases",
    summary="Administrators give commands other names in their own server.",
    category="Server tools",
    cogs=(lambda ctx: Aliases(ctx.bot),),
    files=("core/aliases.py", "tests/alias_checks.py", "tests/test_aliases.py"),
    previews=previews,
)
