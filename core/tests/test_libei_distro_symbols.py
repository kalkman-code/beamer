"""Every libei symbol Beamer needs exists in the oldest system libei of each native Linux target.

win_app/libei.py binds libei with ctypes, so a symbol a distribution's libei lacks fails only at run
time, on that distribution (ei_disconnect, libei 1.4+, on Ubuntu 24.04's 1.2.1).
This reads libei.py's source, not a library: a symbol counts as needed unless every use of it sits
under `if hasattr(..., "<symbol>")`. The exports come from packaging/linux/libei_symbols.json,
which tools/libei_symbols.py builds from each target's release packages; the targets are
packages.py's SUPPORTED_TARGETS."""

import ast
import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIBEI = ROOT / "win_app" / "libei.py"
TABLE = ROOT / "packaging" / "linux" / "libei_symbols.json"
SYMBOL = re.compile(r"ei_[a-z0-9_]+")
SPEC = importlib.util.spec_from_file_location("beamer_linux_packages_symbols", ROOT / "packaging" / "linux" / "packages.py")
packages = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(packages)


def _guard(test: ast.expr) -> set:
    """The symbols an if-test proves present: hasattr(x, "ei_...") calls, alone or joined by and."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return set().union(*(_guard(value) for value in test.values))
    if _is_hasattr(test) and isinstance(test.args[1].value, str):
        return {test.args[1].value}
    return set()


def _is_hasattr(node) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "hasattr"
            and len(node.args) == 2 and isinstance(node.args[1], ast.Constant))


def bound_symbols(source: str) -> dict:
    """Each ei_ symbol the module names, as an attribute or a string, mapped to True when it is
    needed: named at least once outside a hasattr guard for it. Under a guard, only a direct call
    (lib.ei_x(...)) or a configuration (lib.ei_x.restype = ...) is optional; an alias such as
    fn = lib.ei_x, or a def or lambda, can be used after the guard, so it counts as needed."""
    found = {}

    def visit(node, guarded, parent):
        if _is_hasattr(node):
            visit(node.args[0], guarded, node)
            return
        if isinstance(node, ast.If):
            visit(node.test, guarded, node)
            for child in node.body:
                visit(child, guarded | _guard(node.test), node)
            for child in node.orelse:
                visit(child, guarded, node)
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            guarded = frozenset()
        if isinstance(node, ast.Attribute) and node.attr.startswith("ei_"):
            direct = ((isinstance(parent, ast.Call) and parent.func is node)
                      or (isinstance(parent, ast.Attribute) and parent.value is node))
            found[node.attr] = found.get(node.attr, False) or not (direct and node.attr in guarded)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and SYMBOL.fullmatch(node.value):
            found[node.value] = found.get(node.value, False) or node.value not in guarded
        for child in ast.iter_child_nodes(node):
            visit(child, guarded, node)

    visit(ast.parse(source), frozenset(), None)
    return found


def missing(source: str, table: dict) -> dict:
    needed = {name for name, required in bound_symbols(source).items() if required}
    return {target: sorted(needed - set(row["exports"])) for target, row in table["targets"].items()
            if needed - set(row["exports"])}


class LibeiDistroSymbolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = json.loads(TABLE.read_text(encoding="utf-8"))
        cls.source = LIBEI.read_text(encoding="utf-8")

    def test_the_table_covers_every_native_linux_target(self):
        self.assertEqual(set(self.table["targets"]), set(packages.SUPPORTED_TARGETS))
        for target, row in self.table["targets"].items():
            self.assertEqual(set(row["packages"]), packages.SUPPORTED_TARGETS[target], target)
            self.assertIn("ei_new_sender", row["exports"], target)

    def test_every_needed_symbol_is_in_each_targets_oldest_libei(self):
        gaps = missing(self.source, self.table)
        self.assertEqual(gaps, {}, "\n".join(
            f"{target} (libei {self.table['targets'][target]['libei']}) lacks {', '.join(names)}: "
            f"bind it only if hasattr(lib, name), and call it only under the same check"
            for target, names in gaps.items()))

    def test_the_reader_sees_libeis_bindings(self):
        symbols = bound_symbols(self.source)
        # The signatures table, the variadic binding and the calls all count.
        for name in ("ei_new_sender", "ei_seat_bind_capabilities", "ei_device_keyboard_key"):
            self.assertTrue(symbols.get(name), name)
        self.assertGreater(len(symbols), 50)

    def test_a_guarded_symbol_is_optional_and_an_unguarded_call_is_not(self):
        table = {"targets": {"old": {"libei": "1.2", "exports": ["ei_unref"]}}}
        guarded = (
            'lib.ei_unref.restype = None\n'
            'if hasattr(lib, "ei_disconnect"):\n'
            '    lib.ei_disconnect.argtypes = []\n'
            'if self._ei and hasattr(self._lib, "ei_disconnect"):\n'
            '    self._lib.ei_disconnect(self._ei)\n')
        self.assertEqual(missing(guarded, table), {})
        self.assertEqual(missing(guarded + 'self._lib.ei_disconnect(self._ei)\n', table),
                         {"old": ["ei_disconnect"]})
        self.assertEqual(missing('signatures = {"ei_disconnect": (None, [p])}\n', table),
                         {"old": ["ei_disconnect"]})
        self.assertEqual(missing('if hasattr(lib, "ei_ping"):\n    pass\nelse:\n    lib.ei_ping()\n', table),
                         {"old": ["ei_ping"]})
        # An alias or a def made under the guard can run after it.
        self.assertEqual(missing('if hasattr(lib, "ei_ping"):\n    fn = lib.ei_ping\nfn()\n', table),
                         {"old": ["ei_ping"]})
        self.assertEqual(missing('if hasattr(lib, "ei_ping"):\n    def ping():\n        lib.ei_ping()\n', table),
                         {"old": ["ei_ping"]})
        # A log line that names a symbol is not a binding.
        self.assertEqual(missing('log.info("ei_ping missing: %s", x)\n', table), {})


if __name__ == "__main__":
    unittest.main()
