"""Index source relationships without importing the bot or reading its runtime."""

import ast
from importlib.util import resolve_name
import json
import re
import subprocess

AREAS = (
    "community", "core", "dashboard", "database", "ecosystem", "lastfm",
    "management", "moderation", "security", "tests", "utilities",
)
TABLE = re.compile(r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)", re.I)
REFERENCE = re.compile(r"\bREFERENCES\s+(\w+)", re.I)
OPERATES = re.compile(r"\b(?:FROM|JOIN|UPDATE|INTO)\s+(\w+)", re.I)


def module_name(path):
    name = ".".join(path.with_suffix("").parts)
    return name.removesuffix(".__init__")


def imports(nodes, path):
    package = ".".join(path.parent.parts)
    for node in nodes:
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            yield base
            yield from (f"{base}.{alias.name}" for alias in node.names)


def command_entries(entries):
    for entry in entries:
        yield entry
        yield from command_entries(entry.get("subcommands", ()))


def inspect_commands(node):
    for decorator in node.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        target = call.func if call else decorator
        attr = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
        if attr not in {"command", "group", "hybrid_command", "hybrid_group"}:
            continue
        explicit = next((kw.value.value for kw in (call.keywords if call else ())
                         if kw.arg == "name" and isinstance(kw.value, ast.Constant)), None)
        parent = target.value.id if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) else None
        yield (node.name, explicit or node.name, parent, node.lineno)


def changes(root, ref):
    def git(*args):
        child = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=10)
        if child.returncode:
            raise ValueError("Blueprint could not compare that Git revision.")
        return child.stdout.decode("utf-8", "replace").strip()

    try:
        commit = git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        return [row for row in git("diff", "--name-status", "--no-renames", commit, "--",
                                    "bot.py", *AREAS).splitlines() if row]
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("Git is unavailable for Blueprint's change view.") from None


def blueprint(root, compare=None):
    if not (root / "bot.py").is_file():
        raise ValueError("Blueprint reads a bot's source, and there isn't one here. Open Studio with your Actualic folder.")
    paths = [root / "bot.py", *(path for area in AREAS for path in (root / area).rglob("*.py"))]
    files = {module_name(path.relative_to(root)): path.relative_to(root) for path in sorted(paths)
             if "__pycache__" not in path.parts and path.is_file() and path.resolve() == path}
    directory = json.loads((root / "web/site/data/commands.json").read_text(encoding="utf-8"))
    public = {item["name"]: item for item in command_entries(directory["commands"])}
    index = {}
    for name, path in files.items():
        tree = ast.parse((root / path).read_bytes(), filename=str(path))
        nodes = list(ast.walk(tree))
        functions = [node for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        sql = [item.value for item in nodes if isinstance(item, ast.Constant) and isinstance(item.value, str)]
        declarations = [entry for node in functions for entry in inspect_commands(node)]
        names = {fn: registered for fn, registered, _, _ in declarations}
        command_locations = {}
        for _, command, parent, line in declarations:
            qualified = f"{names[parent]} {command}" if parent in names else command
            if qualified in public:
                command_locations[qualified] = line
        index[name] = {
            "path": path.as_posix(),
            "imports": sorted({dep for dep in imports(nodes, path) if dep != name and dep in files}),
            "commands": command_locations,
            "tables": sorted({table for text in sql for table in TABLE.findall(text)}),
            "references": sorted({table for text in sql for table in REFERENCE.findall(text)}),
            "mentions": sorted({table for text in sql for table in OPERATES.findall(text)}),
        }
    tables = {table for item in index.values() for table in item["tables"]}
    for name, item in index.items():
        item["tablesUsed"] = sorted(tables.intersection(item.pop("mentions")) - set(item["tables"]))
        item["usedBy"] = [other for other, candidate in index.items()
                          if name in candidate["imports"] and not other.startswith("tests.")]
        item["tests"] = [other for other, candidate in index.items()
                         if other.startswith("tests.") and
                         (name in candidate["imports"] or other.split(".")[-1] == f"test_{path_stem(name)}")]
    return {"modules": index, "changes": changes(root, compare) if compare else []}


def path_stem(module):
    return module.rsplit(".", 1)[-1]
