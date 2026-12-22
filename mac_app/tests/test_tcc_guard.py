"""Prove the Mac TCC guard blocks unmocked privacy APIs and names the offending test."""

import ctypes
import subprocess
import sys
import unittest
from unittest import mock

if __package__:
    tcc_guard = sys.modules[__package__].tcc_guard
    automation_guard = sys.modules[__package__].automation_guard
else:
    import tcc_guard
    import automation_guard


class _InertLibrary(ctypes.CDLL):
    def __init__(self):
        self.sentinel = mock.Mock(return_value=0)
        self._FuncPtr = mock.Mock(return_value=self.sentinel)


class TCCGuardTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(tcc_guard.installed())
        self.assertTrue(automation_guard.installed())
        tcc_guard.assert_no_requests()

    def tearDown(self):
        tcc_guard.assert_no_requests()

    def assert_trips(self, expected_api, call):
        before = len(tcc_guard.attempts())
        with self.assertRaises(AssertionError) as caught:
            call()
        message = str(caught.exception)
        self.assertIn(expected_api, message)
        self.assertIn(self.id(), message)
        self.assertEqual(len(tcc_guard.attempts()), before + 1)
        tcc_guard.clear_attempts()

    def test_accessibility_entry_points_trip(self):
        import ApplicationServices

        self.assert_trips(
            "ApplicationServices.AXIsProcessTrustedWithOptions(prompt=True)",
            lambda: ApplicationServices.AXIsProcessTrustedWithOptions(
                {ApplicationServices.kAXTrustedCheckOptionPrompt: True}
            ),
        )
        self.assert_trips(
            "ApplicationServices.AXIsProcessTrustedWithOptions(prompt=False)",
            lambda: ApplicationServices.AXIsProcessTrustedWithOptions(
                {ApplicationServices.kAXTrustedCheckOptionPrompt: False}
            ),
        )
        self.assert_trips(
            "ApplicationServices.AXIsProcessTrusted",
            lambda: ApplicationServices.AXIsProcessTrusted(),
        )

    def test_quartz_screen_and_input_entry_points_trip(self):
        import Quartz

        for name, args in (
            ("CGRequestScreenCaptureAccess", ()),
            ("CGPreflightScreenCaptureAccess", ()),
            ("CGRequestListenEventAccess", ()),
            ("CGPreflightListenEventAccess", ()),
            ("CGRequestPostEventAccess", ()),
            ("CGPreflightPostEventAccess", ()),
            ("CGEventTapCreate", (0, 0, 0, 0, None, None)),
            ("CGWindowListCopyWindowInfo", (0, 0)),
        ):
            with self.subTest(symbol=name):
                fn = getattr(Quartz, name)
                self.assert_trips(f"Quartz.{name}", lambda fn=fn, args=args: fn(*args))

    def test_ctypes_iohid_and_tcc_symbols_trip_without_calling_real_library(self):
        lib = _InertLibrary()
        for symbol in (
            "IOHIDRequestAccess",
            "IOHIDCheckAccess",
            "CGRequestScreenCaptureAccess",
            "CGPreflightScreenCaptureAccess",
            "CGRequestListenEventAccess",
            "CGPreflightListenEventAccess",
            "AXIsProcessTrusted",
        ):
            with self.subTest(symbol=symbol):
                fn = lib[symbol]
                self.assert_trips(f"ctypes.{symbol}", lambda fn=fn: fn(1))
        lib._FuncPtr.assert_not_called()
        # Unrelated ctypes lookups still resolve normally.
        self.assertIs(lib["UnrelatedSymbol"], lib.sentinel)
        lib._FuncPtr.assert_called_once_with(("UnrelatedSymbol", lib))

    def test_avcapture_request_access_trips(self):
        import types
        try:
            import AVFoundation
        except ImportError:
            fake_device = mock.Mock()
            AVFoundation = types.ModuleType("AVFoundation")
            AVFoundation.AVCaptureDevice = fake_device
            tcc_guard._patch_module("AVFoundation", AVFoundation)

        self.assert_trips(
            "AVFoundation.AVCaptureDevice.requestAccessForMediaType_completionHandler_",
            lambda: AVFoundation.AVCaptureDevice.requestAccessForMediaType_completionHandler_("soun", None),
        )
        self.assert_trips(
            "AVFoundation.AVCaptureDevice.authorizationStatusForMediaType_",
            lambda: AVFoundation.AVCaptureDevice.authorizationStatusForMediaType_("soun"),
        )

    def test_screencapturekit_shareable_content_trips(self):
        import ScreenCaptureKit

        self.assert_trips(
            "ScreenCaptureKit.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_",
            lambda: ScreenCaptureKit.SCShareableContent
            .getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(True, True, None),
        )

    def test_nsapplescript_and_osascript_subprocess_trip(self):
        import Foundation

        self.assert_trips(
            "Foundation.NSAppleScript.alloc",
            lambda: Foundation.NSAppleScript.alloc(),
        )
        self.assert_trips(
            "subprocess.osascript",
            lambda: subprocess.run(["/usr/bin/osascript", "-e", "return 1"], check=False),
        )
        self.assert_trips(
            "subprocess.tccutil",
            lambda: subprocess.run(["/usr/bin/tccutil", "reset", "Accessibility", "uk.co.kalkman.beamer"], check=False),
        )

    def test_mock_patch_overrides_guard_and_restores_it(self):
        import Quartz

        with mock.patch.object(Quartz, "CGPreflightScreenCaptureAccess", return_value=True):
            self.assertTrue(Quartz.CGPreflightScreenCaptureAccess())
        tcc_guard.assert_no_requests()
        self.assert_trips(
            "Quartz.CGPreflightScreenCaptureAccess",
            lambda: Quartz.CGPreflightScreenCaptureAccess(),
        )


if __name__ == "__main__":
    unittest.main()
