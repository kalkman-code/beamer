"""Check the Design resource policy in native Qt."""

import math
import unittest
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication

import effect_overlay
import effect_previews
from core import design_policy, effects, custom_colours


class NativePolicyTests(unittest.TestCase):
    def test_measured_360_hz_overload_applies_one_half_rate_cap(self):
        overlay = effect_overlay.EffectOverlay()
        overlay._budget.bind(360, ('display', 'jacquard'))
        for _ in range(47):
            overlay._budget.observe(.004)
        overlay._pens = [mock.Mock()]
        with mock.patch.object(effect_overlay, 'QPainter'), mock.patch.object(effect_overlay, 'replay'), \
                mock.patch.object(effect_overlay, 'start_paced') as paced, \
                mock.patch.object(effect_overlay.time, 'perf_counter', side_effect=[0, .004]):
            overlay.paintEvent(mock.Mock())
        paced.assert_called_once_with(overlay._timer, overlay, max_rate=180)
        self.assertEqual(overlay._budget.limit, 180)
        overlay.close()

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_preview_measures_fine_elapsed_work_despite_coarse_cpu_clock(self):
        picture = effect_previews.EffectStill("beam", ["#112233"])
        picture.resize(80, 40)
        picture.playing_since = 0.0
        picture._paint_still = lambda *_args, **_kwargs: None
        with mock.patch.object(effect_previews, "QPainter"), mock.patch.object(
                effect_previews, "system_reduced_motion", return_value=False), mock.patch.object(
                effect_previews.time, "thread_time", side_effect=[0.0, .015625] * 240), mock.patch.object(
                effect_previews.time, "perf_counter", side_effect=[0.0, .004] * 240):
            for _ in range(240):
                picture.paintEvent(None)
        self.assertEqual(picture._frame_budget.rate, 30)
        picture.close()

    def test_hover_restart_resets_budget_and_respects_positive_floor(self):
        picture = effect_previews.EffectStill("beam", ["#112233"])
        hover = effect_previews.TileHover(mock.Mock())
        for _ in range(240):
            picture._frame_budget.observe(.015625)
        with mock.patch.object(effect_previews, "system_reduced_motion", return_value=False), mock.patch.object(
                effect_previews, "frame_interval_ms", side_effect=lambda _picture, rate: round(1000 / rate)):
            hover.enter(picture)
            self.assertEqual(picture._frame_budget.rate, 30)
            for _ in range(240):
                picture._frame_budget.observe(.015625)
            with mock.patch.object(effect_previews, "on_screen", return_value=True):
                hover._tick()
            self.assertEqual(hover._timer.interval(), 67)
            self.assertTrue(hover._timer.isActive())
            hover.stop()
            hover.enter(picture)
            self.assertEqual(picture._frame_budget.rate, 30)
        hover.stop()
        picture.close()

    def test_rejects_invalid_recording_before_touching_qpainter(self):
        pen = SimpleNamespace(bounds=(0, 0, 10, 10), clip=None,
                              ops=[("fill", [("M", math.inf, 0)], (1, 1, 1, 1), 1, "source-over", "nonzero")])
        with self.assertRaises(design_policy.RenderLimit):
            effect_overlay.replay(None, [pen])

    def test_fixed_desktop_surface_limit_precedes_geometry_allocation(self):
        overlay = effect_overlay.EffectOverlay(fixed_geometry=True)
        overlay._desk = QRect(0, 0, 10000, 10000)
        pen = effects.Pen()
        pen.rect(0, 0, 20, 20)
        pen.fill()
        overlay.player = SimpleNamespace(depart=None, arrival=None, frames=lambda *args, **kwargs: [pen])
        overlay._drain = mock.Mock()
        with mock.patch.object(overlay, "setGeometry") as allocate:
            overlay._tick()
        allocate.assert_not_called()
        self.assertEqual(overlay._budget.rate, 0)
        self.assertFalse(overlay._timer.isActive())
        overlay.close()

    def test_custom_classic_uses_the_bounded_shared_effect(self):
        overlay = effect_overlay.EffectOverlay()
        for style in ("glow", "beam"):
            overlay.configure(style, custom_colours.make(["#112233", "#aabbcc"]))
            self.assertIs(overlay._fx, effects.CLASSIC[style])
        overlay.close()

    def test_native_overload_steps_60_to_30_then_hides_and_resource_failure_stops_clock(self):
        overlay = effect_overlay.EffectOverlay()
        overlay._budget.bind(60, ('display', 'rupture'))
        overlay._pens = [mock.Mock()]
        player = overlay.player
        event = mock.Mock()
        with mock.patch.object(effect_overlay, 'QPainter'), mock.patch.object(effect_overlay, 'replay'), \
                mock.patch.object(effect_overlay, 'start_paced') as pace, \
                mock.patch.object(effect_overlay.time, 'perf_counter', side_effect=[0, .009] * 96):
            for _ in range(96):
                overlay.paintEvent(event)
        pace.assert_called_once_with(overlay._timer, overlay, max_rate=30)
        self.assertTrue(overlay._budget.omitted)
        self.assertFalse(overlay._timer.isActive())
        self.assertTrue(overlay.isHidden())
        # The crossing is kept, so the same crossing stays dark.
        self.assertIs(overlay.player, player)
        overlay._budget = SimpleNamespace(rate=0, observe=mock.Mock(return_value=True))
        with mock.patch.object(effect_overlay, 'QPainter'), mock.patch.object(effect_overlay, 'replay'):
            overlay.paintEvent(event)
        self.assertFalse(overlay._timer.isActive())
        self.assertTrue(overlay.isHidden())
        overlay.close()

    def test_an_omitted_crossing_stays_dark_and_the_next_crossing_draws(self):
        overlay = effect_overlay.EffectOverlay()
        overlay.player = SimpleNamespace(depart={'crossed_at': None}, arrival=None)
        overlay._clock_screen = overlay.screen()
        with mock.patch.object(effect_overlay, 'refresh_rate', return_value=120), \
                mock.patch.object(effect_overlay, 'divisor', return_value=1), \
                mock.patch.object(effect_overlay, 'start_paced') as paced:
            overlay._budget.bind(120, overlay._budget_key())
            for _ in range(144):
                overlay._budget.observe(.009)
            self.assertTrue(overlay._budget.omitted)
            self.assertFalse(overlay._start(0.0))
            paced.assert_not_called()
            overlay.player.depart = {'crossed_at': None}
            self.assertTrue(overlay._start(0.0))
            paced.assert_called_once_with(overlay._timer, overlay)
        self.assertFalse(overlay._budget.omitted)
        self.assertTrue(overlay._budget.rate)
        overlay.close()

    def test_an_over_budget_surface_omits_only_that_crossing(self):
        # RenderLimit set the rate to 0 without `omitted`, so _start never reset the
        # budget and every later crossing, arrival and switch drew nothing until Beamer restarted.
        overlay = effect_overlay.EffectOverlay()
        overlay.configure("rupture", "neon")
        overlay.player = SimpleNamespace(depart={'crossed_at': None}, arrival=None, busy=True, cursor_snapshot=None,
                                         frames=lambda *args, **kwargs: [mock.Mock()])
        overlay._cursor = mock.Mock(active=False)
        with mock.patch.object(effect_overlay, 'refresh_rate', return_value=120), \
                mock.patch.object(effect_overlay, 'divisor', return_value=1), \
                mock.patch.object(effect_overlay, 'start_paced') as paced, \
                mock.patch.object(effect_overlay, 'union_bounds', return_value=(0, 0, 10, 10)), \
                mock.patch.object(effect_overlay.design_policy, 'check_surfaces',
                                  side_effect=design_policy.RenderLimit('drawing surface budget exceeded')):
            self.assertTrue(overlay._start(0.0))
            overlay._tick()
            self.assertFalse(overlay.failed)
            self.assertEqual(overlay._budget.rate, 0)
            self.assertTrue(overlay._budget.omitted)
            self.assertFalse(overlay._timer.isActive())
            # A pointer Dissolve hid is shown again although the crossing goes dark.
            overlay._cursor.finish.assert_called()
            paced.reset_mock()
            # The same crossing stays dark; the next one draws.
            self.assertFalse(overlay._start(0.0))
            paced.assert_not_called()
            overlay.player.depart = {'crossed_at': None}
            self.assertTrue(overlay._start(0.0))
            paced.assert_called_once_with(overlay._timer, overlay)
        self.assertTrue(overlay._budget.rate)
        self.assertFalse(overlay._budget.omitted)
        overlay.close()

    def test_preview_replay_limit_releases_cache_and_stops_hover_clock(self):
        for live in (False, True):
            with self.subTest(live=live):
                picture = effect_previews.EffectStill("beam", ["#112233"])
                picture.resize(80, 40)
                picture.playing_since = 0.0 if live else None
                picture._paint_still = mock.Mock(side_effect=design_policy.RenderLimit("budget"))
                with mock.patch.object(effect_previews, "QPainter") as painter, mock.patch.object(effect_previews, "system_reduced_motion", return_value=False):
                    picture.paintEvent(None)
                    painter.return_value.end.assert_called_once()
                    picture.paintEvent(None)
                self.assertEqual(picture._frame_budget.rate, 0)
                self.assertIsNone(picture.playing_since)
                self.assertIsNone(picture._image)
                self.assertNotIn(picture, design_policy.SURFACES.reservations)
                hover = effect_previews.TileHover(mock.Mock())
                hover.current = picture
                hover._timer = mock.Mock()
                hover._tick()
                hover._timer.stop.assert_called_once()
                picture.paintEvent(None)
                self.assertEqual(picture._paint_still.call_count, 2 if live else 1)
                picture.close()

    def test_exhausted_playback_keeps_cached_still_and_can_show_another_effect(self):
        picture = effect_previews.LibraryPreview("beam", ["#112233"])
        picture.resize(280, 140)
        picture._frame_budget.rate = 0
        picture._paint_still = mock.Mock()
        with mock.patch.object(effect_previews, "QPainter"):
            picture.paintEvent(None)
            picture.paintEvent(None)
            picture._paint_still.assert_called_once()
            self.assertTrue(picture._paint_still.call_args.kwargs["still"])
            self.assertIsNotNone(picture._image)
            picture.set_effect("rocket_spark", "rocket_spark", False)
            picture.paintEvent(None)
        self.assertEqual(picture._paint_still.call_count, 2)
        self.assertEqual(picture._frame_budget.rate, 0)
        design_policy.SURFACES.release(picture)
        picture.close()

    def test_live_render_failure_can_fall_back_to_a_safe_still(self):
        picture = effect_previews.LibraryPreview("beam", ["#112233"])
        picture.resize(280, 140)
        picture.playing_since = 0.0

        def render(_painter, _time, *, still):
            if not still:
                raise design_policy.RenderLimit("live recording budget")

        picture._paint_still = mock.Mock(side_effect=render)
        with mock.patch.object(effect_previews, "QPainter"), mock.patch.object(effect_previews, "system_reduced_motion", return_value=False):
            picture.paintEvent(None)
            self.assertEqual(picture._frame_budget.rate, 0)
            picture.paintEvent(None)
        self.assertEqual(picture._paint_still.call_count, 2)
        self.assertFalse(picture._still_failed)
        self.assertIsNotNone(picture._image)
        design_policy.SURFACES.release(picture)
        picture.close()

    def test_playback_cpu_exhaustion_schedules_the_resting_frame(self):
        picture = effect_previews.LibraryPreview("beam", ["#112233"])
        picture.resize(280, 140)
        picture.playing_since = 0.0
        picture._paint_still = mock.Mock()

        def exhaust(_seconds):
            picture._frame_budget.rate = 0

        picture._frame_budget.observe = exhaust
        with mock.patch.object(effect_previews, "QPainter"), mock.patch.object(effect_previews, "system_reduced_motion", return_value=False), mock.patch.object(picture, "update") as update:
            picture.paintEvent(None)
            update.assert_called_once()
            self.assertIsNone(picture.playing_since)
            picture.paintEvent(None)
        self.assertTrue(picture._paint_still.call_args.kwargs["still"])
        self.assertEqual(picture._frame_budget.rate, 0)
        design_policy.SURFACES.release(picture)
        picture.close()


if __name__ == "__main__":
    unittest.main()
