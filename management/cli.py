"""Actualic's command line: py -3.14 -m management.cli <command>. The control centre's shell grows from this.

  module list               every module, and whether it would load on this machine
  module check [name ...]   check modules load offline and are listed in the release manifest
  module new <name>         start a module from a template (--into community for a built-in one)
  module preview <name>     draw a module's sample embeds and check them against Discord's limits
  maintenance on|off|status pause commands while the code is being changed (--on beta|production)
  doctor                    check this machine's setup, with how to fix each problem
  setup                     create a private configuration for a new self-hosted bot
  diff <version>            commits and shipped files changed since a live version (--folder to check an upload)
  release record <version>  after a production release: merge it into main, tag it (--folder, --push, --yes)
  shell [--vps|--demo]    the control centre's shell, line by line (-c "status; logs 20" to script it)
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import subprocess
import sys

from core.paths import CONFIG, ROOT

MANIFEST = "management/source-manifest.txt"
FOLDERS = ("community", "moderation", "security", "utilities", "lastfm")


def registry():
    from dotenv import load_dotenv

    from core.modules import Registry

    # Needs such as env:LASTFM_API_KEY are judged against this machine's settings; values are never shown.
    load_dotenv(CONFIG / ".env")
    return Registry.discover()


def table(rows):
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows)


def module_list(args, out):
    reg = registry()
    if not reg.modules:
        print("No modules yet.", file=out)
        return 0
    rows = [("NAME", "CATEGORY", "HERE", "DATA HOOKS", "TITLE")]
    for module in reg.modules:
        loads = reg.ready(module)
        hooks = "/".join(kind for kind, hook in (("member", module.forget_member), ("server", module.forget_guild)) if hook)
        rows.append((module.name, module.category or "-", "loads" if loads else f"off: {reg.states[module.name]}",
                     hooks or "-", module.title))
    print(table(rows), file=out)
    return 0


async def load_offline(modules):
    """Add each module's cogs to a bot that never connects, as the website exporter does."""
    import discord
    from discord.ext import commands

    from core.modules import Registry

    found = {}
    for module in modules:
        bot = commands.Bot(command_prefix="?", intents=discord.Intents.none(), help_command=None)
        try:
            # needs are skipped here: check that the code loads, not that this machine is configured.
            await Registry([module]).setup_all(bot, ROOT / "runtime", offline=True)
            found[module.name] = sorted(command.qualified_name for command in bot.walk_commands())
        except Exception as error:
            found[module.name] = error
        finally:
            await bot.close()
    return found


def module_check(args, out):
    from core.help_catalogue import CATEGORIES

    reg = registry()
    chosen = [module for module in reg.modules if not args.names or module.name in args.names]
    unknown = sorted(set(args.names) - {module.name for module in reg.modules})
    if unknown:
        print(f"No module called {', '.join(unknown)}. Run: module list", file=out)
        return 2
    manifest = set((ROOT / MANIFEST).read_text(encoding="utf-8-sig").splitlines())
    logging.disable(logging.WARNING)
    try:
        loaded = asyncio.run(load_offline([module.__class__(**{**module.__dict__, "needs": ()}) for module in chosen]))
    finally:
        logging.disable(logging.NOTSET)
    failures = 0
    for module in chosen:
        problems = []
        if module.category and module.category not in CATEGORIES:
            problems.append(f"help category {module.category!r} doesn't exist")
        if not module.files:
            problems.append("lists no files")
        local = bool(module.files) and module.files[0].startswith("modules/")  # never released
        for name in module.files:
            if not (ROOT / name).is_file():
                problems.append(f"{name} is missing")
            elif name not in manifest and not local:
                problems.append(f"{name} isn't in {MANIFEST}, so releases would leave it out")
        result = loaded[module.name]
        if isinstance(result, Exception):
            problems.append(f"doesn't load: {type(result).__name__}: {result}")
        elif module.configurable and module.cogs and not result:
            problems.append("its cogs add no commands")
        problems += preview_problems(module)
        if problems:
            failures += 1
            print(f"✗ {module.name}", file=out)
            for problem in problems:
                print(f"    {problem}", file=out)
        else:
            commands = ", ".join(result) if result else "no commands"
            print(f"✓ {module.name}  ({len(result)}: {commands})", file=out)
    print(f"{len(chosen) - failures} of {len(chosen)} modules passed.", file=out)
    return 1 if failures else 0


