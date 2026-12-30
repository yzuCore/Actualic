from __future__ import annotations

import ast
import ipaddress
import re
from dataclasses import dataclass

MOST_FILES, MOST_LINES = 10, 200
PLACES = {
    "security/": "protects servers",
    "moderation/": "decides who gets punished",
    "database/": "looks after stored data",
    "dashboard/": "decides who can change a server's settings",
    "management/": "runs releases",
    "audio/": "runs the music server",
    "citrus/": "talks to another program",
    "scripts/": "starts and stops the bot",
    "config/": "is setup, not wording",
    "tests/": "is a test, and changing one can hide a mistake",
    "bot.py": "starts the bot",
    "core/permissions.py": "decides who can use commands",
    "core/at_rest.py": "encrypts stored data",
    "core/paths.py": "decides where data is kept",
    "core/supervisor.py": "keeps the bot running",
    "core/modules.py": "loads every feature",
    "community/privacy.py": "exports and deletes people's data",
    "community/retention.py": "deletes old data",
    "community/slurs.py": "blocks slurs",
    "LICENSE.md": "is the licence",
}
CODE = (
    (r"@(?:commands|app_commands)\.(?:check|has_|bot_has|is_|guild_only|cooldown|max_concurrency|default_perm)",
     "changes who can use a command or how often"),
    (r"permission|is_owner|owner_id|administrator|manage_|has_role|top_role", "changes a permission check"),
    (r"allowed_mentions|AllowedMentions|@everyone|@here", "could change who gets pinged"),
    (r"\b(?:eval|exec|compile|__import__|globals|setattr)\s*\(|\bsubprocess\b|os\.(?:system|popen|remove|unlink|rmdir)|"
     r"shutil\.rmtree|\.unlink\(|pickle|marshal|importlib", "runs programs or deletes files"),
    (r"\.execute(?:many|script)?\(|sqlite3|_connection\(|save_json|change_json", "changes how data is saved"),
    (r"getenv|os\.environ|dotenv", "reads settings that can hold keys"),
    (r"\.(?:ban|kick|timeout|purge|delete|create_webhook|add_roles|remove_roles)\(", "acts on members or messages"),
    (r"ClientSession|\.(?:get|post|put|patch|delete)\(\s*f?[\"']https?:|urlopen|requests\.", "talks to another website"),
    (r"^\s*(?:from|import)\s", "changes what's imported"),
)
SECRETS = (
    (r"[MNO][A-Za-z\d_-]{23,27}\.[\w-]{6}\.[\w-]{27,}", "a Discord token"),
    (r"\b(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{20,}|github_pat_\w{20,}", "a GitHub token"),
    (r"\bsk-[A-Za-z0-9_-]{16,}|\bAIza[\w-]{30,}|\bAKIA[A-Z0-9]{16}\b|\bxox[abp]-[\w-]{10,}", "an API key"),
    (r"discord(?:app)?\.com/api/webhooks/\d+", "a Discord webhook address"),
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "a private key"),
    (r"(?i)\b(?:password|passwd|secret|token|api_?key)\b[\"']?\s*[:=]\s*[\"'][^\"'{}\s]{8,}[\"']", "a password or key"),
    (r"(?i)[\w.+-]+@(?:gmail|outlook|hotmail|yahoo|icloud)\.\w+", "a personal email address"),
)
SQL = re.compile(r"\b(?:SELECT .* FROM|INSERT (?:OR \w+ )?INTO|UPDATE \w+ SET|DELETE FROM|CREATE (?:TABLE|INDEX)|ALTER TABLE|DROP )", re.S)
SLOT = re.compile(r"\{[^{}]*\}|%[sdif]")


@dataclass(frozen=True)
class Finding:
    stop: bool
    name: str
    text: str


