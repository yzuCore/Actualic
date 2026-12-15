"""Keeps the tests easy to read: a description for each file, clear names and short tests."""
import ast
from pathlib import Path
import re
import unittest

TESTS = Path(__file__).resolve().parent
# Work in progress elsewhere, so it is left as it is.
LEFT_ALONE = {"test_emoji_and_autorole.py"}


def test_files():
    for path in sorted(TESTS.rglob("*.py")):
        if path.name != "__init__.py" and path.name not in LEFT_ALONE:
            yield path, ast.parse(path.read_text(encoding="utf-8-sig"))


def tests_in(tree):
    for group in tree.body:
        if isinstance(group, ast.ClassDef):
            for item in group.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
                    yield item


class ReadableTestRules(unittest.TestCase):
    def test_every_test_file_says_what_it_covers(self):
        missing = [path.name for path, tree in test_files() if not ast.get_docstring(tree)]
        self.assertEqual(missing, [], "Add a one-line description at the top of these files.")

    def test_every_test_name_says_what_it_proves(self):
        vague = [f"{path.name}: {test.name}" for path, tree in test_files() for test in tests_in(tree)
                 if len(test.name.split("_")) < 5 or not re.fullmatch(r"test_[a-z0-9_]{1,80}", test.name)]
        self.assertEqual(vague, [], "Use at least four words and at most 80 characters after test_.")

    def test_no_test_is_longer_than_sixty_lines(self):
        long = [f"{path.name}: {test.name}" for path, tree in test_files() for test in tests_in(tree)
                if test.end_lineno - test.lineno >= 60]
        self.assertEqual(long, [], "Split these, and share their set-up.")


if __name__ == "__main__":
    unittest.main()
