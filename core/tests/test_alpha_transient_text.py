"""Evaluate native text expressions without importing either GUI framework."""

import ast
from pathlib import Path
import unittest
from unittest.mock import patch

from core import alpha

ROOT = Path(__file__).resolve().parents[2]


def functions(path):
    return [node for node in ast.walk(ast.parse((ROOT / path).read_text(encoding="utf-8")))
            if isinstance(node, ast.FunctionDef)]


class AlphaTransientTextTests(unittest.TestCase):
    def assert_marked(self, expression, **values):
        namespace = dict(core_alpha=alpha, tr=lambda text: text, N_=lambda text: text,
                         decision={"text": "Send to phone"}, text="Transfer complete")
        namespace.update(values)
        for active in (True, False):
            with self.subTest(active=active), patch.object(alpha, "ACTIVE", active):
                text = eval(compile(ast.Expression(expression), "<native text>", "eval"), namespace)
                self.assertEqual("(Alpha)" in text, active, text)

    def test_drawn_crossing_launchers_and_saved_state_are_marked(self):
        for path in ("mac_app/ledger.py", "win_app/crossing_ledger.py"):
            tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
            for label in ("Draw it", "Redraw", "Drawn on screen"):
                calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                         and node.args and isinstance(node.args[0], ast.Call)
                         and any(isinstance(value, ast.Constant) and value.value == label
                                 for value in ast.walk(node.args[0]))]
                with self.subTest(path=path, label=label):
                    self.assertTrue(any(ast.unparse(node.args[0]).startswith("core_alpha.titled(")
                                        for node in calls), "Drawing control lacks Alpha mark")

    def test_mac_phone_zone_target_and_receipt_states_remain_marked(self):
        checked = 0
        for function in functions("mac_app/phone_zone_mac.py"):
            if function.name not in ("configure", "drag_enter", "_show_receipt", "_update_receipt"):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Assign) and any(
                        ast.unparse(target) in ("self.label", "message") for target in node.targets):
                    with self.subTest(function=function.name, line=node.lineno):
                        self.assert_marked(node.value)
                    checked += 1
        self.assertEqual(checked, 7)

    def test_qt_phone_zone_decisions_and_receipt_remain_marked(self):
        checked = 0
        for function in functions("win_app/phone_zone_qt.py"):
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                if (ast.unparse(node.func) == "self.target.label.setText"
                        or (function.name == "show_receipt" and ast.unparse(node.func) == "QLabel")):
                    with self.subTest(function=function.name, line=node.lineno):
                        self.assert_marked(node.args[0])
                    checked += 1
        self.assertEqual(checked, 3)

    def test_mac_view_menu_marks_only_new_pages(self):
        tree = ast.parse((ROOT / "mac_app/kvm_bridge_app.py").read_text(encoding="utf-8"))
        loop = next(node for node in ast.walk(tree) if isinstance(node, ast.For)
                    and ast.unparse(node.iter) == "enumerate(pages.PAGES)")
        title = next(node.value for node in loop.body if isinstance(node, ast.Assign)
                     and any(ast.unparse(target) == "title" for target in node.targets))
        for key in alpha.PAGES:
            self.assert_marked(title, page=(key, key.title()))
        with patch.object(alpha, "ACTIVE", True):
            text = eval(compile(ast.Expression(title), "<view menu>", "eval"),
                        dict(core_alpha=alpha, tr=lambda text: text, page=("overview", "Overview")))
            self.assertEqual(text, "Overview")


if __name__ == "__main__":
    unittest.main()
