import os
import gc
import json
import sys
import time
import tempfile
import unittest
import weakref
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt, QRect
from PySide6.QtGui import QScreen
from PySide6.QtWidgets import QApplication, QWidget
import shiboken6

import frame_clock


class FrameClockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.screen_config = tempfile.TemporaryDirectory(prefix='beamer-frame-screens-')
        cls.addClassCleanup(cls.screen_config.cleanup)
        config = Path(cls.screen_config.name) / 'screens.json'
        config.write_text(json.dumps({'windowFrameMargins': False, 'screens': [
            {'name': 'frame-primary', 'width': 1920, 'height': 1080},
            {'name': 'frame-secondary', 'x': 1920, 'width': 1280, 'height': 720},
        ]}), encoding='utf-8')
        previous_directory = Path.cwd()
        try:
            # A relative filename keeps Windows' drive colon out of Qt's platform options.
            os.chdir(config.parent)
            cls.app = QApplication.instance() or QApplication([
                'frame-clock-tests', '-platform', 'offscreen:configfile=' + config.name])
        finally:
            os.chdir(previous_directory)

    def test_interval_follows_the_display_refresh(self):
        for rate, expected in ((360.0, 3), (240.0, 5), (144.0, 7), (120.0, 9), (60.0, 17), (0.0, 17)):
            screen_rate = rate
            with self.subTest(rate=rate), mock.patch.object(
                    frame_clock.QGuiApplication, "screens",
                    return_value=[] if rate == 0.0 else [SimpleNamespace(refreshRate=lambda: screen_rate)]):
                self.assertEqual(frame_clock.frame_interval_ms(), expected)

    def test_interval_applies_the_selected_divisor(self):
        self.addCleanup(frame_clock.set_divisor, 1)
        with mock.patch.object(frame_clock, "refresh_rate", return_value=120.0):
            for divisor, expected in ((1, 9), (2, 17), (4, 34)):
                with self.subTest(divisor=divisor):
                    frame_clock.set_divisor(divisor)
                    self.assertEqual(frame_clock.frame_interval_ms(), expected)

    def test_unusable_display_rates_do_not_turn_animation_into_one_frame_a_second(self):
        for rate in (0.0, 1.0, float("nan"), float("inf")):
            with self.subTest(rate=rate), mock.patch.object(
                    frame_clock.QGuiApplication, "screens",
                    return_value=[SimpleNamespace(refreshRate=lambda: rate)]):
                self.assertEqual(frame_clock.frame_interval_ms(), 17)

    def test_with_no_widget_the_fastest_screen_paces_the_clock(self):
        screens = [SimpleNamespace(refreshRate=lambda: 60.0), SimpleNamespace(refreshRate=lambda: 120.0)]
        with mock.patch.object(frame_clock.QGuiApplication, "screens", return_value=screens):
            self.assertEqual(frame_clock.frame_interval_ms(), 9)

    def test_frame_timer_is_precise_and_uses_the_widget_rate(self):
        widget = object()
        with mock.patch.object(frame_clock, "refresh_rate", return_value=120.0):
            timer = frame_clock.frame_timer(None, lambda: None, widget)
        self.assertEqual(timer.interval(), 9)
        self.assertEqual(timer.timerType(), Qt.TimerType.PreciseTimer)

    def test_live_timer_preserves_fractional_refresh_period_after_render_work(self):
        for rate, work in ((120, .002), (120, .0078), (240, .002), (240, .0039), (360, .002), (360, .0026)):
            with self.subTest(rate=rate, render_seconds=work):
                calls = []
                now = [0.0]
                def render():
                    calls.append(now[0])
                    now[0] += work
                with mock.patch.object(frame_clock, 'refresh_rate', return_value=float(rate)), mock.patch.object(
                        time, 'monotonic', side_effect=lambda: now[0]):
                    timer = frame_clock.frame_timer(None, render)
                    frame_clock.start_paced(timer)
                    # Include work just inside the 8.33 ms budget: rounding must
                    # not discard a frame because its deadline is slightly late.
                    for _ in range(rate):
                        now[0] += timer.interval()/1000
                        timer.timeout.emit()
                    timer.stop()
                self.assertEqual(len(calls), rate)
                self.assertAlmostEqual(calls[-1]-calls[0], (rate-1)/rate, delta=.002)

    def test_long_main_thread_pause_resumes_without_a_callback_burst(self):
        now = [0.0]
        with mock.patch.object(frame_clock, 'refresh_rate', return_value=120.0), mock.patch.object(
                time, 'monotonic', side_effect=lambda: now[0]):
            timer = frame_clock.frame_timer(None, lambda: None)
            frame_clock.start_paced(timer)
            now[0] = 1.0
            timer.timeout.emit()
            self.assertIn(timer.interval(), (8, 9))
            timer.stop()

    def test_stop_inside_callback_does_not_rearm_the_live_timer(self):
        timer = frame_clock.frame_timer(None, lambda: timer.stop())
        frame_clock.start_paced(timer)
        timer.timeout.emit()
        self.assertFalse(timer.isActive())

    def test_bound_tick_does_not_keep_its_widget_alive_until_collection(self):
        class Owner(QWidget):
            def tick(self):
                pass

        collect_automatically = gc.isenabled()
        gc.disable()
        try:
            owner = Owner()
            owner.clock = frame_clock.frame_timer(owner, owner.tick)
            reference = weakref.ref(owner)
            owner.close()
            del owner
            self.assertIsNone(reference())
        finally:
            if collect_automatically:
                gc.enable()
            gc.collect()

    def test_design_previews_play_at_thirty_at_most(self):
        with mock.patch.object(frame_clock, "refresh_rate", return_value=120.0):
            self.assertEqual(frame_clock.frame_interval_ms(max_rate=frame_clock.PREVIEW_MAX_RATE), 34)
        with mock.patch.object(frame_clock, "refresh_rate", return_value=50.0):
            self.assertEqual(frame_clock.frame_interval_ms(max_rate=frame_clock.PREVIEW_MAX_RATE), 34)

    def test_widget_teardown_keeps_application_screen_valid(self):
        screen = self.app.primaryScreen()
        widget = QWidget()
        self.assertGreater(frame_clock.refresh_rate(widget), 0)
        widget.close()
        del widget
        gc.collect()
        self.assertTrue(shiboken6.isValid(screen))

    def test_live_overlay_binds_the_crossing_screen_before_starting_its_clock(self):
        import effect_overlay
        overlay = effect_overlay.EffectOverlay()
        screens = self.app.screens()
        point = screens[1].geometry().center()
        with mock.patch.object(QScreen, 'refreshRate', lambda screen: 60.0 if screen is screens[1] else 120.0), \
                mock.patch.object(effect_overlay, 'system_reduced_motion', return_value=False), \
                mock.patch.object(effect_overlay, 'system_dark', return_value=True):
            try:
                overlay._start(0, point)
                self.assertAlmostEqual(overlay._timer.period, 1/60)
                overlay._start(.1, screens[0].geometry().center())
                self.assertAlmostEqual(overlay._timer.period, 1/120)
                overlay._start(.2, point)
                self.assertAlmostEqual(overlay._timer.period, 1/60)
            finally:
                overlay.stop()
                shiboken6.delete(overlay)

    def test_overload_cap_clears_for_a_new_style_and_a_240_hz_display(self):
        import effect_overlay
        from core import effects
        overlay = effect_overlay.EffectOverlay()
        screens = self.app.screens()
        with mock.patch.object(QScreen, 'refreshRate', lambda screen: 360.0 if screen is screens[0] else 240.0), \
                mock.patch.object(effect_overlay, 'system_reduced_motion', return_value=False), \
                mock.patch.object(effect_overlay, 'system_dark', return_value=True):
            try:
                overlay._start(0, screens[0].geometry().center())
                overlay.player = SimpleNamespace(depart=None, arrival=None, busy=True, frames=lambda *_a, **_k: [])
                overlay._drain = mock.Mock()
                overlay._sync_cursor = mock.Mock()
                overlay._tick()
                for _ in range(48):
                    overlay._budget.observe(.004)
                frame_clock.start_paced(overlay._timer, overlay, max_rate=overlay._budget.limit)
                self.assertAlmostEqual(overlay._timer.period, 1/180)
                overlay._fx = effects.effect('bubble')
                overlay._tick()
                self.assertIsNone(overlay._budget.limit)
                self.assertAlmostEqual(overlay._timer.period, 1/360)
                for _ in range(48):
                    overlay._budget.observe(.004)
                frame_clock.start_paced(overlay._timer, overlay, max_rate=overlay._budget.limit)
                overlay._start(.1, screens[1].geometry().center())
                overlay._tick()
                self.assertIsNone(overlay._budget.limit)
                self.assertAlmostEqual(overlay._timer.period, 1/240)
            finally:
                overlay.stop()
                shiboken6.delete(overlay)

    def test_explicit_screen_overrides_geometry_without_poisoning_shared_screens(self):
        screens = self.app.screens()
        self.assertGreaterEqual(len(screens), 2, 'Frame clock fixture requires two synthetic displays')
        widget = QWidget()
        child = QWidget(widget)
        widget.setGeometry(screens[0].geometry().x() + 50, 50, 200, 100)
        widget.setScreen(screens[1])
        self.assertTrue(screens[0].geometry().contains(widget.geometry().center()))
        with mock.patch.object(QScreen, 'refreshRate', lambda screen: 50.0 if screen is screens[1] else 75.0):
            try:
                self.assertEqual(frame_clock.refresh_rate(child), 50.0)
                self.assertEqual(frame_clock.frame_interval_ms(child), 20)
            finally:
                shiboken6.delete(widget)
        self.assertTrue(all(shiboken6.isValid(screen) for screen in screens))
        self.assertTrue(all(not shiboken6.ownedByPython(screen) for screen in screens))
        self.assertEqual(len(self.app.screens()), len(screens))

    def test_widget_uses_its_top_level_display_metadata(self):
        window = SimpleNamespace(screen=lambda: None, geometry=lambda: QRect(-1800, 100, 800, 600))
        widget = SimpleNamespace(window=lambda: window)
        screen = SimpleNamespace(refreshRate=lambda: 75.0)
        with mock.patch.object(frame_clock.QGuiApplication, "screenAt", return_value=screen) as at:
            self.assertEqual(frame_clock.refresh_rate(widget), 75.0)
        at.assert_called_once_with(window.geometry().center())

    def test_widget_outside_display_geometry_uses_primary_metadata(self):
        widget = SimpleNamespace(window=lambda: SimpleNamespace(screen=lambda: None, geometry=lambda: QRect(-9000, 0, 80, 40)))
        screen = SimpleNamespace(refreshRate=lambda: 85.0)
        with mock.patch.object(frame_clock.QGuiApplication, "screenAt", return_value=None), mock.patch.object(
                frame_clock.QGuiApplication, "primaryScreen", return_value=screen):
            self.assertEqual(frame_clock.refresh_rate(widget), 85.0)


if __name__ == "__main__":
    unittest.main()
