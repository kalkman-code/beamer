"""Synthetic native image codecs must release data and dictionary lookup keys."""

import gc
import sys
import tracemalloc
import unittest

import AppKit
import Foundation
import Quartz
import objc

AppKit.NSApplication.sharedApplication().setActivationPolicy_(
    AppKit.NSApplicationActivationPolicyProhibited)

import app_beam_capture
import macos_compat
import portal_capture_mac
from test_clipboard_mac import tiny_png


class CaptureMemory(unittest.TestCase):
    def test_native_image_codecs_release_data_and_option_lookups(self):
        with objc.autorelease_pool():
            raw = tiny_png()
            data = Foundation.NSData.dataWithBytes_length_(raw, len(raw))
            rep = AppKit.NSBitmapImageRep.imageRepWithData_(data)
            image = rep.CGImage()
            self.assertEqual((Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)), (2, 2))
            del data, rep
        beam = app_beam_capture._MacWindows.__new__(app_beam_capture._MacWindows)
        portal = portal_capture_mac._ScreenCaptureKit.__new__(portal_capture_mac._ScreenCaptureKit)
        for encoder in (beam, portal):
            encoder.q, encoder.foundation = Quartz, Foundation

        def encode_beam():
            encoded = beam._encode_window(image, 160, 96)
            self.assertIsInstance(encoded, bytes)
            self.assertTrue(encoded.startswith(b"\xff\xd8"))

        def encode_portal():
            frame = portal._encode(image)
            self.assertIsNotNone(frame)
            self.assertEqual((frame.width, frame.height, frame.codec), (2, 2, "jpeg"))
            self.assertIsInstance(frame.data, bytes)
            self.assertTrue(frame.data.startswith(b"\xff\xd8"))

        with objc.autorelease_pool():
            frame = portal._encode(image)

        def decode_portal():
            decoded = portal_capture_mac._decode_image(frame)
            self.assertIsNotNone(decoded)
            self.assertEqual((Quartz.CGImageGetWidth(decoded), Quartz.CGImageGetHeight(decoded)), (2, 2))

        sources = {app_beam_capture.__file__, portal_capture_mac.__file__, macos_compat.__file__}
        for name, operation in (("app window encoder", encode_beam),
                                ("portal encoder", encode_portal),
                                ("portal decoder", decode_portal)):
            with self.subTest(codec=name):
                for _ in range(30):
                    with objc.autorelease_pool():
                        operation()
                sys._clear_type_cache()
                gc.collect()
                tracemalloc.start()
                try:
                    before = tracemalloc.take_snapshot()
                    for _ in range(1000):
                        with objc.autorelease_pool():
                            operation()
                    sys._clear_type_cache()
                    gc.collect()
                    after = tracemalloc.take_snapshot()
                    retained = sum(stat.size_diff for stat in after.compare_to(before, "filename")
                                   if stat.traceback[0].filename in sources)
                    self.assertLess(retained, 8192, f"{name} retains {retained} bytes")
                finally:
                    tracemalloc.stop()


if __name__ == "__main__":
    unittest.main()
