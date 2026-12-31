from __future__ import annotations

import functools
import importlib
import importlib.util
import logging
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Awaitable, Callable

if TYPE_CHECKING:
    from discord.ext.commands import Bot, Cog

from core.paths import CONFIG, ROOT

LOG = logging.getLogger("actualic.modules")
NAME = re.compile(r"[a-z][a-z0-9-]{1,39}")
LOADED = "loaded"
FAILED = "%s could not load; the bot carries on without it."


@dataclass(frozen=True)
class Module:
    name: str
    title: str
    category: str | None = None
    summary: str = ""
    cogs: tuple[Callable[[ModuleContext], Cog | None], ...] = ()
    install: Callable[[ModuleContext], object] | None = None
    setup: Callable[[ModuleContext], Awaitable] | None = None
    requires: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    optional: bool = False
    background: bool = False
    files: tuple[str, ...] = ()
    forget_member: Callable | None = None
    forget_guild: Callable | None = None
    left_guild: Callable | None = None
    previews: Callable | None = None
    configurable: bool = True

    def __post_init__(self):
        if not NAME.fullmatch(self.name):
            raise ValueError(f"Module name {self.name!r}: use 2-40 lowercase letters, numbers or dashes.")
        for need in self.needs:
            kind, _, value = need.partition(":")
            if kind not in {"env", "import"} or not value:
                raise ValueError(f"Module {self.name}: needs must look like env:NAME or import:package.")

    def missing(self, environ=None):
        environ = os.environ if environ is None else environ
        reasons = []
        for need in self.needs:
            kind, _, value = need.partition(":")
            if kind == "env" and not environ.get(value):
                reasons.append(f"{value} is not set")
            elif kind == "import":
                try:
                    installed = importlib.util.find_spec(value) is not None
                except ModuleNotFoundError:
                    installed = False
                if not installed:
                    reasons.append(f"the {value} package isn't installed")
        return reasons


@dataclass(frozen=True)
class ModuleContext:
    bot: Bot
    runtime: Path
    config: dict
    log: logging.Logger
    offline: bool = False


def read_config(config_dir=CONFIG):
    path = Path(config_dir) / "actualic.toml"
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as stream:
            return tomllib.load(stream)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{path.name} isn't valid TOML: {error}") from None


def builtin_modules():
    from core.builtin_modules import BUILTIN

    return [importlib.import_module(entry).MODULE if isinstance(entry, str) else entry for entry in BUILTIN]


def local_modules(root=ROOT):
    folder = Path(root) / "modules"
    found = []
    if not folder.is_dir():
        return found
    for package in sorted(folder.iterdir()):
        if not (package / "__init__.py").is_file():
            continue
        try:
            module = importlib.import_module(f"modules.{package.name}").MODULE
            if not isinstance(module, Module):
                raise TypeError("MODULE must be an Actualic Module.")
        except Exception:
            LOG.exception("Local module %s could not be imported; skipped.", package.name)
            continue
        found.append(module)
    return found


@functools.cache
def discover(root=ROOT, config_dir=CONFIG):
    config = read_config(config_dir)
    modules = builtin_modules()
    if config.get("modules", {}).get("local", True):
        modules += local_modules(root)
    return tuple(modules), config


def known_modules():
    return discover()[0]


class Registry:
    def __init__(self, modules=(), *, config=None):
        self.modules = tuple(modules)
        self.config = config or {}
        self.disabled = frozenset(self.config.get("modules", {}).get("disabled", ()))
        self.states = {}
        self.installed = set()
        seen = set()
        for module in self.modules:
            if module.name in seen:
                raise ValueError(f"Two modules are called {module.name}.")
            missing = [name for name in module.requires if name not in seen]
            if missing:
                raise ValueError(f"Module {module.name} requires {', '.join(missing)}, which must load before it.")
            seen.add(module.name)
        for module in self.modules:
            if module.name in self.disabled and not module.configurable:
                LOG.warning("%s is built in. Use the server’s feature settings to configure it.", module.title)
        for name in sorted(self.disabled - seen):
            LOG.warning("actualic.toml turns off %s, but there is no module with that name.", name)

    @classmethod
    def discover(cls):
        modules, config = discover()
        return cls(modules, config=config)

    def get(self, name):
        return next((module for module in self.modules if module.name == name), None)

    def context(self, bot, runtime, *, offline=False):
        return ModuleContext(bot, Path(runtime), self.config, LOG, offline)

    def ready(self, module):
        if module.name not in self.states:
            if module.name in self.disabled and module.configurable:
                reason = "off for this instance"
            elif failed := [name for name in module.requires if not self.ready(self.get(name))]:
                reason = f"needs {', '.join(failed)}"
            else:
                reason = "; ".join(module.missing())
            self.states[module.name] = reason or LOADED
            if reason:
                LOG.info("%s: off, %s.", module.title, reason)
        return self.states[module.name] == LOADED

    def failed(self, module, error):
        if not module.optional:
            raise error
        self.states[module.name] = f"failed: {type(error).__name__}"
        LOG.exception(FAILED, module.title)

    def install_all(self, bot, runtime):
        for module in self.modules:
            if module.install is None or module.name in self.installed or not self.ready(module):
                continue
            undo = remember_commands(bot) if module.optional else None
            try:
                module.install(self.context(bot, runtime))
                self.installed.add(module.name)
            except Exception as error:
                if undo:
                    undo()
                self.failed(module, error)

    async def setup_all(self, bot, runtime, *, offline=False):
        from core.help_catalogue import add_to_category

        for module in self.modules:
            if not (module.cogs or module.setup) or not self.ready(module):
                continue
            added = []
            command_names = []
            try:
                if module.setup is not None:
                    await module.setup(self.context(bot, runtime, offline=offline))
                for factory in module.cogs:
                    cog = factory(self.context(bot, runtime, offline=offline))
                    if cog is None or bot.get_cog(cog.qualified_name) is not None:
                        continue
                    await add_feature_cog(bot, cog, offline=offline and module.background)
                    added.append(cog.qualified_name)
                    command_names.extend(command.name for command in cog.get_commands())
                if module.category:
                    add_to_category(module.category, command_names)
            except Exception as error:
                for name in added:
                    await bot.remove_cog(name)
                self.failed(module, error)


def remember_commands(bot):
    commands, slash = set(bot.commands), set(bot.tree.get_commands())
    events = {name: list(listeners) for name, listeners in bot.extra_events.items()}

    def undo():
        for command in set(bot.commands) - commands:
            bot.remove_command(command.name)
        for command in set(bot.tree.get_commands()) - slash:
            bot.tree.remove_command(command.name)
        bot.extra_events.clear()
        bot.extra_events.update(events)

    return undo


async def add_feature_cog(bot, cog, *, offline=False):
    if offline:
        from discord import app_commands

        cog.cog_load = _skip_load
    await bot.add_cog(cog)
    if offline:
        for value in vars(cog).values():
            if isinstance(value, app_commands.ContextMenu) and bot.tree.get_command(
                value.name, type=value.type
            ) is None:
                bot.tree.add_command(value)


async def _skip_load():
    return None
