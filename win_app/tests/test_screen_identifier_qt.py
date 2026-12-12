import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from core.return_edge import Rect
import identify_screens_qt as screen_identification


class ScreenIdentificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.identifier = screen_identification.ScreenIdentifier()
        self.addCleanup(self.identifier.hide)

    def displays(self):
        return {str(index): Rect(g.x(), g.y(), g.width(), g.height())
                for index, screen in enumerate(self.app.screens()) for g in [screen.geometry()]}

    def test_numbers_do_not_take_focus_or_pointer_and_expire(self):
        self.identifier.show(self.displays())
        self.assertEqual([w.number for w in self.identifier.windows],
                         [str(index + 1) for index in range(len(self.app.screens()))])
        for window in self.identifier.windows:
            self.assertTrue(window.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            self.assertTrue(window.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
            self.assertEqual(window.geometry().center(), window.screen().geometry().center())
        self.assertTrue(self.identifier.timer.isActive())
        self.assertEqual(self.identifier.timer.interval(), 3000)
        self.identifier.timer.timeout.emit()
        self.assertFalse(self.identifier.windows)
        self.assertFalse(self.identifier.timer.isActive())

    def test_repeat_click_replaces_windows_and_restarts_expiry(self):
        self.identifier.show(self.displays())
        first = list(self.identifier.windows)
        self.identifier.show(self.displays())
        self.assertTrue(all(not window.isVisible() for window in first))
        self.assertEqual(len(self.identifier.windows), len(self.app.screens()))
        self.assertTrue(self.identifier.timer.isActive())

    def test_unmatched_geometry_clears_previous_badges(self):
        self.identifier.show(self.displays())
        with patch("desktop_portal._match_rectangles", return_value=[]):
            with self.assertRaises(RuntimeError):
                self.identifier.show(self.displays())
        self.assertFalse(self.identifier.windows)
        self.assertFalse(self.identifier.timer.isActive())
