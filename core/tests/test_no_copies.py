"""What both apps share lives once, in core/. Until 1.5.0 each shared module was two byte-identical
copies, one in mac_app/ and one in win_app/, kept in step by a test; a copy creeping back into
either app would shadow nothing (the apps import `core.x`) but would drift unseen.

This fails if any app folder, or its tests, holds a file named like one of core's.
"""

import ast
import os
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_CORE = os.path.dirname(_TESTS_DIR)
_REPO_ROOT = os.path.dirname(_CORE)
_APPS = ("mac_app", "win_app")


def _files(folder, keep):
    return {name for name in os.listdir(folder) if os.path.isfile(os.path.join(folder, name)) and keep(name)}


class NoCopiesTests(unittest.TestCase):
    def test_no_app_holds_a_copy_of_a_core_module(self):
        modules = _files(_CORE, lambda name: name.endswith(".py") and name != "__init__.py")
        self.assertIn("protocol.py", modules)
        for app in _APPS:
            with self.subTest(app=app):
                overlap = modules & _files(os.path.join(_REPO_ROOT, app), lambda name: name.endswith(".py"))
                expected = {"shortcut_customiser.py", "node_input.py"}
                if app == "mac_app":
                    expected.update({"support_matrix.py", "tray_menu.py"})
                self.assertEqual(overlap, expected)
                with open(os.path.join(_CORE, "shortcut_customiser.py"), encoding="utf-8") as source:
                    shared = source.read()
                with open(os.path.join(_REPO_ROOT, app, "shortcut_customiser.py"), encoding="utf-8") as source:
                    adapter = source.read()
                self.assertNotEqual(adapter, shared)
                # Windows added peerlist to the same import for address privacy (b01b9f09c).
                shared_imports = {
                    (alias.name, alias.asname)
                    for statement in ast.parse(adapter).body
                    if isinstance(statement, ast.ImportFrom)
                    and statement.level == 0 and statement.module == "core"
                    for alias in statement.names
                }
                self.assertIn(("shortcut_customiser", "shortcuts"), shared_imports)
                if app == "mac_app":
                    with open(os.path.join(_REPO_ROOT, app, "support_matrix.py"), encoding="utf-8") as source:
                        adapter = source.read()
                    self.assertIn("from core.support_matrix import", adapter)
                    with open(os.path.join(_CORE, "support_matrix.py"), encoding="utf-8") as source:
                        self.assertNotEqual(adapter, source.read())
                    with open(os.path.join(_REPO_ROOT, app, "tray_menu.py"), encoding="utf-8") as source:
                        native_menu = source.read()
                    self.assertIn("from core.tray_menu import", native_menu)
                    with open(os.path.join(_CORE, "tray_menu.py"), encoding="utf-8") as source:
                        self.assertNotEqual(native_menu, source.read())

    def test_no_app_holds_a_copy_of_a_core_test(self):
        tests = _files(_TESTS_DIR, lambda name: name != "__init__.py" and not name.startswith("__"))
        self.assertIn("pairing_vectors.json", tests)
        for app in _APPS:
            with self.subTest(app=app):
                overlap = tests & _files(os.path.join(_REPO_ROOT, app, "tests"), lambda name: True)
                # The response suite shares a basename, but covers each shell's adapter; its
                # content must still differ from the shared core protocol test below.
                expected = {"test_shortcut_customiser.py", "test_uifix.py",
                                           "test_settings_search.py",
                                           "test_presentation_laser.py", "test_tray_response.py",
                                           "test_beam_actions_off.py",
                                           "keychain_guard.py"}
                if app == 'mac_app':
                    expected.add('test_scroll_phases.py')
                self.assertEqual(overlap, expected)
                for name in overlap:
                    with open(os.path.join(_TESTS_DIR, name), encoding="utf-8") as source:
                        shared = source.read()
                    with open(os.path.join(_REPO_ROOT, app, "tests", name), encoding="utf-8") as source:
                        adapter = source.read()
                    self.assertNotEqual(adapter, shared)
                    if name == "keychain_guard.py":
                        self.assertIn('root / "core" / "tests" / "keychain_guard.py"', adapter, app)
                        self.assertNotIn("def _install", adapter, app)
                    if name == "test_tray_response.py":
                        self.assertIn("TrayResponse", adapter, app)


if __name__ == "__main__":
    unittest.main()
