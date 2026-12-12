"""Synthetic capture contracts only; no NSApplication or physical pixels."""
import os
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

from presenter_lens_mac import _LensCapture


class LensCaptureTests(unittest.TestCase):
    def test_capture_excludes_this_process_and_is_bounded_without_requesting_permission(self):
        capture = _LensCapture.__new__(_LensCapture)
        capture._cancel = threading.Event()
        capture.safe = lambda: True
        capture.available = lambda: True
        own, other = NS(processID=lambda: os.getpid()), NS(processID=lambda: os.getpid() + 1)
        display = NS(displayID=lambda: 1)
        content = NS(displays=lambda: [display], applications=lambda: [own, other])
        config, filters = Mock(), Mock()
        complete = lambda _filter, _config, done: done('synthetic-image', None)
        capture.sc = NS(SCContentFilter=filters,
            SCStreamConfiguration=NS(alloc=lambda: NS(init=lambda: config)),
            SCScreenshotManager=NS(captureImageWithFilter_configuration_completionHandler_=complete),
            SCShareableContent=NS(getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_=
                                  lambda a, b, done: done(content, None)))
        capture.q = NS(CGDisplayIsActive=lambda _: True, CGDisplayIsOnline=lambda _: True,
            CGDisplayIsAsleep=lambda _: False, CGDisplayVendorNumber=lambda _: 1,
            CGDisplayModelNumber=lambda _: 1,
            CGDisplayBounds=lambda _: NS(origin=NS(x=0, y=0), size=NS(width=1000, height=800)))
        capture._encode = Mock(return_value='encoded-frame')
        self.assertEqual(capture.capture((452, 352, 96, 96)), 'encoded-frame')
        filters.alloc().initWithDisplay_excludingApplications_exceptingWindows_.assert_called_once_with(
            display, [own], [])
        config.setSourceRect_.assert_called_once_with(((452, 352), (96, 96)))
        config.setShowsCursor_.assert_called_once_with(False)

    def test_missing_exclusion_inventory_fails_closed(self):
        capture = _LensCapture.__new__(_LensCapture)
        capture._cancel = threading.Event()
        capture.safe = lambda: True
        capture.available = lambda: True
        capture.q = Mock()
        content = NS(applications=lambda: [], displays=Mock())
        screenshot = Mock()
        capture.sc = NS(SCScreenshotManager=NS(captureImageWithFilter_configuration_completionHandler_=screenshot),
            SCShareableContent=NS(getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_=
                                  lambda a, b, done: done(content, None)))
        self.assertIsNone(capture.capture((0, 0, 96, 96)))
        screenshot.assert_not_called()


if __name__ == '__main__': unittest.main()
