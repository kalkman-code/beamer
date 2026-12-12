"""Face, measurement and launch pre-warm caches added for Mac page-switch performance (09-12-2026)."""
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit
from Foundation import NSDate, NSRunLoop

AppKit.NSApplication.sharedApplication()

import theme
import widgets


class FaceCacheTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(theme.set_ui_font, theme.ui_font_choice())

    def test_same_face_is_returned_and_matches_a_fresh_lookup(self):
        first = theme.font(13, 600)
        self.assertIs(theme.font(13, 600), first)
        theme._clear_font_cache()
        fresh = theme.font(13, 600)
        self.assertEqual(fresh.fontName(), first.fontName())
        self.assertEqual(fresh.pointSize(), first.pointSize())
        self.assertIs(theme.mono_font(12), theme.mono_font(12))
        self.assertIsNot(theme.font(13, 400), first)

    def test_a_font_switch_gets_the_new_family(self):
        theme.set_ui_font("default")
        before = theme.font(15)
        theme._font_cache[("sans", theme.sans(), 15, 400)] = before
        theme.set_ui_font("readable")
        after = theme.font(15)
        if theme.sans() != "SF Pro Text":
            self.assertNotEqual(after.familyName(), before.familyName())
        self.assertTrue(all(key[1] == theme.sans() for key in theme._font_cache if key[0] == "sans"))


class MeasurementCacheTests(unittest.TestCase):
    def test_measured_size_matches_the_attributed_string(self):
        for text, size, weight, options in (("Edges and shortcut", 13, 600, {}),
                                            ("Português (Brasil)", 12, 400, {"wrap": True}),
                                            ("Replay preview", 13, 600, {"align": AppKit.NSTextAlignmentCenter}),
                                            ("Desktop 16", 11, 400, {"mono": True})):
            expected = widgets.attributed(text, size, weight, "ink_3", **options).size()
            width, height = widgets.text_size(text, size, weight, **options)
            self.assertEqual((width, height), (expected.width, expected.height))
            self.assertEqual(widgets.text_width(text, size, weight, **options), expected.width)

    def test_paragraph_styles_are_shared_and_immutable(self):
        first = widgets.attributed("One", 13).attribute_atIndex_effectiveRange_(
            AppKit.NSParagraphStyleAttributeName, 0, None)[0]
        second = widgets.attributed("Two", 13).attribute_atIndex_effectiveRange_(
            AppKit.NSParagraphStyleAttributeName, 0, None)[0]
        self.assertIs(first, second)
        self.assertFalse(first.isKindOfClass_(AppKit.NSMutableParagraphStyle))
        wrapped = widgets.attributed("Three", 13, wrap=True).attribute_atIndex_effectiveRange_(
            AppKit.NSParagraphStyleAttributeName, 0, None)[0]
        self.assertEqual(wrapped.lineBreakMode(), AppKit.NSLineBreakByWordWrapping)
        self.assertEqual(first.lineBreakMode(), AppKit.NSLineBreakByTruncatingTail)


def drain(seconds):
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))


class LaunchPrewarmTests(unittest.TestCase):
    def control(self, stack):
        from mac_app.tests.test_window_geometry import offscreen_control_window
        control = offscreen_control_window(paired=True, cleanup=stack.callback, preload=False)
        stack.callback(control.appearance_watch.stop)
        stack.callback(control.window.close)
        self.assertFalse(control.window.isVisible())
        self.assertNotIn("crossing", control.pages)
        return control

    def test_hidden_window_builds_crossing_in_slices(self):
        import kvm_bridge_app
        with ExitStack() as stack:
            control = self.control(stack)
            control.prewarm_page(kvm_bridge_app.WARM_FIRST[0], delay=0)
            deadline = NSDate.dateWithTimeIntervalSinceNow_(30)
            while "crossing" not in control.pages and NSDate.date().compare_(deadline) < 0:
                drain(.01)
            self.assertIn("crossing", control.pages)
            self.assertIsNone(control._prewarm_timer)
            self.assertNotIn("crossing", control._mounted_pages)
            self.assertFalse(control._page_warming)
            # The page is still mounted and shown by an ordinary visit.
            control._select_page("crossing")
            self.assertEqual(control.page, "crossing")
            self.assertFalse(control.pages["crossing"].isHidden())

    def test_window_warming_takes_over_the_same_build(self):
        with ExitStack() as stack:
            control = self.control(stack)
            control.prewarm_page("crossing", delay=0)
            while not control._page_steps.get("crossing"):
                drain(.002)
            started = control._page_steps["crossing"]
            control._start_page_warming()
            drain(.05)
            self.assertIsNone(control._prewarm_timer)
            if "crossing" not in control.pages:
                self.assertIs(control._page_steps.get("crossing"), started)

    def test_unknown_or_built_pages_are_not_scheduled(self):
        with ExitStack() as stack:
            control = self.control(stack)
            control.prewarm_page("no-such-page", delay=0)
            self.assertIsNone(control._prewarm_timer)
            control._ensure_page("app")
            control.prewarm_page("app", delay=0)
            self.assertIsNone(control._prewarm_timer)


if __name__ == "__main__":
    unittest.main()
