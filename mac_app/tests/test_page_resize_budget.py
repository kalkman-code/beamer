"""Settings page container: in the key loop, flipped, and within a loose live-resize budget."""

import statistics
import time
import unittest

import AppKit

from mac_app.tests.design_offscreen import kvm_bridge_app, offscreen_control_window, settle
from tools.page_switch_benchmark import instructions

CROSSING_STEP_WORK = 380


class PageResizeBudgetTests(unittest.TestCase):
    def test_flipped_page_keeps_its_controls_in_the_key_loop(self):
        # 406d929b7 used NSTableRowView to avoid a Python isFlipped; AppKit then left every page
        # control out of the window's key loop, so Tab never reached a Settings page.
        flipped = kvm_bridge_app.FlippedView
        self.assertFalse(issubclass(flipped, AppKit.NSTableRowView))
        page = flipped.alloc().initWithFrame_(((0, 0), (300, 600)))
        self.assertTrue(page.isFlipped())
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (300, 300)), AppKit.NSWindowStyleMaskTitled, AppKit.NSBackingStoreBuffered, False)
        self.addCleanup(window.close)
        window.setReleasedWhenClosed_(False)
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(((0, 0), (300, 300)))
        fields = []
        for index in range(2):
            field = AppKit.NSTextField.alloc().initWithFrame_(((10, 10 + 40 * index), (100, 24)))
            page.addSubview_(field)
            fields.append(field)
        scroll.setDocumentView_(page)
        window.contentView().addSubview_(scroll)
        window.recalculateKeyViewLoop()
        loop, member = [], window.contentView().nextValidKeyView()
        while member is not None and not any(member is seen for seen in loop) and len(loop) < 50:
            loop.append(member)
            member = member.nextValidKeyView()
        for field in fields:
            self.assertTrue(any(member is field for member in loop), "a page control is outside the key loop")

    def test_flipped_page_answers_is_flipped_without_python(self):
        # AppKit asks every ancestor on each coordinate conversion; a Python answer here ran about
        # 80,000 times in one first visit to Crossing.
        import ctypes
        runtime = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        runtime.objc_getClass.restype, runtime.objc_getClass.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
        runtime.sel_registerName.restype, runtime.sel_registerName.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
        runtime.class_getMethodImplementation.restype = ctypes.c_void_p
        runtime.class_getMethodImplementation.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        selector = runtime.sel_registerName(b"isFlipped")
        native = runtime.class_getMethodImplementation(runtime.objc_getClass(b"NSTextView"), selector)
        page = runtime.class_getMethodImplementation(runtime.objc_getClass(b"FlippedView"), selector)
        self.assertEqual(page, native)

    def test_crossing_live_resize_stays_within_budget(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        control._select_page("crossing")
        window = control.window
        settle(window)
        steps = []
        widths = list(range(760, 1441, 40)) + list(range(1440, 759, -40))
        for index, width in enumerate(widths):
            started, before = time.perf_counter(), instructions()
            window.setFrame_display_(((100000 + index, 100000), (width, 800)), False)
            window.contentView().layoutSubtreeIfNeeded()
            steps.append(((instructions() - before) / 1e6, (time.perf_counter() - started) * 1000))
        self.assertFalse(window.isVisible())
        median = statistics.median(work for work, _ms in steps)
        print(f"Mac Crossing resize: median {median:.1f} million instructions, "
              f"{statistics.median(ms for _work, ms in steps):.1f} ms over {len(steps)} steps", flush=True)
        self.assertLessEqual(median, CROSSING_STEP_WORK * 2)


if __name__ == "__main__":
    unittest.main()