def build_previews(module):
    """The module's sample embeds, or an exception describing why they couldn't be built."""
    if module.previews is None:
        return []
    try:
        return list(module.previews())
    except Exception as error:
        return error


def preview_problems(module):
    from management.embed_preview import problems

    built = build_previews(module)
    if isinstance(built, Exception):
        return [f"previews fail: {type(built).__name__}: {built}"]
    return [f"preview {label!r}: {issue}" for label, embed in built for issue in problems(embed)]


def module_preview(args, out):
    from management.embed_preview import problems, render, summary

    reg = registry()
    module = next((m for m in reg.modules if m.name == args.name), None)
    if module is None:
        print(f"No module called {args.name}. Run: module list", file=out)
        return 2
    built = build_previews(module)
    if isinstance(built, Exception):
        print(f"{module.name}'s previews fail: {type(built).__name__}: {built}", file=out)
        return 1
    if not built:
        print(f"{module.name} has no previews yet. Add previews=... to its Module.", file=out)
        return 0
    colour = not args.plain and getattr(out, "isatty", lambda: False)()
    for label, embed in built:
        print(f"\n{label}", file=out)
        print("\n".join(render(embed, width=args.width, colour=colour)), file=out)
        print(f"  {summary(embed)}", file=out)
    return 1 if any(problems(embed) for _, embed in built) else 0


NAME = re.compile(r"[a-z][a-z0-9-]{1,39}")

TEMPLATE = '''"""{title}: {summary}"""

import asyncio

from discord.ext import commands

from core import theme
from core.application_emojis import prefix
from core.command_ui import card, field
from core.modules import Module
{storage_import}

{storage}def {function}_card(ctx=None):
    embed = card(prefix("reply_success", "{title}"), "Replace this with what the command does.",
                 ctx=ctx, colour=theme.{colour})
    field(embed, "Next step", "Edit {path} and run: py -3.14 -m management.cli module check {name}")
    return embed


def previews():
    """Sample embeds for: py -3.14 -m management.cli module preview {name}"""
    return [("What ?{command} shows", {function}_card())]


class {cog}(commands.Cog):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root

    @commands.hybrid_command(name="{command}", description="{summary}")
    @commands.guild_only()
    async def {function}(self, ctx):
        await ctx.send(embed={function}_card(ctx))


MODULE = Module(
    name="{name}",
    title="{title}",
    summary="{summary}",
    category="{category}",
    cogs=(lambda ctx: {cog}(ctx.bot, ctx.runtime),),
    files=({files}),
    forget_member=forget_member,
    forget_guild=forget_guild,
    previews=previews,
)
'''

STORAGE = '''def forget_member(db, member):
    """Profile deletion. Runs inside its transaction: remove everything stored about this member."""


def forget_guild(root, guild):
    """Actualic left a server: remove everything stored for it."""


'''

TEST = '''import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from {import_path} import MODULE, {cog}


class {cog}Tests(unittest.IsolatedAsyncioTestCase):
    async def test_command_answers_with_a_card(self):
        cog = {cog}(NS(), ".")
        ctx = NS(guild=NS(id=1), send=AsyncMock(), author=NS(id=2))
        await {cog}.{function}.callback(cog, ctx)
        self.assertIn("{title}", ctx.send.await_args.kwargs["embed"].title)

    def test_module_describes_itself(self):
        self.assertEqual(MODULE.name, "{name}")

    def test_previews_fit_discord(self):
        from management.embed_preview import problems

        for label, embed in MODULE.previews():
            self.assertEqual(problems(embed), [], label)


if __name__ == "__main__":
    unittest.main()
'''

