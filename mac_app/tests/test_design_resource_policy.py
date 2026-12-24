"""Check the Design resource policy in a separate native process."""

import math
import gc
import weakref
import unittest
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import effects_overlay
import previews
from core import design_policy, custom_colours


class NativePolicyTests(unittest.TestCase):
    def test_measured_360_hz_overload_applies_one_half_rate_cap(self):
        overlay = object.__new__(effects_overlay.EffectsOverlay)
        overlay.budget = design_policy.FrameBudget()
        overlay.budget.bind(360, ('display', 'rupture'))
        for _ in range(47):
            overlay.budget.observe(.004)
        overlay.timer = mock.Mock()
        overlay._hide = mock.Mock()
        overlay._frame_elapsed = 0
        overlay._remaining_paints = {(0, 0)}
        with mock.patch.object(effects_overlay.Quartz, 'CGContextTranslateCTM'), mock.patch.object(
                effects_overlay, 'replay'), mock.patch.object(effects_overlay.time, 'perf_counter', side_effect=[0, .004]):
            overlay._paint(None, [], (0, 0))
        self.assertEqual(overlay.timer.max_rate, 180)
        overlay.timer.stop.assert_called_once()
        overlay.timer.start.assert_called_once()
        overlay._hide.assert_not_called()

    def paint_frames(self, overlay, count, work):
        with mock.patch.object(effects_overlay.Quartz, 'CGContextTranslateCTM'), mock.patch.object(
                effects_overlay, 'replay'), mock.patch.object(effects_overlay.time, 'perf_counter',
                                                              side_effect=[0, work] * count):
            for _ in range(count):
                overlay._frame_elapsed = 0
                overlay._remaining_paints = {(0, 0)}
                overlay._paint(None, [], (0, 0))

    def test_overloaded_60_and_120_hz_crossings_step_to_60_then_30_then_hide(self):
        for refresh, ladder in ((60, [30]), (120, [60, 30])):
            with self.subTest(refresh=refresh):
                overlay = object.__new__(effects_overlay.EffectsOverlay)
                overlay.budget = design_policy.FrameBudget()
                overlay.budget.bind(refresh, ('display', 'rupture'))
                overlay.timer = mock.Mock(max_rate=None)
                overlay._hide = mock.Mock()
                for rate in ladder:
                    self.paint_frames(overlay, 48, .009)
                    self.assertEqual(overlay.timer.max_rate, rate)
                    overlay._hide.assert_not_called()
                starts = overlay.timer.start.call_count
                self.paint_frames(overlay, 48, .009)
                self.assertTrue(overlay.budget.omitted)
                overlay._hide.assert_called_once()
                self.assertEqual(overlay.timer.start.call_count, starts)

    def test_an_omitted_crossing_stays_dark_and_the_next_crossing_draws(self):
        display = SimpleNamespace(frame=lambda: SimpleNamespace(origin=SimpleNamespace(x=0, y=0),
                                                                size=SimpleNamespace(width=100, height=100)),
                                  maximumFramesPerSecond=lambda: 120)
        overlay = object.__new__(effects_overlay.EffectsOverlay)
        overlay.fx = SimpleNamespace(id='rupture')
        overlay.player = SimpleNamespace(depart={'crossed_at': None}, arrival=None)
        overlay.box = (0, 0, 100, 100)
        overlay._clock_point = (50, 50)
        overlay._clock_refresh = 120
        overlay.timer = SimpleNamespace(screen=display, max_rate=30, is_alive=lambda: False,
                                        stop=mock.Mock(), start=mock.Mock())
        overlay.budget = design_policy.FrameBudget()
        overlay.budget.bind(120, overlay._budget_key())
        for _ in range(144):
            overlay.budget.observe(.009)
        self.assertTrue(overlay.budget.omitted)
        with mock.patch.object(effects_overlay, 'AppKit', SimpleNamespace(
                NSScreen=SimpleNamespace(screens=lambda: [display]))):
            overlay._run()
            overlay.timer.start.assert_not_called()
            overlay.player.depart = {'crossed_at': None}
            overlay._run()
        overlay.timer.start.assert_called_once()
        self.assertFalse(overlay.budget.omitted)
        self.assertIsNone(overlay.timer.max_rate)

    def test_an_over_budget_surface_omits_that_crossing_and_keeps_effects_on(self):
        # RenderLimit from _show reached _guard, which turned every crossing effect
        # off for the run. It now omits only that crossing's artwork.
        overlay = object.__new__(effects_overlay.EffectsOverlay)
        overlay.disabled = False
        overlay.logger = mock.Mock()
        overlay.cursor = mock.Mock()
        overlay.fx = SimpleNamespace(id='concertina')
        overlay.player = SimpleNamespace(depart=None, arrival=None, busy=True, cursor_snapshot=None,
                                         frames=lambda *args, **kwargs: [mock.Mock()])
        overlay.box = (0, 0, 100, 100)
        overlay.palette, overlay.reduced, overlay.dark, overlay.notch = ['#ffffff'], False, True, None
        overlay.pressure_now = None
        overlay._shake = None
        overlay._sync_cursor = mock.Mock()
        overlay._clock_refresh = 120
        overlay.timer = mock.Mock(max_rate=None, screen=None)
        overlay._hide = mock.Mock()
        overlay._show = mock.Mock(side_effect=design_policy.RenderLimit('drawing surface budget exceeded'))
        overlay.budget = design_policy.FrameBudget()
        overlay._guard(overlay._draw)
        self.assertFalse(overlay.disabled)
        overlay.logger.exception.assert_not_called()
        self.assertEqual(overlay.budget.rate, 0)
        self.assertTrue(overlay.budget.omitted)
        overlay.timer.stop.assert_called()
        overlay._hide.assert_called_once()
        # The same crossing stays dark; a new one binds the budget afresh.
        self.assertFalse(overlay.budget.bind(120, overlay._budget_key()))
        overlay.player.depart = {'crossed_at': None}
        self.assertTrue(overlay.budget.bind(120, overlay._budget_key()))
        self.assertTrue(overlay.budget.rate)

    def test_crossing_into_240_hz_display_removes_an_old_half_rate_cap(self):
        def screen(left, rate):
            frame = SimpleNamespace(origin=SimpleNamespace(x=left, y=0), size=SimpleNamespace(width=100, height=100))
            return SimpleNamespace(frame=lambda: frame, maximumFramesPerSecond=lambda: rate)
        fast, other = screen(0, 360), screen(100, 240)
        overlay = object.__new__(effects_overlay.EffectsOverlay)
        overlay.budget = design_policy.FrameBudget()
        overlay.box = (0, 0, 200, 100)
        overlay._clock_point = (150, 50)
        overlay.timer = SimpleNamespace(screen=fast, max_rate=180, is_alive=lambda: True,
                                        stop=mock.Mock(), start=mock.Mock())
        with mock.patch.object(effects_overlay, 'AppKit', SimpleNamespace(
                NSScreen=SimpleNamespace(screens=lambda: [fast, other]))):
            overlay._run()
        self.assertIs(overlay.timer.screen, other)
        self.assertIsNone(overlay.timer.max_rate)
        self.assertEqual(overlay._clock_refresh, 240)
        overlay.timer.stop.assert_called_once()
        overlay.timer.start.assert_called_once()

    def test_preview_measures_fine_elapsed_work_despite_coarse_cpu_clock(self):
        view = effects_overlay.EffectsCanvas.alloc().initWithFrame_(
            effects_overlay.AppKit.NSMakeRect(0, 0, 80, 40))
        view.painter = lambda *_args: None
        with mock.patch.object(effects_overlay, "AppKit", SimpleNamespace(NSGraphicsContext=SimpleNamespace(
                currentContext=mock.Mock()))), mock.patch.object(effects_overlay.time, "thread_time",
                side_effect=[0.0, .015625] * 240), mock.patch.object(effects_overlay.time, "perf_counter",
                side_effect=[0.0, .004] * 240):
            for _ in range(240):
                view.drawRect_(None)
        self.assertEqual(view.frame_budget.rate, 30)
        view.viewWillMoveToWindow_(None)

    def test_hover_restart_resets_budget_and_respects_positive_floor(self):
        view = effects_overlay.EffectsCanvas.alloc().initWithFrame_(
            effects_overlay.AppKit.NSMakeRect(0, 0, 80, 40))
        view.frame_budget = design_policy.FrameBudget(preview=True)
        loop = SimpleNamespace(hover=lambda _view: None, owns=lambda _view: False)
        hover = previews.TileHover(loop)
        for _ in range(240):
            view.frame_budget.observe(.015625)
        with mock.patch.object(previews, "FrameClock"), mock.patch.object(
                effects_overlay, "reduce_motion", return_value=False), mock.patch.object(
                previews, "on_screen", return_value=True), mock.patch.object(previews.motion, "cross_fade"):
            hover.enter(view)
            self.assertEqual(view.frame_budget.rate, 30)
            for _ in range(240):
                view.frame_budget.observe(.015625)
            hover.sync_clock()
            self.assertEqual(hover.clock.max_rate, 15)
            hover.stop()
            hover.enter(view)
            self.assertEqual(view.frame_budget.rate, 30)
            hover.stop()

    def test_preview_lease_reuses_reservation_and_releases_on_detach(self):
        view = effects_overlay.EffectsCanvas.alloc().initWithFrame_(
            effects_overlay.AppKit.NSMakeRect(0, 0, 80, 40))
        view.painter = lambda *_args: None
        pool = design_policy.SurfacePool()
        with mock.patch.object(design_policy, "SURFACES", pool), mock.patch.object(
                effects_overlay, "AppKit", SimpleNamespace(NSGraphicsContext=SimpleNamespace(currentContext=mock.Mock()))):
            view.drawRect_(None)
            self.assertEqual(pool.used, 102400)
            view.drawRect_(None)
            self.assertEqual(pool.used, 102400)
            lease = weakref.ref(view.surface_lease)
            view.viewWillMoveToWindow_(None)
            gc.collect()
            self.assertEqual(pool.used, 0)
            self.assertIsNone(lease())
            view.drawRect_(None)
            self.assertEqual(pool.used, 102400)
            view.viewWillMoveToWindow_(None)

    def test_preview_error_disables_budget_releases_surface_and_stops_hover(self):
        view = effects_overlay.EffectsCanvas.alloc().initWithFrame_(
            effects_overlay.AppKit.NSMakeRect(0, 0, 80, 40))
        view.painter = mock.Mock(side_effect=design_policy.RenderLimit("budget"))
        failed_painter = view.painter
        view.logger = mock.Mock()
        with mock.patch.object(effects_overlay, "AppKit", SimpleNamespace(NSGraphicsContext=SimpleNamespace(currentContext=mock.Mock()))):
            view.drawRect_(None)
        self.assertIsNone(view.painter)
        self.assertEqual(view.frame_budget.rate, 0)
        self.assertIsNone(view.surface_lease)
        hover = previews.TileHover(mock.Mock())
        hover.target = view
        hover.clock = mock.Mock()
        with mock.patch.object(previews, "on_screen", return_value=True), mock.patch.object(effects_overlay, "reduce_motion", return_value=False):
            hover.sync_clock()
        hover.clock.stop.assert_called_once()
        view.drawRect_(None)
        failed_painter.assert_called_once()

    def test_rejects_invalid_recording_before_touching_core_graphics(self):
        pen = SimpleNamespace(bounds=(0, 0, 10, 10), clip=None,
                              ops=[("fill", [("M", math.inf, 0)], (1, 1, 1, 1), 1, "source-over", "nonzero")])
        with self.assertRaises(design_policy.RenderLimit):
            effects_overlay.replay(None, None, [pen])

    def test_scaled_surface_limit_precedes_panel_allocation(self):
        overlay = object.__new__(effects_overlay.EffectsOverlay)
        overlay.box = (0, 0, 10000, 10000)
        overlay._panel = mock.Mock()
        frame = SimpleNamespace(origin=SimpleNamespace(x=0, y=0), size=SimpleNamespace(width=10000, height=10000))
        screen = SimpleNamespace(frame=lambda: frame, backingScaleFactor=lambda: 2)
        pen = SimpleNamespace(bounds=(0, 0, 10000, 10000), clip=None)
        with mock.patch.object(effects_overlay, "AppKit", SimpleNamespace(NSScreen=SimpleNamespace(screens=lambda: [screen]))):
            with self.assertRaises(design_policy.RenderLimit):
                overlay._show([pen])
        overlay._panel.assert_not_called()

    def _overlay_on(self, width, height, scale=2):
        overlay = object.__new__(effects_overlay.EffectsOverlay)
        overlay.box = (0, 0, width, height)
        overlay._extents = overlay._placed = {}
        overlay.panels = {}
        overlay._work = {}
        overlay._panel = mock.Mock(side_effect=lambda key: overlay.panels.setdefault(
            key, (mock.Mock(isVisible=mock.Mock(return_value=False)), mock.Mock())))
        frame = SimpleNamespace(origin=SimpleNamespace(x=0, y=0), size=SimpleNamespace(width=width, height=height))
        screen = SimpleNamespace(frame=lambda: frame, backingScaleFactor=lambda: scale)
        appkit = SimpleNamespace(NSScreen=SimpleNamespace(screens=lambda: [screen]), NSMakeRect=lambda *a: a)
        return overlay, mock.patch.object(effects_overlay, "AppKit", appkit)

    def test_fans_on_opposite_edges_get_a_backing_each_under_the_budget(self):
        # One backing across both fans of a 1728x1084 display at 2x is 41.6 MiB; each fan alone is far less.
        overlay, appkit = self._overlay_on(1728, 1084)
        pens = [SimpleNamespace(bounds=(1659, 289, 1728, 687), clip=None),
                SimpleNamespace(bounds=(0, 191, 69, 784), clip=None)]
        with appkit:
            overlay._show(pens)
        self.assertEqual(sorted(overlay._extents), [(0, 0), (0, 1)])
        total = sum(design_policy.surface_bytes(r - l, b - t, 2, 2) for l, t, r, b in overlay._extents.values())
        self.assertLess(total, design_policy.SURFACE_BYTES // 2)
        painted = []
        for key, (_panel, view) in overlay.panels.items():
            overlay._paint = mock.Mock()
            view.painter(None, 1, 1)
            painted.append((key, overlay._paint.call_args.args[1]))
        self.assertEqual([len(own) for _, own in painted], [1, 1])
        self.assertIsNot(painted[0][1][0], painted[1][1][0])

    def test_each_fan_keeps_its_panel_as_the_other_ends(self):
        overlay, appkit = self._overlay_on(1728, 1084)
        right = SimpleNamespace(bounds=(1659, 289, 1728, 687), clip=None)
        left = SimpleNamespace(bounds=(0, 191, 69, 784), clip=None)
        with appkit:
            overlay._show([right, left])
            held = dict(overlay._extents)
            overlay._show([SimpleNamespace(bounds=(1701, 300, 1728, 680), clip=None)])
            self.assertEqual(list(overlay._extents), [(0, 0)])
            self.assertEqual(overlay._extents[(0, 0)], held[(0, 0)])

    def test_the_second_fan_keeps_its_slot_when_the_first_ends(self):
        overlay, appkit = self._overlay_on(1728, 1084)
        right = SimpleNamespace(bounds=(1659, 289, 1728, 687), clip=None)
        left = SimpleNamespace(bounds=(0, 191, 69, 784), clip=None)
        with appkit:
            overlay._show([right, left])
            held = dict(overlay._extents)
            overlay._show([SimpleNamespace(bounds=(0, 250, 40, 700), clip=None)])
            self.assertEqual(list(overlay._extents), [(0, 1)])
            self.assertEqual(overlay._extents[(0, 1)], held[(0, 1)])

    def test_overlapping_pens_share_one_backing(self):
        self.assertEqual(design_policy.backing_groups([(0, 0, 10, 10), (5, 5, 20, 20), (30, 0, 40, 10)]),
                         [((0, 0, 20, 20), [0, 1]), ((30, 0, 40, 10), [2])])
        self.assertEqual(design_policy.backing_groups([(0, 0, 10, 10), (20, 0, 30, 10), (5, 0, 25, 10)]),
                         [((0, 0, 30, 10), [0, 1, 2])])

    def test_native_replay_overrun_reconfigures_then_stops_clock(self):
        for rate in (30, 0):
            overlay = object.__new__(effects_overlay.EffectsOverlay)
            overlay.budget = SimpleNamespace(rate=rate, observe=mock.Mock(return_value=True))
            overlay.timer = mock.Mock()
            overlay._hide = mock.Mock()
            overlay._frame_elapsed = .003
            overlay._remaining_paints = {(0, 0)}
            with mock.patch.object(effects_overlay.Quartz, "CGContextTranslateCTM"), mock.patch.object(effects_overlay, "replay"):
                overlay._paint(None, [], (0, 0))
            overlay.timer.stop.assert_called_once()
            if rate:
                self.assertEqual(overlay.timer.max_rate, 30)
                overlay.timer.start.assert_called_once()
            else:
                overlay.timer.start.assert_not_called()
                overlay._hide.assert_called_once()

    def test_custom_classic_style_uses_shared_overlay(self):
        overlay = object.__new__(effects_overlay.EffectsOverlay)
        overlay.disabled = False
        for style in ("glow", "beam"):
            self.assertTrue(overlay.wanted({"glow": True, "glow_style": style,
                                           "glow_colour": custom_colours.make(["#112233", "#aabbcc"])}))


if __name__ == "__main__":
    unittest.main()
