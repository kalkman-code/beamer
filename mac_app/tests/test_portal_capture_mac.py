"""Route to the authorised Mac runner, one module per process; synthetic native seam."""

import sys
import unittest
import threading
from types import SimpleNamespace
from pathlib import Path
from core.tests import waiting

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class PortalCaptureMacTests(unittest.TestCase):
    def native(self):
        class Native:
            permission = True
            safe_now = True
            asked = 0
            captures = 0
            def available(self): return self.permission
            def safe(self): return self.safe_now
            def request_permission(self): self.asked += 1; return self.permission
            def capture(self, _region): self.captures += 1; return None
            def stop(self): pass
        return Native()

    def test_off_restore_and_runtime_checks_never_prompt_or_capture(self):
        from portal_capture_mac import PortalCapture
        native = self.native()
        capture = PortalCapture(native=native)
        self.assertFalse(capture.available())
        self.assertIsNone(capture.capture((0, 0, 160, 96)))
        capture.set_enabled(True)
        self.assertTrue(capture.available())
        self.assertEqual((native.asked, native.captures), (0, 0))
        capture.stop()
        self.assertFalse(capture.available())

    def test_unsafe_desktop_and_oversize_crop_never_capture(self):
        from portal_capture_mac import PortalCapture
        native = self.native()
        capture = PortalCapture(native=native)
        self.assertTrue(capture.request_permission())
        self.assertIsNone(capture.capture((0, 0, 641, 96)))
        native.safe_now = False
        self.assertIsNone(capture.capture((0, 0, 160, 96)))
        self.assertEqual(native.captures, 0)

    def test_disable_before_async_content_arrives_never_starts_screenshot(self):
        from portal_capture_mac import _ScreenCaptureKit
        callback, requested, result = [], threading.Event(), []
        def content(_desktop, _windows, done):
            callback.append(done)
            requested.set()
        native = _ScreenCaptureKit.__new__(_ScreenCaptureKit)
        native.sc = SimpleNamespace(
            SCShareableContent=SimpleNamespace(
                getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_=content))
        native.q = object()
        native._cancel = threading.Event()
        worker = threading.Thread(target=lambda: result.append(native.capture((0, 0, 160, 96))))
        worker.start()
        self.assertTrue(waiting.happened(requested))
        native.set_enabled(False)
        class Content:
            def displays(self):
                raise AssertionError("revoked callback reached native display enumeration")
        callback[0](Content(), None)
        worker.join(waiting.HANG_SECONDS)
        self.assertEqual(result, [None])

    def native_session(self):
        import os
        from portal_capture_mac import _ScreenCaptureKit
        current = {"kCGSSessionOnConsoleKey": True, "kCGSessionLoginDoneKey": True,
                   "kCGSSessionUserIDKey": os.getuid(), "CGSSessionScreenIsLocked": False}
        native = _ScreenCaptureKit.__new__(_ScreenCaptureKit)
        native.q = SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: current)
        native._cancel = threading.Event()
        native._locked = native._sleeping = native._inactive = False
        native._recover_pending = set()
        return native, current

    def test_screen_wake_does_not_unlock_a_locked_session(self):
        native, current = self.native_session()
        native._session_event("locked")
        native._session_event("sleep")
        native._session_event("wake")
        self.assertFalse(native.safe())
        current["CGSSessionScreenIsLocked"] = True
        native._session_event("unlocked")
        self.assertFalse(native.safe())
        current["CGSSessionScreenIsLocked"] = False
        native._session_event("unlocked")
        self.assertTrue(native.safe())

    def test_wake_and_session_activation_recover_independently_only_when_current(self):
        native, current = self.native_session()
        native._session_event("sleep")
        native._session_event("inactive")
        self.assertFalse(native.safe())
        native._session_event("wake")
        self.assertFalse(native.safe())
        current["kCGSSessionOnConsoleKey"] = False
        native._session_event("active")
        self.assertFalse(native.safe())
        current["kCGSSessionOnConsoleKey"] = True
        native._session_event("active")
        self.assertTrue(native.safe())

    def test_wake_observed_while_locked_recovers_after_later_unlock(self):
        native, current = self.native_session()
        current["CGSSessionScreenIsLocked"] = True
        native._session_event("locked")
        native._session_event("sleep")
        native._session_event("wake")
        self.assertFalse(native.safe())
        current["CGSSessionScreenIsLocked"] = False
        native._session_event("unlocked")
        self.assertTrue(native.safe())


if __name__ == "__main__":
    unittest.main()