COLOURS = {"Music": "MUSIC", "Community": "COMMUNITY", "Moderation": "WARNING", "Staff & safety": "SECURITY"}


def module_new(args, out):
    from core.help_catalogue import CATEGORIES

    name = args.name
    if not NAME.fullmatch(name):
        print("Use 2-40 lowercase letters, numbers or dashes, starting with a letter.", file=out)
        return 2
    if args.category not in CATEGORIES:
        print(f"Choose a help category: {', '.join(CATEGORIES)}.", file=out)
        return 2
    if any(module.name == name for module in registry().modules):
        print(f"There's already a module called {name}.", file=out)
        return 2
    snake = name.replace("-", "_")
    title = args.title or name.replace("-", " ").capitalize()
    summary = (args.summary or f"{title} for this server.").replace('"', "'")
    cog = "".join(part.capitalize() for part in name.split("-"))
    if args.into:
        path = f"{args.into}/{snake}.py"
        test = f"tests/test_{snake}.py"
        import_path = f"{args.into}.{snake}"
    else:
        path = f"modules/{snake}/__init__.py"
        test = f"tests/test_module_{snake}.py"
        import_path = f"modules.{snake}"
    for target in (path, test):
        if (ROOT / target).exists():
            print(f"{target} already exists; nothing was written.", file=out)
            return 2
    values = dict(name=name, title=title.replace('"', "'"), summary=summary, category=args.category, cog=cog,
                  command=snake.replace("_", ""), function=snake, path=path, import_path=import_path,
                  colour=COLOURS.get(args.category, "PRIMARY"), files=f'"{path}", "{test}"',
                  storage=STORAGE, storage_import="")
    written = [(path, TEMPLATE.format(**values)), (test, TEST.format(**values))]
    for target, text in written:
        (ROOT / target).parent.mkdir(parents=True, exist_ok=True)
        (ROOT / target).write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {path} and {test}.", file=out)
    if args.into:
        builtin = ROOT / "core/builtin_modules.py"
        builtin.write_text(builtin.read_text(encoding="utf-8").replace("\n)\n", f'\n    "{import_path}",\n)\n', 1),
                           encoding="utf-8", newline="")
        manifest = ROOT / MANIFEST
        text = manifest.read_text(encoding="utf-8-sig")
        manifest.write_text(text.rstrip("\r\n") + f"\n{path}\n{test}\n", encoding="utf-8", newline="")
        print(f"Added it to core/builtin_modules.py and {MANIFEST}.", file=out)
    else:
        if not (ROOT / "modules/__init__.py").exists():
            (ROOT / "modules/__init__.py").write_text("", encoding="utf-8")
        print("It's a local module: it loads on this machine and isn't part of Actualic's releases.", file=out)
    print(f"Next: py -3.14 -m management.cli module check {name}", file=out)
    return 0


def vps_maintenance(instance, mode):
    """Ask the VPS helper. Status reads the normal status reply; on and off need the helper's maintenance action."""
    import json

    from management.control_centre.live import MAINTENANCE_UNSUPPORTED, REMOTE, load_vps_console, quiet_ssh
    from management.maintenance import describe

    vps = load_vps_console()
    target = REMOTE[instance]
    if mode == "status":
        reply = quiet_ssh(f"sudo -n {vps.COMMAND} development status", timeout=20)
        bot = json.loads(reply.stdout.decode("utf-8", errors="replace"))["bots"][target]
        if not bot.get("discord"):
            return f"{instance} isn't connected to Discord right now."
        on = bot.get("maintenance") is True
        return describe((on, bot.get("maintenance_reason") if on else None))
    action = "on work" if mode == "on" else "off"
    result = quiet_ssh(f"sudo -n {vps.COMMAND} {target} maintenance {action}", timeout=45, check=False)
    if result.returncode:
        return MAINTENANCE_UNSUPPORTED
    rows = [row for row in result.stdout.decode("utf-8", errors="replace").splitlines() if row.strip()]
    return rows[-1] if rows else f"Maintenance {mode} requested."


