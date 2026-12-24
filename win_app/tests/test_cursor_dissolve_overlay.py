"""Exercise the real Qt overlay with a synthetic cursor and hide-reason backend."""

import os
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core import cursor_dissolve, effects
from core.tests import dissolve_raster_probe, waiting
from PySide6.QtCore import QPointF, QRect
from PySide6.QtWidgets import QApplication
import effect_overlay


class DissolveRasterTests(dissolve_raster_probe.DissolveRasterTests):
    backend = "qt"


class CursorOverlayTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.reasons = set()
        self.restored = threading.Event()
        self.capture = mock.Mock(return_value=cursor_dissolve.Snapshot(2, 2, bytes((255, 255, 255, 255)) * 4))

        def show(reason):
            self.reasons.discard(reason)
            self.restored.set()

        self.cursor = cursor_dissolve.Lifetime(self.capture, self.reasons.add, show)
        self.patch = mock.patch.object(effect_overlay.EffectOverlay, "_cursor_lifetime", return_value=self.cursor)
        self.patch.start()
        self.overlay = effect_overlay.EffectOverlay()
        # The helper normally stores its lifetime while resolving the platform backend.
        self.overlay._cursor = self.cursor
        self.overlay.configure("dissolve", "signal")
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.overlay.stop)

    def arrive(self):
        self.overlay.arrive("edge", "left", QPointF(100, 100))
        self.assertEqual(self.reasons, {"dissolve"})

    def test_constructor_initialises_cursor_state_before_configuration(self):
        overlay = effect_overlay.EffectOverlay()
        self.addCleanup(overlay.stop)
        self.assertIsNone(overlay._cursor)
        self.assertIsNone(overlay._cursor_event)
        self.assertIsNone(overlay._cursor_pending_snapshot)
        overlay.configure("skin", "signal")
        self.assertFalse(overlay.failed)

    def test_pressure_precaptures_without_hiding_then_cross_uses_the_real_pixels(self):
        self.overlay.push("right", 0.8, False, QPointF(100, 100))
        self.assertFalse(self.reasons)
        self.capture.assert_called_once_with()
        self.overlay.push("right", 1, True, QPointF(100, 100))
        self.assertEqual(self.reasons, {"dissolve"})
        self.capture.assert_called_once_with()
        self.assertIs(self.overlay.player.cursor_snapshot, self.capture.return_value)

    def test_normal_completion_restores_the_os_cursor(self):
        self.arrive()
        now = self.overlay.player.arrival["started"] + 0.3
        with mock.patch.object(effect_overlay.time, "monotonic", return_value=now):
            self.overlay._tick()
        self.assertFalse(self.reasons)
        self.assertFalse(self.cursor.active)

    def test_arrival_replays_captured_pixels_then_clears_and_restores(self):
        self.capture.return_value = cursor_dissolve.Snapshot(
            2, 2, bytes((255, 0, 0, 255)) * 4)
        with mock.patch.object(effect_overlay, "desktop_box", return_value=QRect(0, 0, 80, 80)):
            self.overlay.arrive("edge", "left", QPointF(40, 40))
        self.overlay._timer.stop()
        began = self.overlay.player.arrival["started"]
        with mock.patch.object(effect_overlay.time, "monotonic", return_value=began + 0.07):
            self.overlay._tick()
        self.assertEqual(self.reasons, {"dissolve"})
        self.assertTrue(self.overlay._pens)
        raw = DissolveRasterTests().raster(self.overlay._pens)
        coloured = [raw[i:i + 4] for i in range(0, len(raw), 4) if raw[i + 3]]
        self.assertTrue(coloured)
        self.assertTrue(all(pixel[0] > 0 and pixel[1] == pixel[2] == 0 for pixel in coloured))
        with mock.patch.object(effect_overlay.time, "monotonic", return_value=began + 0.3):
            self.overlay._tick()
        self.assertFalse(self.overlay._pens)
        self.assertFalse(self.reasons)
        self.assertFalse(self.cursor.active)

    def test_missing_native_capture_leaves_the_cursor_visible_without_a_fake_pointer(self):
        self.capture.return_value = None
        self.overlay.arrive("edge", "left", QPointF(100, 100))
        self.assertFalse(self.reasons)
        self.assertFalse(self.overlay._pens)
        self.assertIsNone(self.overlay.player.arrival)

    def test_render_failure_restores_the_os_cursor(self):
        self.arrive()
        with mock.patch.object(effects, "draw", side_effect=RuntimeError("synthetic draw failure")):
            with self.assertLogs(effect_overlay.LOGGER, "ERROR"):
                self.overlay._tick()
        self.assertTrue(self.overlay.failed)
        self.assertFalse(self.reasons)

    def test_disconnect_cleanup_restores_the_os_cursor(self):
        import kvm_bridge_win

        app = kvm_bridge_win.WindowsApplication
        state = kvm_bridge_win.ServerState
        for disconnected in (state.WAITING, state.ERROR, state.STOPPED):
            self.arrive()
            owner = SimpleNamespace(
                _closing=False, _refresh_tray_state=lambda: None,
                _last_seen_state=state.CONNECTED, _check_firewall=lambda: None,
                glow=None, effects=self.overlay)
            owner._hide_crossing = lambda: app._hide_crossing(owner)
            app._on_status(owner, disconnected, "synthetic disconnected")
            self.assertFalse(self.reasons)
            self.assertFalse(self.overlay.player.busy)

    def test_watchdog_restores_even_if_qt_frame_timer_stops(self):
        self.arrive()
        self.overlay._timer.stop()
        self.assertTrue(waiting.happened(self.restored))
        self.assertFalse(self.reasons)

    def test_watchdog_retries_failed_restore_after_qt_frame_timer_stops(self):
        original_show = self.cursor.show
        attempts = []

        def show(reason):
            attempts.append(reason)
            if len(attempts) < 3:
                raise OSError("synthetic transient restore failure")
            original_show(reason)

        self.cursor.show = show
        self.arrive()
        self.overlay._timer.stop()
        with self.assertLogs("core.cursor_dissolve", "ERROR"):
            self.assertTrue(waiting.happened(self.restored))
        self.assertEqual(attempts, ["dissolve"] * 3)
        self.assertFalse(self.reasons)
        self.assertFalse(self.cursor.active)

    def test_style_change_restores_without_clearing_another_owners_hide_reason(self):
        self.arrive()
        self.reasons.add("owner")
        self.overlay.configure("skin", "signal")
        self.assertEqual(self.reasons, {"owner"})
        self.reasons.remove("owner")
        self.assertFalse(self.reasons)

    def test_switch_hides_only_during_its_active_dissolve_timeline(self):
        self.overlay.switched(QPointF(100, 100))
        self.assertFalse(self.reasons)
        now = self.overlay.player.arrival["started"] + 0.01
        with mock.patch.object(effect_overlay.time, "monotonic", return_value=now):
            self.overlay._tick()
        self.assertEqual(self.reasons, {"dissolve"})
        self.overlay.crossed_in()
        self.assertFalse(self.reasons)

    def test_retrigger_replaces_capture_and_old_watchdog_cannot_restore_it(self):
        self.arrive()
        generation = self.cursor._generation
        self.overlay.arrive("edge", "left", QPointF(120, 100))
        self.cursor._expire(generation)
        self.assertEqual(self.reasons, {"dissolve"})
        self.overlay.stop()
        self.assertFalse(self.reasons)


if __name__ == "__main__":
    unittest.main()
