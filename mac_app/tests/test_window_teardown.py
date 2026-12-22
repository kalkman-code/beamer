import gc
import unittest

import AppKit
import objc
from PyObjCTools import AppHelper

from window_teardown import release_window  # before the app: its queued calls go through the guard
from test_window_geometry import offscreen_control_window


def spin(seconds):
    AppKit.NSRunLoop.currentRunLoop().runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(seconds))


class WindowTeardownTests(unittest.TestCase):
    def test_a_released_window_frees_the_views_it_built(self):
        cleanups = []
        with objc.autorelease_pool():
            control = offscreen_control_window(
                computers=3, cleanup=lambda call, *args: cleanups.append((call, args)))
            stack, views = [control.window.contentView()], []
            while stack:
                view = stack.pop()
                views.append(objc.WeakRef(view))
                stack.extend(view.subviews())
            view = stack = None
            release_window(control)
            for call, args in reversed(cleanups):
                call(*args)
        gc.collect()
        alive = sum(ref() is not None for ref in views)
        self.assertGreater(len(views), 500)
        self.assertLess(alive, len(views) // 10, f"{alive} of {len(views)} views outlived their window")

    def test_a_call_queued_before_the_release_does_not_run_after_it(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        ran = []
        AppHelper.callLater(0.01, ran.append, "before")
        release_window(control)
        AppHelper.callLater(0.01, ran.append, "after")
        spin(0.2)
        self.assertEqual(ran, ["after"])
        release_window(control)

    def test_a_window_appkit_refuses_to_take_apart_does_not_fail_the_test(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        real = control.window

        class Refusing:
            def __getattr__(self, name):
                return getattr(real, name)

            def setContentView_(self, _view):
                raise objc.error("NSInternalInconsistencyException - Not possible to remove variable")

        control.window = Refusing()
        release_window(control)
        self.assertEqual(vars(control), {})

    def test_close_offscreen_control_frees_control_and_window(self):
        from design_offscreen import close_offscreen_control, offscreen_control_window as design_window

        cleanups = []
        with objc.autorelease_pool():
            control = design_window(cleanup=lambda call, *args: cleanups.append((call, args)))
            control_ref = objc.WeakRef(control)
            window_ref = objc.WeakRef(control.window)
            close_offscreen_control(control)
            for call, args in reversed(cleanups):
                call(*args)
            cleanups.clear()
            del control
        gc.collect()
        self.assertIsNone(control_ref())
        self.assertIsNone(window_ref())


if __name__ == "__main__":
    unittest.main()
