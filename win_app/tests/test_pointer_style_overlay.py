"""Exercise the actual Qt clock lifecycle without native overlays or cursor access."""
import sys
import unittest
from unittest import mock

from PySide6.QtWidgets import QApplication
from core import pointer_style
import pointer_style_overlay


class PointerStyleOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_visible_state_starts_paced_timer_and_close_stops_it(self):
        with mock.patch.object(pointer_style_overlay, 'supported', return_value=True):
            if sys.platform == 'win32':
                self.enterContext(mock.patch.object(pointer_style_overlay, '_Win32PointerOverlay'))
            overlay = pointer_style_overlay.PointerStyleOverlay()
        self.addCleanup(overlay.close)
        state = pointer_style.PointerStyleState().toggle_laser()
        with mock.patch.object(overlay, '_render') as render:
            self.assertTrue(overlay.update(state))
            render.assert_called_once()
        self.assertTrue(overlay._clock.isActive())
        self.assertGreater(overlay._clock.interval(), 0)
        overlay.close()
        self.assertFalse(overlay._clock.isActive())
        self.assertIsNone(overlay._state)
