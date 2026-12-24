import importlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import tcc_guard  # noqa: F401
import automation_guard  # noqa: F401
import old_macos

old_macos.install()

import AppKit  # noqa: E402
import Quartz  # noqa: E402
import test_window_geometry  # noqa: E402
import app_beam_capture  # noqa: E402
import effects_overlay  # noqa: E402
import frame_clock  # noqa: E402
import macos_compat  # noqa: E402
import macos_names  # noqa: E402
import pages  # noqa: E402
import portal_capture_mac  # noqa: E402
import presenter_lens_mac  # noqa: E402
import screen_view_capture  # noqa: E402


class OldMacStartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def test_every_mac_module_loads(self):
        for path in macos_names.python_sources():
            if path.parent.name != "mac_app" or path.name in ("kvm_bridge_app.py", "node_entry.py"):
                continue
            with self.subTest(path.stem):
                importlib.import_module(path.stem)

    def test_the_main_window_opens_every_page(self):
        window = test_window_geometry.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        for key in pages.KEYS:
            with self.subTest(key):
                window._select_page(key)
                self.assertGreater(window.pages[key].documentView().frame().size.height, 0)
        self.assertEqual(window.page_titles["overview"].view.accessibilityRole(), "AXHeading")
        self.assertIn("NSAccessibilityHeadingRole", old_macos.asked)

    def test_reading_the_heading_name_directly_fails_here_as_it_did_on_ventura(self):
        with tempfile.TemporaryDirectory(dir=old_macos.ROOT / "mac_app") as folder:
            path = Path(folder) / "direct.py"
            path.write_text("import AppKit as kit\nROLE = kit.NSAccessibilityHeadingRole\n", encoding="utf-8")
            code = compile(old_macos.removed(path), str(path), "exec")
            with self.assertRaisesRegex(AttributeError, "NSAccessibilityHeadingRole is not on macOS 13.0"):
                exec(code, dict(old_macos.HELPERS))

    def test_the_version_is_the_oldest_supported(self):
        self.assertEqual(macos_compat.macos_version(), old_macos.FLOOR)

    def test_frame_clock_falls_back_to_a_timer(self):
        fired = []
        clock = frame_clock.FrameClock(None, lambda: fired.append(1))
        clock.start()
        self.addCleanup(clock.stop)
        self.assertTrue(clock.source.isKindOfClass_(AppKit.NSTimer))
        limit = AppKit.NSDate.dateWithTimeIntervalSinceNow_(5)
        while not fired and limit.timeIntervalSinceNow() > 0:
            AppKit.NSRunLoop.mainRunLoop().runMode_beforeDate_(
                AppKit.NSDefaultRunLoopMode, AppKit.NSDate.dateWithTimeIntervalSinceNow_(.02))
        self.assertTrue(fired)

    def test_a_conic_gradient_still_paints(self):
        space = Quartz.CGColorSpaceCreateDeviceRGB()
        context = Quartz.CGBitmapContextCreate(None, 32, 32, 8, 128, space, Quartz.kCGImageAlphaPremultipliedLast)
        paint = SimpleNamespace(kind="conic", geometry=(0.0, 16.0, 16.0),
                                stops=[(0.0, (1.0, 0.0, 0.0, 1.0)), (1.0, (0.0, 0.0, 1.0, 1.0))])
        with mock.patch.object(effects_overlay, "_conic_wedges", wraps=effects_overlay._conic_wedges) as wedges:
            effects_overlay._draw_gradient(Quartz, context, paint, space, {})
        wedges.assert_called_once()
        image = Quartz.CGBitmapContextCreateImage(context)
        pixels = bytes(Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(image)))
        self.assertGreater(sum(1 for value in pixels[3::4] if value), 900)

    def test_screen_pictures_are_unavailable_without_asking_for_permission(self):
        for kind in (portal_capture_mac._ScreenCaptureKit, app_beam_capture._MacWindows, presenter_lens_mac._LensCapture):
            native = kind.__new__(kind)
            native.sc = importlib.import_module("ScreenCaptureKit")
            native.q = SimpleNamespace(CGPreflightScreenCaptureAccess=mock.Mock(return_value=True))
            with self.subTest(kind.__name__):
                self.assertFalse(native.available())
                native.q.CGPreflightScreenCaptureAccess.assert_not_called()
        capture = screen_view_capture.ScreenViewCapture.__new__(screen_view_capture.ScreenViewCapture)
        self.assertFalse(capture.available())

    def test_app_beam_lists_and_captures_nothing(self):
        native = app_beam_capture._MacWindows.__new__(app_beam_capture._MacWindows)
        native.safe = lambda: True
        native.sc = importlib.import_module("ScreenCaptureKit")
        self.assertEqual(native.windows(), [])
        self.assertIsNone(native.capture("12:34", "balanced"))
        native._content = lambda: SimpleNamespace(
            windows=lambda: self.fail("A window was chosen without a way to capture it"))
        self.assertIsNone(native.capture("12:34", "balanced"))


if __name__ == "__main__":
    unittest.main()
