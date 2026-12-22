"""AX Copy results retain their Python owner without leaking the native Copy reference."""

import ctypes
import gc
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import ApplicationServices as AX
import CoreFoundation as CF
import Quartz
import objc

import macos_compat

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs" / "MEMLEAK-02-11-2026"))
from ax_fixture import OwnedAXServer, SYNTHETIC_HELP

# Reading another process's AX attributes needs Accessibility (TCC) trust for this Python; without it every read
# returns kAXErrorAPIDisabled (-25211). Headless hosts cannot grant that, and automated runs must not query live
# TCC state, so the live-server test only checks AXIsProcessTrusted when explicitly opted in.
AX_TRUSTED = os.environ.get("BEAMER_LIVE_AX_TESTS") == "1" and bool(AX.AXIsProcessTrusted())


class AXMemory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = ctypes.CDLL(None)
        cls.retain = cls.native.CFRetain
        cls.retain.argtypes = [ctypes.c_void_p]
        cls.retain.restype = ctypes.c_void_p
        cls.count = cls.native.CFGetRetainCount
        cls.count.argtypes = [ctypes.c_void_p]
        cls.count.restype = ctypes.c_long

    def test_copy_results_preserve_native_value_types_and_ownership(self):
        element = AX.AXUIElementCreateApplication(123456789)
        point = AX.AXValueCreate(AX.kAXValueCGPointType, Quartz.CGPoint(12, 34))
        size = AX.AXValueCreate(AX.kAXValueCGSizeType, Quartz.CGSize(56, 78))
        copy, create, release = macos_compat._ax_copy_functions()
        for original in (element, point, size):
            with self.subTest(type=type(original).__name__):
                pointer = objc.pyobjc_id(original)
                before = self.count(pointer)

                def copied(_element, _name, output):
                    ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p))[0] = self.retain(pointer)
                    return 0

                with patch.object(macos_compat, "_ax_copy_functions", return_value=(copied, create, release)):
                    for _ in range(1000):
                        with objc.autorelease_pool():
                            error, value = macos_compat.ax_copy_attribute_value(element, "AXSynthetic")
                            self.assertEqual(error, 0)
                            self.assertTrue(CF.CFEqual(original, value))
                            if original is point:
                                self.assertEqual(AX.AXValueGetValue(value, AX.kAXValueCGPointType, None),
                                                 (True, (12, 34)))
                            if original is size:
                                self.assertEqual(AX.AXValueGetValue(value, AX.kAXValueCGSizeType, None),
                                                 (True, (56, 78)))
                            del value
                gc.collect()
                self.assertEqual(self.count(pointer), before)

        for name, expected in (("kCFBooleanFalse", False), ("kCFBooleanTrue", True)):
            pointer = ctypes.c_void_p.in_dll(self.native, name).value

            def copied(_element, _name, output):
                ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p))[0] = self.retain(pointer)
                return 0

            with patch.object(macos_compat, "_ax_copy_functions", return_value=(copied, create, release)):
                error, value = macos_compat.ax_copy_attribute_value(element, "AXSynthetic")
            self.assertEqual(error, 0)
            self.assertIs(value, expected)

    @unittest.skipUnless(AX_TRUSTED, "test environment: this Python has no Accessibility trust "
                                     "(AXIsProcessTrusted() is false), so live AX reads return -25211")
    def test_owned_server_strings_release_copy_reference_after_2000_reads(self):
        directory = Path(os.environ["TMPDIR"])
        with OwnedAXServer(directory) as server:
            element = AX.AXUIElementCreateApplication(server.pid)
            AX.AXUIElementSetMessagingTimeout(element, 1)
            for _ in range(2000):
                with objc.autorelease_pool():
                    error, value = macos_compat.ax_copy_attribute_value(element, "AXHelp")
                    self.assertEqual(error, 0)
                    self.assertEqual(value, SYNTHETIC_HELP)
                    native_string = value.nsstring()
                    # The unicode owner and its cached NSString proxy each own one reference.
                    self.assertEqual(self.count(objc.pyobjc_id(native_string)), 2)
                    del native_string, value

    def test_copy_error_and_absent_value_preserve_error_contract(self):
        copy, create, release = macos_compat._ax_copy_functions()
        for error in (0, -25205):
            with self.subTest(error=error), patch.object(
                    macos_compat, "_ax_copy_functions",
                    return_value=(lambda *_: error, create, release)):
                self.assertEqual(macos_compat.ax_copy_attribute_value(None, "AXSynthetic"), (error, None))


if __name__ == "__main__":
    unittest.main()
