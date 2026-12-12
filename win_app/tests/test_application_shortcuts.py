"""Qt application bindings without showing a window or starting Beamer services."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QWidget

import kvm_bridge_win


class ApplicationShortcutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = QWidget()
        self.owner = SimpleNamespace(
            _zoom_content=self.widget, _config=SimpleNamespace(application_shortcuts={}),
            _application_shortcuts=[], quit=Mock(), close=Mock(),
            _select_page=Mock(), _change_zoom=Mock())
        back = QShortcut(QKeySequence("Alt+Left"), self.widget)
        back.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.owner._capability_ledgers = [SimpleNamespace(back_shortcut=back)]

    def tearDown(self):
        self.widget.deleteLater()
        self.app.processEvents()

    def rebuild(self, overrides):
        self.owner._config.application_shortcuts = overrides
        kvm_bridge_win.WindowsApplication._refresh_application_shortcuts(self.owner)
        return self.owner._application_shortcuts

    @staticmethod
    def keys(shortcuts):
        return [item.key().toString(QKeySequence.SequenceFormat.PortableText)
                for item in shortcuts if item.isEnabled()]

    def test_override_disable_and_reset_replace_old_bindings(self):
        original = self.rebuild({})
        self.assertIn("Ctrl+Q", self.keys(original))
        self.assertIn("Ctrl+W", self.keys(original))
        self.assertIn("Ctrl+=", self.keys(original))
        changed = self.rebuild({"quit": "ctrl+alt+k", "close": "", "zoom_in": "cmd+f9"})
        self.assertTrue(all(not item.isEnabled() for item in original))
        self.assertIn("Ctrl+Alt+K", self.keys(changed))
        self.assertIn("Meta+F9", self.keys(changed))
        self.assertNotIn("Ctrl+W", self.keys(changed))
        self.assertNotIn("Ctrl+=", self.keys(changed))
        self.assertNotIn("Ctrl++", self.keys(changed))
        self.owner.quit_shortcut.activated.emit()
        self.owner.quit.assert_called_once_with()
        zoom = next(item for item in changed if item.key().toString() == "Meta+F9")
        zoom.activated.emit()
        self.owner._change_zoom.assert_called_once_with(1)
        reset = self.rebuild({})
        self.assertTrue(all(not item.isEnabled() for item in changed))
        self.assertIn("Ctrl+Q", self.keys(reset))
        self.assertIn("Ctrl+W", self.keys(reset))
        self.assertIn("Ctrl+=", self.keys(reset))

    def test_desktop_page_bindings_follow_sidebar_order_without_a_phone_command(self):
        from core.shortcut_customiser import application_defaults

        shortcuts = self.rebuild({})
        bindings = {shortcut.key().toString(QKeySequence.SequenceFormat.PortableText): shortcut
                    for shortcut in shortcuts if shortcut.isEnabled()}
        for number, page in enumerate(("crossing", "features", "design", "transfers", "audio", "readiness", "app"), 1):
            with self.subTest(page=page):
                key = "Ctrl+" + str(number)
                self.assertIn(key, bindings)
                self.owner._select_page.reset_mock()
                bindings[key].activated.emit()
                self.owner._select_page.assert_called_once_with(page)
        self.assertNotIn("page:mobile", application_defaults("windows"))

    def test_capability_back_rebinds_disables_and_resets_in_its_existing_context(self):
        back = self.owner._capability_ledgers[0].back_shortcut
        self.rebuild({"back": "ctrl+alt+b"})
        self.assertEqual(back.key().toString(), "Ctrl+Alt+B")
        self.assertEqual(back.context(), Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.rebuild({"back": ""})
        self.assertFalse(back.isEnabled())
        self.assertTrue(back.key().isEmpty())
        self.rebuild({})
        self.assertTrue(back.isEnabled())
        self.assertEqual(back.key().toString(), "Alt+Left")


if __name__ == "__main__":
    unittest.main()
