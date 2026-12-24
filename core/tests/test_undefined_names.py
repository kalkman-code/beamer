from __future__ import annotations

import ast
import builtins
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
ALWAYS = {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__path__"}


def undefined(source):
    tree = ast.parse(source)
    known, used = set(ALWAYS) | set(dir(builtins)), {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if any(alias.name == "*" for alias in node.names):
                return {}
            known |= {(alias.asname or alias.name).split(".")[0] for alias in node.names}
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            known.add(node.name)
        elif isinstance(node, ast.arg):
            known.add(node.arg)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            known |= set(node.names)
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            known.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            known.add(node.rest)
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                used.setdefault(node.id, node.lineno)
            else:
                known.add(node.id)
    return {name: line for name, line in used.items() if name not in known}


class UndefinedNameTests(unittest.TestCase):
    def test_the_check_sees_a_name_nothing_defines(self):
        self.assertEqual(undefined("import os\ndef f():\n    return missing.path\n"), {"missing": 3})

    def test_app_modules_use_only_names_they_define(self):
        found = []
        for folder in ("core", "mac_app", "win_app"):
            for path in sorted((ROOT / folder).glob("*.py")):
                for name, line in undefined(path.read_text(encoding="utf-8")).items():
                    found.append(f"{path.relative_to(ROOT)}:{line} {name}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
