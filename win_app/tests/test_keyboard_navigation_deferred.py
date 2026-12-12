"""A window may build its widgets without the app-wide keyboard filter, and loses nothing by it (WEIGHT171b)."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QSlider, QSpinBox, QWidget

import widgets


class KeyboardNavigationDeferredTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.navigation = widgets.keyboard_navigation()

    def setUp(self):
        self.navigation.set(False)
        self.window = QWidget()
        self.field = QLineEdit(self.window)
        self.window.show()
        self.field.setFocus()

    def tearDown(self):
        self.navigation.set(False)
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def tab(self):
        QTest.keyClick(self.field, Qt.Key.Key_Tab)

    def test_filter_sees_no_event_while_deferred_and_all_events_after(self):
        self.tab()
        self.assertTrue(self.navigation.active, "the filter must work before the block")
        self.navigation.set(False)
        with widgets.keyboard_navigation_deferred():
            self.tab()
            self.assertFalse(self.navigation.active, "the filter must be off while a window builds")
        self.tab()
        self.assertTrue(self.navigation.active, "the filter must be back after the block")

    def test_filter_returns_even_when_the_build_raises(self):
        with self.assertRaises(RuntimeError):
            with widgets.keyboard_navigation_deferred():
                raise RuntimeError("constructor failed")
        self.tab()
        self.assertTrue(self.navigation.active)

    def test_wheel_controls_built_inside_end_up_strong_focus(self):
        with widgets.keyboard_navigation_deferred():
            built = [QComboBox(self.window), QSlider(self.window), QSpinBox(self.window)]
            for control in built:
                control.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
                control.show()
            untouched = QLineEdit(self.window)
            untouched.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
        for control in built:
            with self.subTest(type(control).__name__):
                self.assertEqual(control.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        self.assertEqual(untouched.focusPolicy(), Qt.FocusPolicy.WheelFocus)

    def test_wheel_controls_built_after_are_still_fixed_by_the_polish_rule(self):
        with widgets.keyboard_navigation_deferred():
            pass
        combo = QComboBox(self.window)
        combo.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
        combo.show()
        self.assertEqual(combo.focusPolicy(), Qt.FocusPolicy.StrongFocus)


if __name__ == "__main__":
    unittest.main()
