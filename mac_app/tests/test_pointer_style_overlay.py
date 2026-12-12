"""Construct the real overlay and clock without displaying a native window."""
import unittest
from unittest import mock

import pointer_style_overlay


class PointerStyleOverlayTests(unittest.TestCase):
    def test_startup_and_empty_state_close_without_a_window(self):
        overlay = pointer_style_overlay.PointerStyleOverlay()
        self.addCleanup(overlay.close)
        self.assertIsNone(overlay._clock.source)
        with mock.patch.object(overlay, '_ensure_window', side_effect=AssertionError('window created')):
            self.assertTrue(overlay.update(None))
            overlay.close()
        self.assertIsNone(overlay._window)
        self.assertIsNone(overlay._clock.source)