def maintenance(args, out):
    from core.paths import RUNTIME
    from management import maintenance as switch

    if args.on == "production" and args.mode != "status" and not args.yes:
        out.write("Production maintenance pauses commands in every server. Add --yes to go ahead.\n")
        return 1
    if args.on != "local":
        out.write(vps_maintenance(args.on, args.mode) + "\n")
        return 0
    if args.mode == "status":
        out.write(switch.describe(switch.heartbeat_state(RUNTIME)) + "\n")
        return 0
    on = args.mode == "on"
    switch.write_request(RUNTIME, on, "work" if on else "manual")
    out.write(switch.describe(switch.wait_for(RUNTIME, on, timeout=args.wait)) + "\n")
    return 0


def doctor(args, out):
    from management.doctor import FAIL, report, run_checks

    findings = run_checks()
    out.write("\n".join(report(findings)) + "\n")
    return 1 if any(item.level == FAIL for item in findings) else 0


def setup(args, out):
    from management.setup import configure

    return configure(CONFIG, out)


def diff(args, out):
    try:
        from management.release_diff import build, describe
    except ImportError:  # releases leave out developer tools
        out.write("Release diffs need a git checkout of Actualic.\n")
        return 1
    out.write("\n".join(describe(build(args.version, folder=args.folder), limit=40)) + "\n")
    return 0


def release_record(args, out):
    try:
        from management import release_record as record
    except ImportError:
        out.write("Recording a release needs a git checkout of Actualic.\n")
        return 1
    try:
        result, root = record.plan(args.version, commit=args.commit, remote=args.remote)
        if result.problem:
            out.write(result.problem + "\n")
            return 1
        out.write(f"Production {result.version} is commit {result.commit[:7]}.\n")
        added, replaced = record.fill_folder(root, result.commit, args.folder, "", dry=True) if args.folder else ([], [])
        if args.folder and not (added or replaced):
            result.done.append(f"{args.folder} already matches this release.")
        for line in result.done:
            out.write(f"  ✓ {line}\n")
        steps = result.steps + ([f"Bring {args.folder} up to this release (backing up what it replaces)."]
                                if added or replaced else [])
        steps += ["Push main and the tag."] if args.push and result.steps else []
        for line in steps:
            out.write(f"  • {line}\n")
        if not steps:
            out.write("Nothing to do.\n")
            return 0
        if not args.yes:
            if added or replaced:
                out.write(f"    {len(added)} files to add, {len(replaced)} to replace"
                          + (": " + ", ".join(replaced[:8]) + (" ..." if len(replaced) > 8 else "") if replaced else "")
                          + "\n")
            out.write("Dry run: add --yes to do this.\n")
            return 0
        if result.steps:
            head = record.merge_and_tag(result, root, remote=args.remote, push=args.push)
            out.write(f"main is now {head[:7]}, tagged {result.tag}" + (" and pushed.\n" if args.push else ".\n"))
        if added or replaced:
            backups = args.backups or str(root / "runtime" / "release-backups")
            written, replaced, backup = record.fill_folder(root, result.commit, args.folder, backups)
            out.write(f"Wrote {written} files to {args.folder}" + (f"; the {replaced} replaced are in {backup}.\n"
                                                                   if backup else ".\n"))
        return 0
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        out.write(f"{error}\n")
        return 1


def shell(args, out):
    try:
        from management.control_centre.__main__ import main as centre
    except ImportError:
        out.write("The shell is part of the control centre, which releases leave out. Use a checkout of Actualic.\n")
        return 1

    centre(["--shell", *(["--vps"] if args.vps else ["--demo"] if args.demo else []),
            *(["-c", args.command] if args.command else [])])
    return 0


