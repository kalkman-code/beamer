import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import AppKit

from core.local_control import DesktopBackend
from kvm_bridge_app import ControlWindow, grab_window_png


class LocalCaptureTests(unittest.TestCase):
    def test_dev_capture_returns_a_native_size_png(self):
        AppKit.NSApplication.sharedApplication()
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (213, 137)), AppKit.NSWindowStyleMaskTitled, AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        self.addCleanup(window.close)
        view = window.contentView()
        label = AppKit.NSTextField.labelWithString_("Synthetic Beamer test window")
        view.addSubview_(label)
        window_for_capture = SimpleNamespace(contentView=window.contentView,
            backingScaleFactor=window.backingScaleFactor, isVisible=lambda: True,
            isMiniaturized=lambda: False)
        with patch.dict(os.environ, BEAMER_DEV_SELF_CAPTURE="1"), tempfile.TemporaryDirectory() as folder:
            backend = DesktopBackend(None, None, capture_window=lambda: grab_window_png(window_for_capture))
            response = ControlWindow.shell_request(SimpleNamespace(research_control=backend),
                dict(version=1, op="control", command="capture_window", directory=folder, path="window.png"))
            self.assertTrue(response["ok"], response)
            self.assertEqual(response["device_pixel_ratio"], window.backingScaleFactor())
            logical = [round(window.frame().size.width), round(window.frame().size.height)]
            self.assertEqual(response["logical_size"], logical)
            expected = [round(size * window.backingScaleFactor()) for size in logical]
            image = AppKit.NSBitmapImageRep.imageRepWithContentsOfFile_(str(Path(folder) / "window.png"))
            self.assertIsNotNone(image)
            self.assertEqual([image.pixelsWide(), image.pixelsHigh()], expected)
            self.assertEqual(response["pixel_size"], expected)
