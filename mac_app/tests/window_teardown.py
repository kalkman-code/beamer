"""Let go of a ControlWindow a test built.

Beamer makes one for the life of the app, so the app never takes one apart. A test makes one per
case: its views and the Python rows and pages holding them call into each other across the
Objective-C boundary, where neither side's collector sees the loop, so each window stayed until the
process ended."""

import gc
import logging
import sys
import unittest
from pathlib import Path

import AppKit
import objc
from PyObjCTools import AppHelper

APP = str(Path(__file__).resolve().parents[1])
# Still needed by the cleanups that stop the controller and remove the settings folder.
KEPT = ("controller", "settings_store", "logger")

_releases = 0


def _until_next_release(call):
    """A call queued before a window was released would find its owner emptied: drop it."""
    queued = _releases

    def run(*args, **kwargs):
        if queued == _releases:
            return call(*args, **kwargs)

    return run


def _guard(name, position):
    real = getattr(AppHelper, name)

    def queue(*args, **kwargs):
        args = list(args)
        args[position] = _until_next_release(args[position])
        return real(*args, **kwargs)

    setattr(AppHelper, name, queue)


_guard("callAfter", 0)
_guard("callLater", 1)


def _guard_test_pool():
    """Drain autoreleased AppKit objects after each test; unittest has no run loop to drain them."""
    real = unittest.TestCase.run
    if getattr(real, "_beamer_autorelease_guarded", False):
        return

    def run(self, result=None):
        with objc.autorelease_pool():
            outcome = real(self, result)
        gc.collect()
        return outcome

    run._beamer_autorelease_guarded = True
    unittest.TestCase.run = run


_guard_test_pool()


def _walk(start, seen):
    """The app's own Python objects reachable from `start` and not already in `seen`."""
    stack = list(start)
    while stack:
        value = stack.pop()
        if id(value) in seen:
            continue
        seen.add(id(value))
        if isinstance(value, AppKit.NSTimer):
            value.invalidate()
        elif isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, (list, tuple, set)):
            stack.extend(value)
        else:
            module = sys.modules.get(type(value).__module__)
            if (isinstance(value, objc.objc_object) or not str(getattr(module, "__file__", "")).startswith(APP)
                    or not isinstance(getattr(value, "__dict__", None), dict)):
                continue
            stack.extend(value.__dict__.values())
            yield value


def release_window(control):
    global _releases
    # Counted even when dispose() already emptied the window: calls it queued must still be dropped.
    _releases += 1
    with objc.autorelease_pool():
        if not getattr(control, "__dict__", None):
            return
        # Collect the window's own Python helpers before dispose() empties control.__dict__:
        # tests may still hold a helper attribute (e.g. self.editor) on the TestCase instance.
        # What the controller and the settings store own is left for their cleanups.
        kept = set()
        list(_walk([vars(control).get(name) for name in KEPT], kept))
        helpers = list(_walk([value for name, value in vars(control).items() if name not in KEPT], kept))
        dispose = getattr(control, "dispose", None)
        if callable(dispose):
            try:
                dispose()
            except objc.error:
                # Detaching can run layout on the closed window, and AppKit's engine sometimes refuses.
                # Those views then stay until the process ends; the test itself has already passed.
                logging.getLogger(__name__).warning("a test window could not be taken apart", exc_info=True)
        else:
            window = getattr(control, "window", None)
            if window is not None:
                observer = getattr(control, "scroller_style_observer", None)
                if observer is not None:
                    AppKit.NSNotificationCenter.defaultCenter().removeObserver_(observer)
                roots = [window.contentView()]
                for value in vars(control).values():
                    held = value.values() if isinstance(value, dict) else (value,)
                    roots.extend(view for view in held if isinstance(view, AppKit.NSView))
                window.close()
                window.setDelegate_(None)
                try:
                    window.setContentView_(None)
                    stack, seen = [view for view in roots if view is not None], set()
                    while stack:
                        view = stack.pop()
                        if view in seen:
                            continue
                        seen.add(view)
                        stack.extend(view.subviews())
                        if view.respondsToSelector_(b"setTarget:"):
                            view.setTarget_(None)
                        # A scroll view's clip view, and what it scrolls, go with the scroll view.
                        if not (isinstance(view, AppKit.NSClipView) or isinstance(view.superview(), AppKit.NSClipView)):
                            view.removeFromSuperview()
                        getattr(view, "__dict__", {}).clear()
                except objc.error:
                    # Detaching can run layout on the closed window, and AppKit's engine sometimes refuses.
                    # Those views then stay until the process ends; the test itself has already passed.
                    logging.getLogger(__name__).warning("a test window could not be taken apart", exc_info=True)
                roots = stack = seen = view = window = None
        for helper in helpers:
            helper.__dict__.clear()
        control.__dict__.clear()
        helpers = kept = dispose = None
    gc.collect()
    with objc.autorelease_pool():
        gc.collect()


sys.modules.setdefault("window_teardown", sys.modules[__name__])
sys.modules.setdefault("mac_app.tests.window_teardown", sys.modules[__name__])
