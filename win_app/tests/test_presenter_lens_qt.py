"""Synthetic display and image contracts; no physical capture or visible windows."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from core.presenter_lens import Plan
from presenter_lens_qt import _LensCapture, _Overlay


class LensCaptureTests(unittest.TestCase):
    def test_retina_capture_uses_logical_crop_and_checks_physical_identity(self):
        capture = _LensCapture.__new__(_LensCapture)
        capture._bindings = {}
        rect = NS(x=lambda: -1000, y=lambda: 0, width=lambda: 1000, height=lambda: 800)
        screen = NS(geometry=lambda: rect, devicePixelRatio=lambda: 2, name=lambda: 'physical',
                    grabWindow=Mock(return_value=NS(toImage=lambda: 'image')))
        with patch('presenter_lens_qt.QGuiApplication.screens', return_value=[screen]), patch(
                'presenter_lens_qt.physical_displays', return_value=[('physical', 'monitor-1', (-1000, 0, 2000, 1600))]):
            self.assertEqual(capture._screen_grab((-900, 100, 96, 96)), 'image')
        screen.grabWindow.assert_called_once_with(0, 100, 100, 96, 96)

    def test_virtual_display_never_reaches_capture(self):
        capture = _LensCapture.__new__(_LensCapture)
        capture._bindings = {}
        rect = NS(x=lambda: 0, y=lambda: 0, width=lambda: 1000, height=lambda: 800)
        screen = NS(geometry=lambda: rect, devicePixelRatio=lambda: 1, name=lambda: 'virtual', grabWindow=Mock())
        with patch('presenter_lens_qt.QGuiApplication.screens', return_value=[screen]), patch(
                'presenter_lens_qt.physical_displays', return_value=[]):
            self.assertIsNone(capture._screen_grab((0, 0, 96, 96)))
        screen.grabWindow.assert_not_called()

    def test_source_crossing_previous_lens_hides_and_flushes_before_capture(self):
        overlay = _Overlay()
        overlay.window = Mock()
        overlay._shown = (500, 300, 192, 192)
        with patch('presenter_lens_qt.QGuiApplication.sync') as sync:
            self.assertTrue(overlay.prepare(Plan((500, 300, 96, 96), (608, 204, 192, 192))))
        overlay.window.hide.assert_called_once()
        self.assertIsNone(overlay._shown)
        self.assertIsNone(overlay.window.image)
        sync.assert_called_once()


if __name__ == '__main__': unittest.main()
