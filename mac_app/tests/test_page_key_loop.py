"""Page changes retain safe forward and backward keyboard navigation."""
import unittest
import time

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, settle


class PageKeyLoopTests(unittest.TestCase):
    def test_page_switch_keeps_focus_safe_and_tab_stays_on_visible_controls(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        window = control.window
        self.addCleanup(window.close)
        self.addCleanup(control.appearance_watch.stop)
        self.addCleanup(control.previews.stop)
        times = []
        for page in ("features", "design", "computers", "crossing"):
            control._select_page(page)
            settle(window)
            window.makeFirstResponder_(window)
            began = time.perf_counter()
            window.selectNextKeyView_(None)
            times.append((time.perf_counter() - began) * 1000)
            self.assertEqual(window.firstResponder(), control.sidebar.rows[page][1])
            window.selectNextKeyView_(None)
            responder = window.firstResponder()
            if hasattr(responder, "isFieldEditor") and responder.isFieldEditor():
                responder = responder.delegate()
            if isinstance(responder, AppKit.NSView):
                self.assertEqual(responder.window(), window)
                self.assertFalse(responder.isHiddenOrHasHiddenAncestor())
            window.selectPreviousKeyView_(None)
            self.assertEqual(window.firstResponder(), control.sidebar.rows[page][1])
            self.assertFalse(window.isVisible())
        print({"first_tab_ms": times}, flush=True)


if __name__ == "__main__":
    unittest.main()
