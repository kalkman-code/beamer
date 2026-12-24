"""Synthetic images only: never open a physical capture during qualification."""

import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from core.portal_peek import Frame
from core.tests import waiting


class PortalCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def adapter(self, **kwargs):
        from portal_capture_qt import PortalCapture
        return PortalCapture(safety=lambda: True, **kwargs)

    def test_disabled_never_reads_pixels_and_stop_revokes(self):
        capture = self.adapter(grab=lambda _r: self.fail("disabled capture read pixels"))
        self.assertFalse(capture.available())
        self.assertIsNone(capture.capture((0, 0, 100, 60)))
        capture.set_enabled(True)
        capture.stop()
        self.assertFalse(capture.available())
        self.assertIsNone(capture.capture((0, 0, 100, 60)))

    def test_local_approval_returns_bounded_jpeg(self):
        image = QImage(640, 384, QImage.Format.Format_RGB32)
        image.fill(0xff5588aa)
        capture = self.adapter(grab=lambda region: image)
        self.assertTrue(capture.request_permission())
        frame = capture.capture((0, 0, 640, 384))
        self.assertIsInstance(frame, Frame)
        self.assertEqual((frame.width, frame.height, frame.codec), (160, 96, "jpeg"))
        self.assertLessEqual(len(frame.data), 12288)

    def test_oversize_region_is_rejected_before_grab(self):
        capture = self.adapter(grab=lambda _r: self.fail("invalid crop reached native grab"))
        capture.set_enabled(True)
        for region in ((0, 0, 641, 96), (0, 0, 160, 385), (0, 0, 0, 5), (False, 0, 4, 4)):
            self.assertIsNone(capture.capture(region))

    def test_lock_after_grab_discards_pixels(self):
        from portal_capture_qt import PortalCapture
        safe = [True]
        image = QImage(160, 96, QImage.Format.Format_RGB32)
        def grab(_r):
            safe[0] = False
            return image
        capture = PortalCapture(safety=lambda: safe[0], grab=grab)
        capture.set_enabled(True)
        self.assertIsNone(capture.capture((0, 0, 160, 96)))

    def test_disable_during_grab_discards_pixels(self):
        image = QImage(160, 96, QImage.Format.Format_RGB32)
        def grab(_r):
            capture.set_enabled(False)
            return image
        capture = self.adapter(grab=grab)
        capture.set_enabled(True)
        self.assertIsNone(capture.capture((0, 0, 160, 96)))

    def test_worker_timeout_does_not_capture_late_on_ui_thread(self):
        calls = []
        capture = self.adapter(grab=lambda _r: calls.append(True), timeout=.01)
        capture.set_enabled(True)
        result = []
        thread = threading.Thread(target=lambda: result.append(capture.capture((0, 0, 160, 96))))
        thread.start()
        thread.join(waiting.HANG_SECONDS)
        self.app.processEvents()
        self.assertEqual(result, [None])
        self.assertEqual(calls, [])

    def test_decoder_rejects_declared_mismatch_before_native_decode(self):
        from portal_capture_qt import decode_frame
        image = QImage(8, 6, QImage.Format.Format_RGB32)
        image.fill(0xff446688)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "JPEG")
        data = bytes(buffer.data())
        self.assertIsNone(decode_frame(Frame(data, 160, 96, "jpeg")))
        decoded = decode_frame(Frame(data, 8, 6, "jpeg"))
        self.assertEqual((decoded.width(), decoded.height()), (8, 6))
        self.assertIsNone(decode_frame(Frame(b"not an image", 8, 6, "jpeg")))

    def test_physical_crop_maps_into_one_high_dpi_screen(self):
        from PySide6.QtCore import QRect
        class Screen:
            calls = []
            def geometry(self): return QRect(1920, 0, 1280, 720)
            def devicePixelRatio(self): return 1.5
            def name(self): return "DP-1"
            def grabWindow(self, *args):
                self.calls.append(args)
                return self
            def toImage(self): return "synthetic image"
        screen = Screen()
        capture = self.adapter(grab=lambda _r: None)
        with patch("portal_capture_qt.QGuiApplication.screens", return_value=[screen]), patch(
                "portal_capture_qt.physical_displays", return_value=[("DP-1", "edid:physical", (1920, 0, 1920, 1080))]):
            self.assertEqual(capture._screen_grab((3300, 300, 480, 300)), "synthetic image")
        self.assertEqual(screen.calls, [(0, 920, 200, 320, 200)])

    def test_virtual_or_ambiguous_screen_never_reaches_native_grab(self):
        from PySide6.QtCore import QRect
        class Screen:
            def name(self): return "VIRTUAL-1"
            def geometry(self): return QRect(0, 0, 1920, 1080)
            def devicePixelRatio(self): return 1
            def grabWindow(self, *args): self.fail("virtual screen capture")
        screen = Screen()
        screen.fail = self.fail
        capture = self.adapter(grab=lambda _r: None)
        with patch("portal_capture_qt.QGuiApplication.screens", return_value=[screen]), patch(
                "portal_capture_qt.physical_displays", return_value=[]):
            self.assertIsNone(capture._screen_grab((0, 0, 160, 96)))
        with patch("portal_capture_qt.QGuiApplication.screens", return_value=[screen, screen]), patch(
                "portal_capture_qt.physical_displays", return_value=[("VIRTUAL-1", "edid:real", (0, 0, 1920, 1080))]):
            self.assertIsNone(capture._screen_grab((0, 0, 160, 96)))

    def test_retained_screen_identity_cannot_follow_replaced_output(self):
        from PySide6.QtCore import QRect
        class Screen:
            calls = 0
            def name(self): return "DP-1"
            def geometry(self): return QRect(0, 0, 1920, 1080)
            def devicePixelRatio(self): return 1
            def grabWindow(self, *args): self.calls += 1; return self
            def toImage(self): return "synthetic"
        screen = Screen()
        capture = self.adapter(grab=lambda _r: None)
        with patch("portal_capture_qt.QGuiApplication.screens", return_value=[screen]), patch(
                "portal_capture_qt.physical_displays", return_value=[("DP-1", "edid:original", (0, 0, 1920, 1080))]):
            self.assertEqual(capture._screen_grab((0, 0, 160, 96)), "synthetic")
        with patch("portal_capture_qt.QGuiApplication.screens", return_value=[screen]), patch(
                "portal_capture_qt.physical_displays", return_value=[("DP-1", "edid:replacement", (0, 0, 1920, 1080))]):
            self.assertIsNone(capture._screen_grab((0, 0, 160, 96)))
        self.assertEqual(screen.calls, 1)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux safety observer")
    def test_linux_safety_check_never_polls_session_from_gui_tick(self):
        from portal_capture_qt import PortalCapture
        observed = threading.Event()
        threads = []
        def safety():
            threads.append(threading.get_ident())
            observed.set()
            return True
        with patch("portal_capture_qt.desktop_safe", safety):
            capture = PortalCapture(grab=lambda _r: None)
            capture.set_enabled(True)
            self.assertTrue(waiting.happened(observed))
            for _ in range(5):
                capture.safe()
            capture.stop()
        self.assertTrue(threads)
        self.assertNotIn(threading.get_ident(), threads)


