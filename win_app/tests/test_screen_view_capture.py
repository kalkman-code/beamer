"""Offscreen images only; captures never reach a physical display."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import threading
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from core.tests import waiting


class ScreenCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def source(self):
        from screen_view_capture import ScreenViewCapture
        return ScreenViewCapture()

    def test_no_pixels_without_local_consent(self):
        source = self.source()
        with patch.object(source, '_grab_display', side_effect=AssertionError('unapproved pixels')):
            self.assertIsNone(source.capture())
        source.stop()

    def test_generated_full_display_fits_snapshot_envelope(self):
        source = self.source()
        image = QImage(1920, 1080, QImage.Format.Format_RGB32)
        image.fill(0xff5588aa)
        source._approved, source._display = True, object()
        # This is the Qt grab path; on a Wayland session the portal capture replaces it (its own tests
        # are below), so take the portal out for this one.
        with patch.object(source, '_session_safe', return_value=True), patch.object(
                source, '_grab_display', return_value=image), patch.object(source, '_wayland', None):
            frame = source.capture()
        self.assertEqual((frame.width, frame.height, frame.codec), (960, 540, 'jpeg'))
        self.assertLessEqual(len(frame.data), 256 * 1024)
        source.stop()

    def test_stop_during_capture_discards_pixels(self):
        source = self.source()
        source._approved, source._display = True, object()
        def revoked():
            source.stop()
            return QImage(320, 180, QImage.Format.Format_RGB32)
        with patch.object(source, '_session_safe', return_value=True), patch.object(
                source, '_grab_display', side_effect=revoked):
            self.assertIsNone(source.capture())

    def test_local_denial_returns_false(self):
        source = self.source()
        answers = []
        with patch.object(source, '_session_safe', return_value=True), patch.object(
                source, '_choose_display', return_value=None):
            source.request('Paired computer', answers.append)
        self.assertEqual(answers, [False])
        self.assertFalse(source.safe())

    def test_wayland_chooser_runs_in_worker_after_named_local_consent(self):
        source = self.source()
        portal = Mock()
        threads, answers = [], []
        portal.screens.side_effect = lambda selection: threads.append(threading.current_thread()) or [('key', 'Screen')]
        source._wayland = portal
        with patch.object(source, '_approve_wayland', return_value=True) as approve, patch.object(
                source, '_session_safe', return_value=True):
            source.request('Synthetic peer (0123)', answers.append)
            deadline = time.monotonic() + waiting.HANG_SECONDS
            while not answers and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.01)
            self.assertEqual(answers, [True])
            approve.assert_called_once_with('Synthetic peer (0123)', persist=False)
            self.assertNotEqual(threads, [threading.current_thread()])
            self.assertIsNotNone(source._indicator)
            portal.capture.return_value = 'frame'
            self.assertEqual(source.capture(), 'frame')
        source.stop()
        portal.stop.assert_called()

    def test_saved_wayland_consent_still_uses_os_picker(self):
        source = self.source()
        portal = Mock()
        portal.screens.return_value = [("screen", "Monitor")]
        source._wayland = portal
        answers = []
        with patch.object(source, "_session_safe", return_value=True), patch.object(
                source, "_approve_wayland", side_effect=AssertionError("unexpected Beamer prompt")):
            source.request("Computer", answers.append, remembered="wayland-portal", persist=True)
            deadline = time.monotonic() + waiting.HANG_SECONDS
            while not answers and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.01)
        self.assertEqual(answers, [True])
        portal.screens.assert_called_once_with(portal.prepare_selection.return_value)
        source.stop()

    def test_wayland_stop_cancels_pending_chooser_and_rejects_late_approval(self):
        source = self.source()
        portal, started, released, answers = Mock(), threading.Event(), threading.Event(), []
        def choose(selection):
            started.set()
            released.wait(waiting.HANG_SECONDS)
            return [('late', 'Screen')]
        portal.screens.side_effect = choose
        source._wayland = portal
        with patch.object(source, '_approve_wayland', return_value=True), patch.object(
                source, '_session_safe', return_value=True):
            source.request('Synthetic peer', answers.append)
            self.assertTrue(waiting.happened(started))
            source.stop()
            released.set()
            deadline = time.monotonic() + waiting.HANG_SECONDS
            while not answers and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.01)
            self.assertEqual(answers, [False])
            self.assertFalse(source.safe())
            self.assertIsNone(source._indicator)



    def test_sharp_encoder_fits_viewport_without_upscaling_source(self):
        from core import picture_in_picture as pip
        from screen_view_capture import encode_screen_image

        image = QImage(3840, 2160, QImage.Format.Format_RGB32)
        image.fill(0xff5588aa)
        for viewport, expected in (((4000, 2200), (3840, 2160)), ((1500, 1000), (1500, 843))):
            frame = encode_screen_image(image, viewport, 82)
            self.assertEqual((frame.width, frame.height), expected)
            self.assertEqual(pip.frame_dimensions(frame.data, sharp=True), expected)
            self.assertLessEqual(len(frame.data), pip.byte_limit(*expected))


if __name__ == '__main__':
    unittest.main()
