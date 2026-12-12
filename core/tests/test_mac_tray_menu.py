"""Check that controls also remain available outside the menu-bar menu."""

import ast
from pathlib import Path
import unittest


SOURCE = Path(__file__).resolve().parents[2] / 'mac_app' / 'kvm_bridge_app.py'


class MacTrayMenuTests(unittest.TestCase):
    def test_dock_and_support_controls_remain_in_the_window_and_application_menu(self):
        tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
        functions = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        app = ast.unparse(functions['_app_page'])
        self.assertIn('self._dock_module()', app)
        self.assertIn('self._support_module()', app)
        self.assertIn('self._set_show_in_dock', ast.unparse(functions['_dock_module']))
        self.assertIn('self.show_support_export', ast.unparse(functions['_support_module']))
        main_menu = ast.unparse(functions['install_main_menu'])
        self.assertIn("'About Beamer'", main_menu)
        self.assertIn("'showAbout:'", main_menu)
