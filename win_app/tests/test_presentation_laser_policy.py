"""Laser placement uses Qt logical coordinates and cannot receive input or focus."""
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

import presentation_laser_overlay as laser


class LaserPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_marker_centres_on_logical_position_without_taking_input(self):
        marker = laser.LaserOverlay()
        self.addCleanup(marker.close)
        marker.show_at((101.3, 205.8))
        self.assertEqual((marker.x(), marker.y(), marker.width(), marker.height()), (91, 196, 20, 20))
        self.assertEqual(marker.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertTrue(marker.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        self.assertTrue(marker.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertTrue(marker.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertTrue(marker.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))

    def test_position_preserves_qt_global_logical_coordinates(self):
        with patch.object(laser.QCursor, "pos", return_value=QPoint(-1280, 123)):
            self.assertEqual(laser.LaserOverlay.position(), (-1280, 123))
