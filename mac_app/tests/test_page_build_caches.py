"""Face, measurement and launch pre-warm caches added for Mac page-switch performance (09-12-2026)."""
import gc
import sys
import threading
import unittest
from unittest import mock
import weakref
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit
import objc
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


def _dispose_control(control):
    with objc.autorelease_pool():
        control.dispose()
    gc.collect()


class LaunchPrewarmTests(unittest.TestCase):
    def control(self, stack):
        from mac_app.tests.test_window_geometry import offscreen_control_window
        control = offscreen_control_window(paired=True, cleanup=stack.callback, preload=False)
        stack.callback(_dispose_control, control)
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
            self.assertNotIn("crossing", control._visited_pages)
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

    def test_window_will_close_invalidates_prewarm_timer(self):
        with ExitStack() as stack:
            control = self.control(stack)
            control.prewarm_page("crossing", delay=60)
            timer = control._prewarm_timer
            self.assertIsNotNone(timer)
            self.assertTrue(timer.isValid())
            control.windowWillClose_(None)
            self.assertIsNone(control._prewarm_timer)
            self.assertFalse(timer.isValid())


class ControlWindowReclamationTests(unittest.TestCase):
    def test_appearance_watch_stop_clears_callback_and_allows_reclamation(self):
        class Owner:
            def __init__(self):
                self.seen = []
                self.watch = theme.AppearanceWatch.alloc().initWithCallback_(lambda: self.seen.append(1))

        with objc.autorelease_pool():
            owner = Owner()
            owner_ref = weakref.ref(owner)
            watch_ref = objc.WeakRef(owner.watch)
            owner.watch.observeValueForKeyPath_ofObject_change_context_(
                "effectiveAppearance", None, None, None
            )
            self.assertEqual(owner.seen, [1])
            owner.watch.stop()
            self.assertIsNone(owner.watch.callback)
            owner.watch.stop()
            owner.watch.observeValueForKeyPath_ofObject_change_context_(
                "effectiveAppearance", None, None, None
            )
            self.assertEqual(owner.seen, [1])
            del owner
            gc.collect()
        gc.collect()
        with objc.autorelease_pool():
            gc.collect()
        self.assertIsNone(owner_ref(), "AppearanceWatch retained its callback owner after stop()")
        self.assertIsNone(watch_ref(), "AppearanceWatch was not reclaimed after stop()")

    def test_disposed_control_window_is_reclaimed_and_scroller_notification_is_inert(self):
        from mac_app.tests.test_window_geometry import offscreen_control_window

        for preload in (False, True):
            with self.subTest(preload=preload):
                with ExitStack() as stack:
                    with objc.autorelease_pool():
                        control = offscreen_control_window(paired=True, cleanup=stack.callback, preload=preload)
                        if not preload:
                            control.prewarm_page("crossing", delay=60)
                        control_ref = objc.WeakRef(control)
                        window_ref = objc.WeakRef(control.window)
                        watch_ref = objc.WeakRef(control.appearance_watch)
                        control.dispose()
                        control.dispose()
                        del control
                        gc.collect()
                    gc.collect()
                    with objc.autorelease_pool():
                        gc.collect()
                self.assertIsNone(control_ref(), f"ControlWindow(preload={preload}) was retained after dispose()")
                self.assertIsNone(window_ref(), f"NSWindow(preload={preload}) was retained after dispose()")
                self.assertIsNone(watch_ref(), f"AppearanceWatch(preload={preload}) was retained after dispose()")
                AppKit.NSNotificationCenter.defaultCenter().postNotificationName_object_(
                    AppKit.NSPreferredScrollerStyleDidChangeNotification, None
                )
                drain(.01)

    def test_disposed_control_window_ignores_fresh_probe_and_audio_permission_callbacks(self):
        import mac_permissions
        from PyObjCTools import AppHelper
        from mac_app.tests.test_window_geometry import offscreen_control_window

        with ExitStack() as stack:
            started = threading.Event()
            release = threading.Event()
            done = threading.Event()
            stack.callback(release.set)

            def fake_probe(_key, audio_helper=None):
                started.set()
                release.wait(5)
                try:
                    return True
                finally:
                    done.set()

            with mock.patch.object(mac_permissions, "probe_permission_fresh", side_effect=fake_probe):
                with objc.autorelease_pool():
                    control = offscreen_control_window(paired=True, cleanup=stack.callback, preload=False)
                    control._permission_probe_fn = None
                    with mock.patch.object(control.window, "isVisible", return_value=True):
                        control._fresh_probe_state("input_monitoring", "denied")
                    self.assertTrue(started.wait(5))
                    control_ref = objc.WeakRef(control)
                    control.dispose()
                    del control
                    gc.collect()
                gc.collect()
                with objc.autorelease_pool():
                    gc.collect()
                release.set()
                self.assertTrue(done.wait(5))
                drain(.05)
        gc.collect()
        with objc.autorelease_pool():
            gc.collect()
        self.assertIsNone(control_ref())

        with ExitStack() as stack:
            started = threading.Event()
            release = threading.Event()
            done = threading.Event()
            stack.callback(release.set)

            def fake_request(_direction, _endpoint):
                started.set()
                release.wait(5)
                done.set()

            with objc.autorelease_pool():
                control = offscreen_control_window(paired=True, cleanup=stack.callback, preload=False)
                control._start_audio_permission_request("system_audio", "out", fake_request)
                self.assertTrue(started.wait(5))
                control_ref = objc.WeakRef(control)
                control.dispose()
                del control
                gc.collect()
            gc.collect()
            with objc.autorelease_pool():
                gc.collect()
            release.set()
            self.assertTrue(done.wait(5))
            drain(.05)
        gc.collect()
        with objc.autorelease_pool():
            gc.collect()
        self.assertIsNone(control_ref())

        with ExitStack() as stack:
            with objc.autorelease_pool():
                control = offscreen_control_window(paired=True, cleanup=stack.callback, preload=False)
                control.dispose()
                AppHelper.callAfter(control._finish_fresh_probe, "input_monitoring", True)
                AppHelper.callAfter(control._audio_permission_finished)
                drain(.05)
                del control
            gc.collect()

    def test_dispose_tears_down_views_held_in_page_deck_entering(self):
        from mac_app.tests.test_window_geometry import offscreen_control_window

        def walk(root):
            found, pending = [], [root]
            while pending:
                view = pending.pop()
                found.append(view)
                pending.extend(view.subviews())
            return found

        with ExitStack() as stack:
            with objc.autorelease_pool():
                control = offscreen_control_window(paired=True, cleanup=stack.callback, preload=False)
                control._ensure_page("computers")
                page = control.pages["computers"]
                before = walk(page)
                while not control.page_deck.mounted("computers"):
                    self.assertTrue(control.page_deck.enter("computers", page))
                self.assertIn("computers", control.page_deck._entering)
                present = {id(view) for view in walk(page)}
                detached = [
                    view for view in before
                    if id(view) not in present
                    and view.superview() is not None
                    and not isinstance(view.superview(), (AppKit.NSScrollView, AppKit.NSSplitView))
                ]
                self.assertTrue(detached)
                deck = control.page_deck
                control_ref = objc.WeakRef(control)
                control.dispose()
                still_attached = [view for view in detached if view.superview() is not None]
                self.assertEqual(still_attached, [])
                self.assertEqual(deck._entering, {})
                del page, before, detached, still_attached, deck, control
                gc.collect()
            gc.collect()
            with objc.autorelease_pool():
                gc.collect()
        self.assertIsNone(control_ref())


if __name__ == "__main__":
    unittest.main()
