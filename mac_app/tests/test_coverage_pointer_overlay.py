"""Pointer-style lifecycle and display-local coordinates without native windows."""

from contextlib import ExitStack
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import AppKit
import pointer_style_overlay as native


class PointerOverlayLifecycleTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.window = Mock()
        window_class = stack.enter_context(patch.object(native.AppKit, 'NSWindow'))
        window_class.alloc().initWithContentRect_styleMask_backing_defer_.return_value = self.window
        self.frames = [AppKit.NSMakeRect(-1000, 0, 1000, 800), AppKit.NSMakeRect(0, 0, 1200, 900)]
        self.screens = [NS(frame=lambda frame=frame: frame) for frame in self.frames]
        stack.enter_context(patch.object(native.AppKit, 'NSScreen', NS(
            mainScreen=lambda: self.screens[0] if self.screens else None,
            screens=lambda: self.screens)))
        self.point = NS(x=200, y=150)
        stack.enter_context(patch.object(native.AppKit, 'NSEvent', NS(mouseLocation=lambda: self.point)))
        clock_class = stack.enter_context(patch.object(native, 'FrameClock'))
        self.clock = clock_class.return_value
        self.overlay = native.PointerStyleOverlay()
        self.addCleanup(self.overlay.close)

    def test_active_style_follows_the_correct_display_and_stops_when_hidden(self):
        state = dict(visibility='always', style='ring', radius=16)
        self.assertTrue(self.overlay.update(state))
        self.assertEqual(self.overlay._view._cursor, (200, 150))
        self.assertEqual(self.overlay._view._state, state)
        self.assertIsNot(self.overlay._state, state)
        self.window.setFrame_display_.assert_called_with(self.frames[1], False)
        self.window.setIgnoresMouseEvents_.assert_called_once_with(True)
        self.clock.start.assert_called_once_with()
        self.point.x = -850
        self.overlay._tick()
        self.assertEqual(self.overlay._view._cursor, (150, 150))
        self.window.setFrame_display_.assert_called_with(self.frames[0], False)
        self.overlay.update(None)
        self.clock.stop.assert_called_once_with()
        self.window.orderOut_.assert_called_once_with(None)
        self.overlay.close()
        self.overlay.close()
        self.window.close.assert_called_once_with()
        self.assertIsNone(self.overlay._view)

    def test_invalid_pointer_coordinates_and_missing_displays_never_present_an_overlay(self):
        self.overlay.update(dict(visibility='always', style='dot'))
        self.window.reset_mock()
        self.point.x = float('nan')
        self.overlay._tick()
        self.window.setFrame_display_.assert_not_called()
        self.window.orderFrontRegardless.assert_not_called()
        self.point.x = 100
        self.screens.clear()
        self.overlay._tick()
        self.window.setFrame_display_.assert_not_called()
        self.window.orderFrontRegardless.assert_not_called()

    def test_pointer_outside_known_displays_uses_the_first_current_display(self):
        self.point.x = 5000
        self.overlay.update(dict(visibility='always', style='dot'))
        self.window.setFrame_display_.assert_called_with(self.frames[0], False)
        self.assertEqual(self.overlay._view._cursor, (6000, 150))

    def test_expired_fade_stops_its_clock_and_hides_the_existing_overlay(self):
        self.overlay.update(dict(visibility='fade', on=True, style='dot'))
        self.overlay._state.update(on=False, visible_until=0)
        self.overlay._tick()
        self.clock.stop.assert_called_once_with()
        self.window.orderOut_.assert_called_once_with(None)
        self.window.close.assert_not_called()
