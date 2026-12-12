"""Notch feedback event, failure and timer lifecycle without drawing or presentation."""

from contextlib import ExitStack
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import notch_beam
import notch_island


class NotchFeedbackLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.controller = NS(cfg=NS(crossing=dict(notch_after_ms=1200, glow_colour='sunset')),
                             crossing=NS(touching=False), crossing_pressure_now=Mock(return_value=.5))
        self.logger = Mock()
        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.object(notch_island, 'FrameClock', side_effect=lambda *_args: Mock()))
        self.now = 10.0
        stack.enter_context(patch.object(notch_island.time, 'monotonic', side_effect=lambda: self.now))
        self.reduced = False
        stack.enter_context(patch.object(notch_island.AppKit, 'NSWorkspace', NS(
            sharedWorkspace=lambda: NS(accessibilityDisplayShouldReduceMotion=lambda: self.reduced))))

    def test_notch_events_preserve_crossing_time_and_ignore_unrelated_or_disabled_updates(self):
        for cls in (notch_island.NotchIsland, notch_beam.NotchBeam):
            with self.subTest(style=cls.__name__):
                renderer = cls(self.controller, self.logger)
                renderer._draw = Mock()
                renderer.held = .7
                renderer.update('unrelated')
                renderer._draw.assert_not_called()
                renderer.update('cross')
                self.assertEqual(renderer.cross_at, self.now)
                self.assertEqual(renderer.held, 0)
                renderer.update('tick')
                self.assertEqual(renderer._draw.call_count, 2)
                if isinstance(renderer, notch_beam.NotchBeam):
                    self.assertEqual(renderer.flare, 1)
                    self.assertGreater(renderer.cross_travel, 0)
                else:
                    self.assertGreater(renderer.kick, 0)
                renderer.disabled = True
                renderer.update('pressure')
                self.assertEqual(renderer._draw.call_count, 2)

    def test_renderer_failure_stops_polling_hides_feedback_and_disables_further_drawing(self):
        renderer = notch_island.NotchIsland(self.controller, self.logger)
        renderer.panel = Mock()
        renderer.visible = True
        renderer._draw = Mock(side_effect=RuntimeError('Synthetic drawing failure'))
        renderer._tick(None)
        self.assertTrue(renderer.disabled)
        self.assertFalse(renderer.visible)
        renderer.panel.orderOut_.assert_called_once_with(None)
        self.logger.exception.assert_called_once()
        renderer._tick(None)
        renderer._draw.assert_called_once_with()
        self.assertGreaterEqual(renderer.timer.stop.call_count, 2)

    def test_geometry_changes_rebuild_feedback_but_repeated_show_reuses_its_panel(self):
        renderer = notch_island.NotchIsland(self.controller, self.logger)
        renderer._build = Mock(side_effect=lambda _geometry: setattr(renderer, 'panel', Mock()))
        with patch.object(notch_island, 'notch_geometry', return_value=None):
            self.assertFalse(renderer._show())
        renderer._build.assert_not_called()
        with patch.object(notch_island, 'notch_geometry', return_value=(600, 800, 900, 32)):
            self.assertTrue(renderer._show())
            first = renderer.panel
            self.assertTrue(renderer._show())
            self.assertIs(renderer.panel, first)
            renderer._build.assert_called_once_with((600, 800, 900, 32))
        with patch.object(notch_island, 'notch_geometry', return_value=(500, 700, 900, 32)):
            self.assertTrue(renderer._show())
        self.assertEqual(renderer._build.call_count, 2)
        renderer._hide()
        self.assertFalse(renderer.visible)
        self.assertIsNone(renderer.target)

    def test_pressure_starts_the_clock_and_rest_hides_feedback_after_the_settle_delay(self):
        renderer = notch_island.NotchIsland(self.controller, self.logger)
        renderer.panel = Mock()
        renderer.visible = True
        renderer.timer.is_alive.return_value = False
        renderer._draw_moving, renderer._draw_reduced = Mock(), Mock()
        renderer._draw()
        renderer._draw_moving.assert_called_once()
        renderer.timer.start.assert_called_once_with()
        self.reduced = True
        self.controller.crossing_pressure_now.return_value = 0
        renderer._draw()
        renderer._draw_reduced.assert_called_once_with(0)
        self.assertEqual(renderer.rest_at, self.now)
        self.now += .7
        renderer._draw()
        self.assertFalse(renderer.visible)
        renderer.panel.orderOut_.assert_called_once_with(None)
        renderer.timer.stop.assert_called_once_with()

    def test_beam_without_pressure_never_starts_a_clock_or_builds_a_panel(self):
        self.controller.crossing_pressure_now.return_value = 0
        renderer = notch_beam.NotchBeam(self.controller, self.logger)
        renderer._show = Mock()
        renderer._draw()
        self.assertIsNone(renderer.drawn_at)
        renderer._show.assert_not_called()
        renderer.timer.start.assert_not_called()
