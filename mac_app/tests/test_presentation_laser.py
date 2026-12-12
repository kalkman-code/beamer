"""Rasterise the actual PointerStyleOverlay presenter shortcut path.

The historical filename is retained for the runner. Receiver key swallowing
is covered separately by core.tests.test_pointer_style.
"""
import unittest
from unittest import mock

import AppKit
import Quartz

from core import pointer_style
import pointer_style_overlay


class LaserRasterTests(unittest.TestCase):
    def test_toggle_laser_draws_red_dot_then_empty_view_and_stops_overlay(self):
        state = pointer_style.PointerStyleState()
        view = pointer_style_overlay._overlay_view_class().alloc().initWithFrame_(((0, 0), (96, 80)))

        def raster(snapshot):
            view._state, view._cursor = snapshot, (32.0, 40.0)
            data = bytearray(96 * 80 * 4)
            context = Quartz.CGBitmapContextCreate(data, 96, 80, 8, 96 * 4,
                Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
                Quartz.kCGImageAlphaPremultipliedLast | Quartz.kCGBitmapByteOrder32Big)
            AppKit.NSGraphicsContext.saveGraphicsState()
            try:
                AppKit.NSGraphicsContext.setCurrentContext_(
                    AppKit.NSGraphicsContext.graphicsContextWithCGContext_flipped_(context, False))
                view.drawRect_(view.bounds())
            finally:
                AppKit.NSGraphicsContext.restoreGraphicsState()
            return data

        on = state.toggle_laser(now=0)
        self.assertTrue(pointer_style.shown(on, now=0))
        painted = raster(on)
        centre = painted[(40 * 96 + 32) * 4:(40 * 96 + 33) * 4]
        self.assertGreater(centre[3], 200)
        self.assertGreater(centre[0], centre[1] * 3)
        self.assertGreater(centre[0], centre[2] * 3)
        self.assertEqual(painted[(40 * 96 + 80) * 4 + 3], 0)
        self.assertEqual(painted[3], 0)
        self.assertGreater(sum(alpha > 0 for alpha in painted[3::4]), 500)

        off = state.toggle_laser(now=1)
        self.assertIsNone(off)
        self.assertFalse(any(raster(off)))
        overlay = pointer_style_overlay.PointerStyleOverlay()
        self.addCleanup(overlay.close)
        overlay._clock = mock.Mock()
        with mock.patch.object(overlay, "_ensure_window"), \
             mock.patch.object(overlay, "_sync_cursor") as sync, \
             mock.patch.object(overlay, "_hide_window") as hide:
            self.assertTrue(overlay.update(on))
            sync.assert_called_once_with()
            overlay._clock.start.assert_called_once_with()
            self.assertTrue(overlay.update(off))
            self.assertIsNone(overlay._state)
            overlay._clock.stop.assert_called_once_with()
            hide.assert_called_once_with()