class Blank(ast.NodeTransformer):
    def __init__(self):
        self.values = []

    def visit_Constant(self, node):
        if isinstance(node.value, (str, int, float)) and not isinstance(node.value, bool):
            self.values.append(node.value)
            return ast.copy_location(ast.Constant(type(node.value).__name__), node)
        return node


def shape(source):
    blank = Blank()
    return ast.dump(blank.visit(ast.parse(source))), blank.values


def public_addresses(text):
    for found in re.findall(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])", text):
        try:
            if ipaddress.ip_address(found).is_global:
                yield found
        except ValueError:
            continue


def place_of(name):
    return next((why for place, why in PLACES.items() if name == place or (place.endswith("/") and name.startswith(place))), None)


def secrets_in(lines):
    text = "\n".join(lines)
    found = [what for pattern, what in SECRETS if re.search(pattern, text)]
    return found + (["a public IP address"] if any(public_addresses(text)) else [])


def wording(name, before, after):
    for old, new in zip(before, after, strict=True):
        if old == new or not isinstance(old, str):
            continue
        if SQL.search(old) or SQL.search(new):
            yield Finding(True, name, "changes a database query.")
        elif re.fullmatch(r"[a-z0-9]+(?:[_.:/-][a-z0-9]+)+", old):
            yield Finding(True, name, f"changes “{old}”, which looks like a name the code uses, not wording people see.")
        elif re.fullmatch(r"[a-z0-9]+", old):
            yield Finding(False, name, f"changes “{old}” to “{str(new)[:40]}”. If that's a name the code uses, something could stop working.")
        elif sorted(SLOT.findall(old)) != sorted(SLOT.findall(str(new))):
            yield Finding(True, name, "adds or removes a {placeholder} the code fills in.")
        elif re.search(r"@everyone|@here", str(new)) and not re.search(r"@everyone|@here", old):
            yield Finding(True, name, "adds @everyone or @here.")


def python(edit):
    try:
        after, new = shape(edit.new.decode("utf-8"))
    except (SyntaxError, ValueError) as error:
        line = getattr(error, "lineno", None)
        yield Finding(True, edit.name, f"won't run: {getattr(error, 'msg', None) or 'it cannot be read'}"
                      + (f" on line {line}." if line else "."))
        return
    try:
        before, old = shape(edit.old.decode("utf-8"))
    except (SyntaxError, ValueError):
        before, old = None, []
    if before == after:
        yield from wording(edit.name, old, new)
        return
    changed = "\n".join(sum(edit.changed(), []))
    for pattern, why in CODE:
        if re.search(pattern, changed, re.M):
            yield Finding(True, edit.name, f"{why}.")
    yield Finding(False, edit.name, "changes code, not only wording. The tests might not cover it, so try it on beta.")


def judge(look):
    out = []
    lines = 0
    for edit in look.edits:
        why = place_of(edit.name)
        if why:
            out.append(Finding(True, edit.name, f"{why}."))
            continue
        if not edit.is_text:
            out.append(Finding(True, edit.name, "isn't a text file, so it can't be checked here."))
            continue
        before, after = edit.changed()
        lines += len(before) + len(after)
        out += [Finding(True, edit.name, f"has {what} in it. Take it out before anything else.") for what in secrets_in(after)]
        if edit.name.endswith(".py"):
            out += python(edit)
    if len(look.edits) > MOST_FILES:
        out.append(Finding(True, "", f"{len(look.edits)} files changed. The most for a small edit is {MOST_FILES}."))
    if lines > MOST_LINES:
        out.append(Finding(True, "", f"{lines} lines changed. The most for a small edit is {MOST_LINES}."))
    out += [Finding(True, name, "is missing from the folder.") for name in look.missing[:5]]
    if look.edits:
        out += [Finding(False, name, "is a new file, so it won't be released.") for name in look.unlisted[:5]]
    return sorted(dict.fromkeys(out), key=lambda found: not found.stop)


def allowed(findings):
    return not any(found.stop for found in findings)
