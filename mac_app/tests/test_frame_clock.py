import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit
import Quartz
from unittest import mock

from frame_clock import PREVIEW_MAX_RATE, FrameClock, set_divisor
from core.tests import waiting


class FrameClockTests(unittest.TestCase):
    def test_live_half_refresh_cap_is_not_gated_again_by_callback_jitter(self):
        calls = []
        screen = mock.Mock()
        screen.maximumFramesPerSecond.return_value = 360
        clock = FrameClock(None, lambda: calls.append(1), max_rate=180)
        with mock.patch.object(AppKit, 'NSScreen') as screens, mock.patch.object(
                Quartz, 'CAFrameRateRangeMake', side_effect=lambda *args: args):
            screens.screens.return_value = [screen]
            clock.start()
        try:
            link = screen.displayLinkWithTarget_selector_.return_value
            link.setPreferredFrameRateRange_.assert_called_once_with((180, 180, 180))
            target = screen.displayLinkWithTarget_selector_.call_args.args[0]
            with mock.patch('frame_clock.time.monotonic', side_effect=[
                    i/180 + (.0003 if i % 2 == 0 else -.0003) for i in range(180)]):
                for _ in range(180):
                    target.fire_(None)
            self.assertEqual(len(calls), 180)
        finally:
            clock.stop()

    def test_timer_fallback_uses_known_high_refresh_metadata(self):
        for rate, maximum, divisor, expected in ((144, None, 1, 144), (240, None, 1, 240),
                (360, None, 1, 360), (240, None, 2, 120), (240, 30, 1, 30), (0, None, 1, 60)):
            with self.subTest(rate=rate, maximum=maximum, divisor=divisor):
                set_divisor(divisor)
                self.addCleanup(set_divisor, 1)
                clock = FrameClock(None, lambda: None, maximum)
                screen = SimpleNamespace(maximumFramesPerSecond=lambda: rate)
                with mock.patch.object(AppKit, 'NSScreen') as screens, mock.patch.object(AppKit, 'NSTimer') as timers, \
                        mock.patch.object(AppKit, 'NSRunLoop'):
                    screens.screens.return_value = [screen]
                    clock.start()
                    interval = timers.timerWithTimeInterval_target_selector_userInfo_repeats_.call_args.args[0]
                    self.assertAlmostEqual(interval, 1/expected)
                    clock.stop()

    def test_240_and_360_hz_live_callbacks_remain_uncapped(self):
        for rate in (144, 240, 360):
            with self.subTest(rate=rate):
                calls = []
                screen = mock.Mock()
                screen.maximumFramesPerSecond.return_value = rate
                clock = FrameClock(None, lambda: calls.append(1))
                with mock.patch.object(AppKit, 'NSScreen') as screens, mock.patch.object(
                        Quartz, 'CAFrameRateRangeMake', side_effect=lambda *args: args):
                    screens.screens.return_value = [screen]
                    clock.start()
                try:
                    link = screen.displayLinkWithTarget_selector_.return_value
                    link.setPreferredFrameRateRange_.assert_called_once_with((rate, rate, rate))
                    target = screen.displayLinkWithTarget_selector_.call_args.args[0]
                    with mock.patch('frame_clock.time.monotonic', side_effect=[
                            i/rate + (.0003 if i % 2 else -.0003) for i in range(rate)]):
                        for _ in range(rate):
                            target.fire_(None)
                    self.assertEqual(len(calls), rate)
                finally:
                    clock.stop()

    def test_overlay_can_bind_its_crossing_display_before_a_panel_exists(self):
        slow, fast = mock.Mock(), mock.Mock()
        slow.maximumFramesPerSecond.return_value = 60
        fast.maximumFramesPerSecond.return_value = 120
        clock = FrameClock(None, lambda: None)
        clock.screen = slow
        self.addCleanup(clock.stop)
        with mock.patch.object(AppKit, 'NSScreen') as screens, mock.patch.object(
                Quartz, 'CAFrameRateRangeMake', side_effect=lambda *args: args):
            screens.screens.return_value = [fast, slow]
            clock.start()
        slow.displayLinkWithTarget_selector_.return_value.setPreferredFrameRateRange_.assert_called_once_with(
            (60, 60, 60))
        fast.displayLinkWithTarget_selector_.assert_not_called()

    def test_window_association_wins_over_other_display_metadata(self):
        associated = mock.Mock()
        associated.maximumFramesPerSecond.return_value = 30
        other = mock.Mock()
        other.maximumFramesPerSecond.return_value = 60
        view = mock.Mock()
        view.window.return_value.screen.return_value = associated
        clock = FrameClock(view, lambda: None)
        self.addCleanup(clock.stop)
        with mock.patch.object(AppKit, 'NSScreen') as screens, mock.patch.object(
                Quartz, 'CAFrameRateRangeMake', side_effect=lambda *args: args):
            screens.screens.return_value = [other, associated]
            clock.start()
        view.displayLinkWithTarget_selector_.return_value.setPreferredFrameRateRange_.assert_called_once_with(
            (30, 30, 30))

    def test_unavailable_display_rate_uses_the_live_rate(self):
        link = mock.Mock()
        screen = mock.Mock()
        screen.maximumFramesPerSecond.return_value = 0
        view = mock.Mock()
        view.window.return_value.screen.return_value = screen
        view.displayLinkWithTarget_selector_.return_value = link
        clock = FrameClock(view, lambda: None)
        self.addCleanup(clock.stop)
        with mock.patch.object(Quartz, "CAFrameRateRangeMake", side_effect=lambda *args: args):
            clock.start()
        link.setPreferredFrameRateRange_.assert_called_once_with((60, 60, 60))

    def test_preferred_rate_uses_the_display_divisor(self):
        ranges = []

        class Link:
            def setPreferredFrameRateRange_(self, value):
                ranges.append(value)

            def addToRunLoop_forMode_(self, *_args):
                pass

            def invalidate(self):
                pass

        link = Link()
        screen = mock.Mock()
        screen.maximumFramesPerSecond.return_value = 120
        # A view in a window, as the previews give it: NSScreen itself cannot be patched under PyObjC.
        view = mock.Mock()
        view.window.return_value.screen.return_value = screen
        view.displayLinkWithTarget_selector_.return_value = link
        try:
            with mock.patch.object(Quartz, "CAFrameRateRangeMake", side_effect=lambda *args: args):
                for divisor, expected in ((1, (120, 120, 120)), (2, (60, 60, 60)), (4, (30, 30, 30))):
                    set_divisor(divisor)
                    clock = FrameClock(view, lambda: None)
                    clock.start()
                    clock.stop()
                    self.assertEqual(ranges[-1], expected)
        finally:
            set_divisor(1)

    def test_a_preview_clock_runs_at_thirty_at_most(self):
        ranges = []
        link = mock.Mock()
        link.setPreferredFrameRateRange_.side_effect = ranges.append
        screen = mock.Mock()
        screen.maximumFramesPerSecond.return_value = 120
        view = mock.Mock()
        view.window.return_value.screen.return_value = screen
        view.displayLinkWithTarget_selector_.return_value = link
        with mock.patch.object(Quartz, "CAFrameRateRangeMake", side_effect=lambda *args: args):
            for max_rate, expected in ((None, (120, 120, 120)), (PREVIEW_MAX_RATE, (30, 30, 30))):
                clock = FrameClock(view, lambda: None, max_rate)
                clock.start()
                clock.stop()
                self.assertEqual(ranges[-1], expected)

    def test_live_display_callbacks_are_not_gated_again_by_wall_clock_jitter(self):
        calls = []
        screen = mock.Mock()
        screen.maximumFramesPerSecond.return_value = 120
        clock = FrameClock(None, lambda: calls.append(1))
        with mock.patch.object(AppKit, 'NSScreen') as screens:
            screens.screens.return_value = [screen]
            clock.start()
        self.addCleanup(clock.stop)
        target = screen.displayLinkWithTarget_selector_.call_args.args[0]
        # A display link already paces native callbacks. Re-gating Python entry
        # timestamps can turn a slightly early delivered frame into a missing frame.
        with mock.patch('frame_clock.time.monotonic', side_effect=[0, .007, .017, .024]):
            for _ in range(4):
                target.fire_(None)
        self.assertEqual(len(calls), 4)

    def test_main_screen_clock_fires_in_the_common_run_loop_and_stops(self):
        displays = [int(screen.deviceDescription()["NSScreenNumber"])
                    for screen in AppKit.NSScreen.screens()]
        if displays and all(Quartz.CGDisplayIsAsleep(display) for display in displays):
            self.skipTest('Native display-link delivery needs an awake screen; controlled high-refresh tests still run')
        calls = []
        clock = FrameClock(None, lambda: calls.append(1))
        self.addCleanup(clock.stop)
        clock.start()
        self.assertTrue(clock.is_alive())
        run_loop = AppKit.NSRunLoop.mainRunLoop()
        deadline = datetime.now() + timedelta(seconds=waiting.HANG_SECONDS)
        while datetime.now() < deadline and len(calls) < 3:
            run_loop.runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.01))
        screens = [int(screen.deviceDescription()["NSScreenNumber"])
                   for screen in AppKit.NSScreen.screens()]
        self.assertGreaterEqual(len(calls), 3, {
            "source": type(clock.source).__name__,
            "displays_asleep": {display: bool(Quartz.CGDisplayIsAsleep(display)) for display in screens},
        })
        clock.stop()
        self.assertFalse(clock.is_alive())
        stopped_at = len(calls)
        run_loop.runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.05))
        self.assertEqual(len(calls), stopped_at)

    def test_no_display_uses_the_common_mode_timer_and_stops(self):
        calls = []
        clock = FrameClock(None, lambda: calls.append(1))
        self.addCleanup(clock.stop)
        with mock.patch.object(AppKit, "NSScreen") as screen:
            screen.screens.return_value = []
            clock.start()
        run_loop = AppKit.NSRunLoop.mainRunLoop()
        deadline = datetime.now() + timedelta(seconds=waiting.HANG_SECONDS)
        while datetime.now() < deadline and len(calls) < 3:
            run_loop.runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.01))
        self.assertGreaterEqual(len(calls), 3)
        clock.stop()
        stopped_at = len(calls)
        run_loop.runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.05))
        self.assertFalse(clock.is_alive())
        self.assertEqual(len(calls), stopped_at)


if __name__ == "__main__":
    unittest.main()