def local_service(args, out):
    from management import operations

    try:
        if args.command == "status":
            for label, value in operations.stats().items():
                out.write(f"{label} · {value}\n")
        else:
            operation = operations.start if args.command == "start" else operations.stop
            out.write(operation() + "\n")
    except (OSError, RuntimeError) as error:
        out.write(f"Could not {args.command} the local bot ({type(error).__name__}). Run `actualic doctor` for setup checks.\n")
        return 1
    return 0


def parser():
    root = argparse.ArgumentParser(prog="actualic", description="Actualic's command line.")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="check this machine's setup, with fixes").set_defaults(run=doctor)
    commands.add_parser("setup", help="configure a new self-hosted bot").set_defaults(run=setup)
    for action in ("start", "stop", "status"):
        commands.add_parser(action, help=f"{action.capitalize()} the local bot").set_defaults(run=local_service)
    changes = commands.add_parser("diff", help="what a release would change since a live version")
    changes.add_argument("version", help="the live version, e.g. 2026.12.12.8")
    changes.add_argument("--folder", help="also compare this upload folder with the commits")
    changes.set_defaults(run=diff)
    release = commands.add_parser("release", help="production release records").add_subparsers(dest="action", required=True)
    recorded = release.add_parser("record", help="merge a live release into main, tag it and fill an upload folder")
    recorded.add_argument("version", help="the production version now live, e.g. 2026.12.12.8")
    recorded.add_argument("--commit", help="the commit it was built from (found from the release notes if left out)")
    recorded.add_argument("--folder", help="also bring this upload folder, e.g. the Dropbox copy, up to the release")
    recorded.add_argument("--backups", help="where replaced files are zipped (default: runtime/release-backups)")
    recorded.add_argument("--remote", default="origin")
    recorded.add_argument("--push", action="store_true", help="push main and the tag")
    recorded.add_argument("--yes", action="store_true", help="do it; without this it's a dry run")
    recorded.set_defaults(run=release_record)
    terminal = commands.add_parser("shell", help="the control centre's shell, line by line")
    where = terminal.add_mutually_exclusive_group()
    where.add_argument("--vps", action="store_true", help="the VPS bots")
    where.add_argument("--demo", action="store_true", help="simulated bots")
    terminal.add_argument("-c", "--command", help="run these commands (separated by ;) and leave")
    terminal.set_defaults(run=shell)
    pause = commands.add_parser("maintenance", help="pause commands while the code is being changed")
    pause.add_argument("mode", choices=("on", "off", "status"))
    pause.add_argument("--on", choices=("local", "beta", "production"), default="local",
                       help="which bot (default: the one on this PC)")
    pause.add_argument("--yes", action="store_true", help="needed to change production")
    pause.add_argument("--wait", type=float, default=8.0, help=argparse.SUPPRESS)
    pause.set_defaults(run=maintenance)
    module = commands.add_parser("module", help="list, check and create modules").add_subparsers(dest="action", required=True)
    module.add_parser("list", help="every module, and whether it would load here").set_defaults(run=module_list)
    check = module.add_parser("check", help="check modules load and ship")
    check.add_argument("names", nargs="*", metavar="name")
    check.set_defaults(run=module_check)
    new = module.add_parser("new", help="start a module from a template")
    new.add_argument("name")
    new.add_argument("--category", default="Utilities")
    new.add_argument("--title")
    new.add_argument("--summary")
    new.add_argument("--into", choices=FOLDERS, help="make it a built-in module in this folder")
    new.set_defaults(run=module_new)
    preview = module.add_parser("preview", help="draw a module's sample embeds in the terminal")
    preview.add_argument("name")
    preview.add_argument("--width", type=int, default=72)
    preview.add_argument("--plain", action="store_true", help="no colour")
    preview.set_defaults(run=module_preview)
    return root


def main(argv=None, out=None):
    out = out or sys.stdout
    args = parser().parse_args(argv)
    return args.run(args, out)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
