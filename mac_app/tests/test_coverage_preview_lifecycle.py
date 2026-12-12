"""Preview clocks release ownership and stop work when their views disappear."""

import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import AppKit
import previews


class PreviewLifecycleTests(unittest.TestCase):
    def test_page_stop_releases_every_player_and_a_stale_tick_cannot_restart_it(self):
        controller = NS(cfg=NS(crossing=dict(notch_after_ms=1200)))
        loop = previews.PreviewLoop(controller)
        loop.clock = Mock()
        players = []
        for _ in range(2):
            feed = NS(level=1, crossing=NS(touching=True))
            renderer = Mock()
            players.append(NS(feed=feed, renderer=renderer, started_at=10, update=Mock()))
        loop.players = players
        loop.running = True
        loop.stop()
        loop.stop()
        loop._tick()
        self.assertFalse(loop.running)
        loop.clock.stop.assert_called_once_with()
        loop.clock.start.assert_not_called()
        for player in players:
            self.assertIsNone(player.started_at)
            self.assertEqual(player.feed.level, 0)
            self.assertFalse(player.feed.crossing.touching)
            player.renderer._hide.assert_called_once_with()
            player.renderer.timer.stop.assert_called_once_with()
            player.update.assert_not_called()

    def test_hover_transfer_stops_the_old_clock_and_restores_the_old_tile_still(self):
        loop = NS(hover=Mock(), owns=lambda _view: False)
        hover = previews.TileHover(loop)
        first, second = Mock(playing_since=None), Mock(playing_since=None)
        clocks = [Mock(max_rate=30), Mock(max_rate=30)]
        with patch.object(previews, 'FrameClock', side_effect=clocks), \
             patch.object(previews.effects_overlay, 'reduce_motion', return_value=False), \
             patch.object(previews.time, 'monotonic', return_value=10), \
             patch.object(previews.motion, 'cross_fade'):
            hover.enter(first)
            hover.enter(second)
            self.assertIsNone(first.playing_since)
            first.setNeedsDisplay_.assert_called_once_with(True)
            clocks[0].stop.assert_called_once_with()
            self.assertIs(hover.target, second)
            hover.leave(first)
            clocks[1].stop.assert_not_called()
            hover.leave(second)
        clocks[1].stop.assert_called_once_with()
        self.assertIsNone(hover.current)
        self.assertIsNone(hover.target)
        self.assertIsNone(hover.clock)
        self.assertIsNone(second.playing_since)
        loop.hover.assert_called_with(None)

    def test_hidden_occluded_and_scrolled_out_views_do_not_consume_preview_frames(self):
        window = NS(isVisible=lambda: True, occlusionState=lambda: AppKit.NSWindowOcclusionStateVisible)
        view = NS(window=lambda: window, isHiddenOrHasHiddenAncestor=lambda: False,
                  visibleRect=lambda: AppKit.NSMakeRect(0, 0, 10, 10))
        self.assertTrue(previews.on_screen(view))
        window.occlusionState = lambda: 0
        self.assertFalse(previews.on_screen(view))
        window.occlusionState = lambda: AppKit.NSWindowOcclusionStateVisible
        view.visibleRect = lambda: AppKit.NSMakeRect(0, 0, 10, 0)
        self.assertFalse(previews.on_screen(view))
        view.visibleRect = lambda: AppKit.NSMakeRect(0, 0, 10, 10)
        view.isHiddenOrHasHiddenAncestor = lambda: True
        self.assertFalse(previews.on_screen(view))
