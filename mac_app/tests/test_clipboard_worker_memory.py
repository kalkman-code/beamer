"""Native clipboard temporaries must release between queued jobs."""

from collections import deque
import threading
import unittest
from unittest import mock

import AppKit
import objc

AppKit.NSApplication.sharedApplication().setActivationPolicy_(
    AppKit.NSApplicationActivationPolicyProhibited)

import bridge
from test_clipboard_mac import tiny_png


class ClipboardWorkerMemory(unittest.TestCase):
    def test_native_image_releases_before_the_next_queued_job(self):
        controller = bridge.KVMController.__new__(bridge.KVMController)
        controller._clip_lock = threading.Lock()
        controller._pasteboard_busy = True
        controller.logger = mock.Mock()
        retired = []
        observed = []
        png = tiny_png()

        def make_image():
            data = AppKit.NSData.dataWithBytes_length_(png, len(png))
            rep = AppKit.NSBitmapImageRep.imageRepWithData_(data)
            self.assertEqual((rep.pixelsWide(), rep.pixelsHigh()), (2, 2))
            retired.append(objc.WeakRef(rep))

        def check_released():
            self.assertTrue(controller._pasteboard_busy)
            self.assertIsNone(retired[0]())
            observed.append(True)

        controller._pasteboard_jobs = deque((make_image, check_released))
        controller._pasteboard_worker()
        controller.logger.exception.assert_not_called()
        self.assertEqual(observed, [True])
        self.assertFalse(controller._pasteboard_busy)
        self.assertFalse(controller._pasteboard_jobs)


if __name__ == "__main__":
    unittest.main()
