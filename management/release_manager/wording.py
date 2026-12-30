from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

from management.release_manager import suite
from management.release_manager.checks import shape

SHORTEST = 4


def swaps(edits):
    out = []
    for edit in edits:
        if not edit.name.endswith(".py"):
            continue
        (before, old), (after, new) = shape(edit.old.decode("utf-8")), shape(edit.new.decode("utf-8"))
        if before != after:
            continue
        for was, now in zip(old, new, strict=True):
            if was == now or not isinstance(was, str) or not isinstance(now, str):
                continue
            start = len(os.path.commonprefix([was, now]))
            tail = len(os.path.commonprefix([was[start:][::-1], now[start:][::-1]]))
            out.append((was, now, start, len(was) - tail, now[start:len(now) - tail]))
    return out


def reworded(quote, changes):
    if len(quote.strip()) < SHORTEST:
        return None
    found = set()
    for was, now, start, end, fresh in changes:
        if was in quote:
            found.add(quote.replace(was, now))
            continue
        at = was.find(quote)
        while at >= 0:
            if at <= start and end <= at + len(quote):
                found.add(quote[:start - at] + fresh + quote[end - at:])
            at = was.find(quote, at + 1)
    return found.pop() if len(found) == 1 else None


def update(source, functions, changes):
    rows = source.splitlines(keepends=True)
    spots = []
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)) or function.name not in functions:
            continue
        for node in ast.walk(function):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.lineno == node.end_lineno:
                fresh = reworded(node.value, changes)
                if fresh is not None and fresh != node.value:
                    spots.append((node.lineno - 1, node.col_offset, node.end_col_offset, node.value, fresh))
    for line, start, end, old, new in sorted(set(spots), reverse=True):
        raw = rows[line].encode("utf-8")
        piece = raw[start:end].decode("utf-8")
        if piece.count(old) != 1:
            continue
        rows[line] = (raw[:start] + piece.replace(old, new).encode("utf-8") + raw[end:]).decode("utf-8")
    fresh = "".join(rows)
    try:
        now = [node.value for node in ast.walk(ast.parse(fresh)) if isinstance(node, ast.Constant)]
    except SyntaxError:
        return source
    return fresh if all(new in now for *_, new in spots) else source


def failing(root, module):
    environment = {**os.environ, "PYTHON_DOTENV_DISABLED": "1", "PYTHONIOENCODING": "utf-8"}
    environment.pop("PYTHONPATH", None)
    done = subprocess.run([sys.executable, "-B", "-m", "unittest", module], cwd=root, env=environment, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300, **suite.quiet())
    names = set(re.findall(r"^(?:FAIL|ERROR): (\w+)", done.stdout.decode("utf-8", "replace"), re.M))
    return names if names or not done.returncode else None


def follow(root, edits, emit=lambda text: None):
    changes = swaps(edits)
    changed = []
    if not changes:
        return changed
    for path in sorted((Path(root) / "tests").rglob("test*.py")):
        source = path.read_text(encoding="utf-8")
        quotes = {node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        if not any(reworded(quote, changes) for quote in quotes):
            continue
        name = path.relative_to(root).as_posix()
        module = name.removesuffix(".py").replace("/", ".")
        broken = failing(root, module)
        if not broken:
            continue
        fresh = update(source, broken, changes)
        if fresh == source:
            continue
        raw = path.read_bytes()
        path.write_bytes(fresh.replace("\n", "\r\n").encode("utf-8") if b"\r\n" in raw else fresh.encode("utf-8"))
        if failing(root, module) != set():
            path.write_bytes(raw)
            continue
        changed.append(name)
        emit(f"{name} quoted the old words, so it now quotes yours.")
    return changed