class LocalSessionLaunchCountTests(unittest.TestCase):
    def setUp(self):
        import portal_capture_qt
        self.module, self.clock, self.locked = portal_capture_qt, [100.0], False
        desktop = SimpleNamespace(refresh_lock_state=lambda: self.locked)
        for active in (
                patch.dict(sys.modules, {"desktop_x11": desktop}),
                patch.object(portal_capture_qt.sys, "platform", "linux"),
                patch.object(portal_capture_qt, "_local_session", (False, float("-inf"))),
                patch.object(portal_capture_qt.time, "monotonic", side_effect=lambda: self.clock[0])):
            active.start()
            self.addCleanup(active.stop)

    def run_for_a_minute(self, expected, **reply):
        with patch.object(self.module.subprocess, "run", **reply) as run:
            for _ in range(6000):
                self.clock[0] += .01
                self.assertIs(self.module.desktop_safe(), expected)
        self.assertLessEqual(run.call_count, 62)

    def test_a_minute_of_screen_view_ticks_does_not_start_loginctl_per_tick(self):
        self.run_for_a_minute(True, return_value=SimpleNamespace(returncode=0, stdout="Active=yes\nRemote=no\n"))

    def test_a_failing_loginctl_is_not_started_per_tick(self):
        self.run_for_a_minute(False, side_effect=subprocess.TimeoutExpired("loginctl", .3))

    def test_a_lock_or_unknown_state_invalidates_the_previous_session_check(self):
        for locked in (True, None):
            with self.subTest(locked=locked):
                self.clock[0] += 2
                reply = SimpleNamespace(returncode=0, stdout="Active=yes\nRemote=no\n")
                with patch.object(self.module.subprocess, "run", return_value=reply) as run:
                    self.assertTrue(self.module.desktop_safe())
                    self.locked = locked
                    self.assertFalse(self.module.desktop_safe())
                    self.locked = False
                    reply.stdout = "Active=no\nRemote=no\n"
                    self.assertFalse(self.module.desktop_safe())
                    self.assertEqual(run.call_count, 2)

    def test_a_lock_is_seen_at_once_and_a_switched_session_within_a_second(self):
        reply = SimpleNamespace(returncode=0, stdout="Active=yes\nRemote=no\n")
        with patch.object(self.module.subprocess, "run", return_value=reply):
            self.assertTrue(self.module.desktop_safe())
            self.locked = True
            self.assertFalse(self.module.desktop_safe())
            self.locked = False
            reply.stdout = "Active=no\nRemote=no\n"
            self.clock[0] += self.module.LOCAL_SESSION_SECONDS
            self.assertFalse(self.module.desktop_safe())


if __name__ == "__main__":
    unittest.main()
