"""Rasterise the actual PointerStyleOverlay presenter shortcut path.

The historical filename is retained for the runner. Receiver key swallowing
is covered separately by core.tests.test_pointer_style.
"""
import sys
import unittest
from unittest import mock

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from core import pointer_style
import pointer_style_overlay


class LaserRasterTests(unittest.TestCase):
    def test_toggle_laser_paints_red_dot_then_stops_drawing_and_hides_overlay(self):
        app = QApplication.instance() or QApplication([])
        state = pointer_style.PointerStyleState()
        image = QImage(96, 80, QImage.Format.Format_RGBA8888)
        image.fill(0)
        with mock.patch.object(pointer_style_overlay, "supported", return_value=True):
            if sys.platform == "win32":
                self.enterContext(mock.patch.object(pointer_style_overlay, "_Win32PointerOverlay"))
            overlay = pointer_style_overlay.PointerStyleOverlay()
        self.addCleanup(overlay.close)

        def raster():
            painter = QPainter(image)
            try:
                pointer_style_overlay._paint_pointer_style(
                    painter, QRectF(0, 0, 96, 80), 32.0, 40.0, overlay._state)
            finally:
                painter.end()

        with mock.patch.object(overlay, "_render", side_effect=raster) as render, \
             mock.patch.object(overlay, "_hide") as hide:
            on = state.toggle_laser(now=0)
            self.assertTrue(overlay.update(on))
            render.assert_called_once_with()
            centre = image.pixelColor(32, 40)
            self.assertGreater(centre.alpha(), 200)
            self.assertGreater(centre.red(), centre.green() * 3)
            self.assertGreater(centre.red(), centre.blue() * 3)
            self.assertEqual(image.pixelColor(80, 40).alpha(), 0)
            self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
            self.assertGreater(sum(alpha > 0 for alpha in bytes(image.bits())[3::4]), 500)
            self.assertTrue(overlay._clock.isActive())
            off = state.toggle_laser(now=1)
            self.assertIsNone(off)
            self.assertTrue(overlay.update(off))
            overlay._tick()
            self.assertEqual(render.call_count, 1)
            self.assertFalse(overlay._clock.isActive())
            self.assertIsNone(overlay._state)
            self.assertTrue(hide.called)
