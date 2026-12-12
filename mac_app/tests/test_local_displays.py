"""Crossings between this Mac's own displays: passive geometry, debounce, mutual exclusion with
own_screens_resistance, and EffectsOverlay dispatch across all 1.6 styles and custom colours."""

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import crossing
from core import custom_colours, effects, surprise
from core.return_edge import Rect
from core.tests.app_methods import load_methods
import desktop_mac
import local_displays

try:
    import effects_overlay as _REAL_OVERLAY
except ImportError:  # pragma: no cover - non-PyObjC environments test real methods via AST loader
    _REAL_OVERLAY = None

# A 3440x1440 primary with a 1920x1080 display below it, shifted right, as Quartz reports them.
STACKED = [(0, 0, 3440, 1440), (1074, 1440, 1920, 1080)]
# A 1920x1080 left display beside a taller 2560x1440 right display whose top sits above y=0.
SIDE_BY_SIDE = [(0, 0, 1920, 1080), (1920, -360, 2560, 1440)]
# Three displays in a row for multi-seam debounce checks.
THREE_WIDE = [(0, 0, 1000, 1000), (1000, 0, 1000, 1000), (2000, 0, 1000, 1000)]


class CrossingGeometryTest(unittest.TestCase):
    def test_sliding_down_onto_the_display_below(self):
        found = local_displays.crossing_between((2000, 1438), (2004, 1441), STACKED)
        self.assertEqual(found, ((2004, 1439), "bottom", (2004, 1441), "top"))

    def test_sliding_back_up(self):
        found = local_displays.crossing_between((1500, 1442), (1500, 1438), STACKED)
        self.assertEqual(found, ((1500, 1440), "top", (1500, 1438), "bottom"))

    def test_sliding_right_onto_a_taller_display(self):
        found = local_displays.crossing_between((1918, 20), (1921, 20), SIDE_BY_SIDE)
        self.assertEqual(found, ((1919, 20), "right", (1921, 20), "left"))

    def test_sliding_left_off_a_taller_display_clamps_to_the_edge_it_left(self):
        found = local_displays.crossing_between((1922, 1070), (1919, 1070), SIDE_BY_SIDE)
        self.assertEqual(found, ((1920, 1070), "left", (1919, 1070), "right"))

    def test_moving_within_one_display_is_not_a_crossing(self):
        self.assertIsNone(local_displays.crossing_between((100, 100), (140, 120), STACKED))

    def test_a_warp_onto_another_display_is_not_a_crossing(self):
        # An arrival from another machine or a switch puts the pointer there in one jump.
        self.assertIsNone(local_displays.crossing_between((100, 100), (2000, 2000), STACKED))

    def test_no_previous_point_or_a_point_off_every_display(self):
        self.assertIsNone(local_displays.crossing_between(None, (2000, 2000), STACKED))
        self.assertIsNone(local_displays.crossing_between((10, 1430), (10, 1445), STACKED))

    def test_non_finite_coordinates_are_ignored(self):
        self.assertIsNone(local_displays.crossing_between((float("nan"), 500), (1921, 500), SIDE_BY_SIDE))
        self.assertIsNone(local_displays.crossing_between((1918, 500), (1921, float("inf")), SIDE_BY_SIDE))


class LocalDisplayWatcherTest(unittest.TestCase):
    def _watcher(self, displays=STACKED, *, enabled=lambda: True, suppressed=None, debounce_s=0.15):
        self.now = 100.0
        self.cursor = (2000, 1438)
        self.fired = []
        self.logger = mock.Mock()
        watcher = local_displays.LocalDisplayWatcher(
            lambda *args: self.fired.append(args),
            enabled,
            self.logger,
            suppressed=suppressed,
            debounce_s=debounce_s,
            active_suppress_s=0.25,
            clock=lambda: self.now,
            cursor_position=lambda: self.cursor,
            monitors_provider=lambda: [Rect(*d) for d in displays],
        )
        watcher._read_displays()
        return watcher

    def test_passive_crossing_fires_without_hold_or_event_tap(self):
        watcher = self._watcher()
        watcher._moved(None)
        self.assertEqual(self.fired, [])
        self.cursor = (2004, 1441)
        watcher._moved(None)
        self.assertEqual(self.fired, [((2004, 1439), "bottom", (2004, 1441), "top")])

    def test_debounce_suppresses_same_seam_jitter_but_allows_other_seams_and_later_slides(self):
        watcher = self._watcher(displays=THREE_WIDE, debounce_s=0.15)
        self.cursor = (998, 500)
        watcher._moved(None)
        self.cursor = (1002, 500)
        watcher._moved(None)
        self.assertEqual(len(self.fired), 1)

        # Jitter back across the same seam within debounce_s is dropped.
        self.now += 0.05
        self.cursor = (998, 500)
        watcher._moved(None)
        self.assertEqual(len(self.fired), 1)

        # Crossing back after debounce_s expires fires again.
        self.now += 0.15
        self.cursor = (1002, 500)
        watcher._moved(None)
        self.assertEqual(len(self.fired), 2)

        # Sliding immediately onto a different seam (display 1 -> 2) is not blocked by seam 0-1.
        self.now += 0.02
        self.cursor = (1998, 500)
        watcher._moved(None)
        self.cursor = (2002, 500)
        watcher._moved(None)
        self.assertEqual(len(self.fired), 3)
        self.assertEqual(self.fired[-1][1], "right")

    def test_mutual_exclusion_with_own_screens_resistance_prevents_double_fire(self):
        resistance_on = [True]
        watcher = self._watcher(suppressed=lambda: resistance_on[0])
        self.cursor = (2000, 1438)
        watcher._moved(None)
        self.cursor = (2004, 1441)
        watcher._moved(None)
        self.assertEqual(self.fired, [])

        # Turning resistance off after a move across the seam does not fire a stale phantom crossing.
        resistance_on[0] = False
        watcher._moved(None)
        self.assertEqual(self.fired, [])

        # Subsequent natural slide fires normally.
        self.cursor = (2004, 1438)
        watcher._moved(None)
        self.assertEqual(len(self.fired), 1)

    def test_note_active_crossing_suppresses_follow_up_event_from_warp(self):
        watcher = self._watcher()
        self.cursor = (2000, 1438)
        watcher._moved(None)
        watcher.note_active_crossing()

        # Post-warp cursor read arrives on the other display 10ms later: suppressed, no double-fire.
        self.now += 0.01
        self.cursor = (2004, 1445)
        watcher._moved(None)
        self.assertEqual(self.fired, [])

        # After cooldown elapses, the next real slide fires cleanly.
        self.now += 0.30
        self.cursor = (2004, 1438)
        watcher._moved(None)
        self.assertEqual(len(self.fired), 1)

    def test_stop_removes_appkit_monitors_and_observer(self):
        fake_appkit = SimpleNamespace(
            NSEventMaskMouseMoved=1,
            NSEventMaskLeftMouseDragged=2,
            NSEventMaskRightMouseDragged=4,
            NSEventMaskOtherMouseDragged=8,
            NSApplicationDidChangeScreenParametersNotification="screens-changed",
            NSOperationQueue=SimpleNamespace(mainQueue=lambda: "main-queue"),
            NSEvent=mock.Mock(
                addGlobalMonitorForEventsMatchingMask_handler_=mock.Mock(return_value="global-mon"),
                addLocalMonitorForEventsMatchingMask_handler_=mock.Mock(return_value="local-mon"),
            ),
            NSNotificationCenter=SimpleNamespace(
                defaultCenter=mock.Mock(return_value=mock.Mock(
                    addObserverForName_object_queue_usingBlock_=mock.Mock(return_value="obs-1"),
                ))
            ),
        )
        watcher = self._watcher()
        with mock.patch.object(local_displays, "AppKit", fake_appkit):
            watcher.start()
            self.assertEqual(watcher.monitors, ["global-mon", "local-mon"])
            self.assertEqual(watcher.observer, "obs-1")
            watcher.stop()
        fake_appkit.NSEvent.removeMonitor_.assert_any_call("global-mon")
        fake_appkit.NSEvent.removeMonitor_.assert_any_call("local-mon")
        fake_appkit.NSNotificationCenter.defaultCenter().removeObserver_.assert_called_once_with("obs-1")
        self.assertEqual(watcher.monitors, [])
        self.assertIsNone(watcher.observer)


class _Controller:
    def __init__(self, style="glow", on=True, colour="colourful", resistance=False):
        self.cfg = SimpleNamespace(crossing=dict(
            crossing.DEFAULT_CROSSING,
            glow_style=style,
            glow_colour=colour,
            local_displays=on,
            own_screens_resistance=resistance,
        ))

    def _current_desktop_bounds(self):
        return (0.0, 0.0, 3440.0, 2520.0)


def _palette_for_ast(name):
    custom = custom_colours.palette(name)
    if custom is not None:
        return custom
    if name in effects.PACK_IDS:
        return list(effects.pack(name)[1])
    return ["#00c2ff", "#ff4d94", "#ffd166"]


def _build_overlay(controller, monitors):
    if _REAL_OVERLAY is not None:
        overlay = _REAL_OVERLAY.EffectsOverlay(controller, mock.Mock())
        overlay.timer = mock.Mock()
        overlay.timer.is_alive.return_value = False
        overlay._notch = mock.Mock(return_value=None)
        mock.patch.object(overlay, "_draw").start()
        return overlay

    ns = {
        "time": time,
        "random": __import__("random"),
        "crossing": crossing,
        "desktop_mac": SimpleNamespace(
            monitors=lambda: monitors,
            capture_pointer=lambda: None,
        ),
        "effects": effects,
        "custom_colours": custom_colours,
        "surprise": surprise,
        "palette": _palette_for_ast,
        "style_is_effect": lambda style: style in effects.EFFECT_IDS,
        "reduce_motion": lambda: False,
        "dark_appearance": lambda: True,
    }
    ns["region_of"] = lambda via, mac_edge, region, box: {
        "kind": via or "edge", "edge": mac_edge,
        "x": region[0] - box[0], "y": region[1] - box[1], "w": region[2], "h": region[3],
    }

    def _display_at(point, box):
        x, y = point
        for r in monitors:
            if r.x <= x < r.x + r.width and r.y <= y < r.y + r.height:
                return (r.x, r.y, r.x + r.width, r.y + r.height)
        return box

    ns["display_at"] = _display_at
    overlay_type = load_methods(
        "mac_app/effects_overlay.py",
        "EffectsOverlay",
        [
            "wanted", "wanted_switch", "wanted_local", "wanted_own_screen",
            "local_crossing", "_local_crossing",
            "own_screen", "_own_screen",
            "switched", "_switched",
            "_prepare_cursor", "_begin", "_display", "_guard", "_fail",
        ],
        ns,
    )
    overlay = overlay_type()
    overlay.controller = controller
    overlay.logger = mock.Mock()
    overlay.player = effects.Player()
    overlay.cursor = SimpleNamespace(finish=lambda: None, active=False)
    overlay._pending_cursor_snapshot = None
    overlay._surprise_last_style = None
    overlay.disabled = False
    overlay.fx = None
    overlay.palette = None
    overlay.reduced = False
    overlay.dark = True
    overlay.notch = None
    overlay.box = None
    overlay.displays = []
    overlay.pressure_now = None
    overlay._clock_point = None
    overlay.timer = mock.Mock()
    overlay.timer.is_alive.return_value = False
    overlay._notch = mock.Mock(return_value=None)
    overlay._hide = mock.Mock()
    overlay._run = mock.Mock(side_effect=lambda: overlay.timer.start())
    return overlay


class OverlayLocalCrossingTest(unittest.TestCase):
    def setUp(self):
        self.monitors = [Rect(*display) for display in STACKED]
        if _REAL_OVERLAY is not None:
            mock.patch.object(_REAL_OVERLAY.desktop_mac, "monitors",
                              return_value=self.monitors).start()
            self.addCleanup(mock.patch.stopall)

    def _overlay(self, controller):
        return _build_overlay(controller, self.monitors)

    def test_wanted_local_requires_switch_glow_and_no_own_screens_resistance(self):
        overlay = self._overlay(_Controller())
        self.assertTrue(overlay.wanted_local(overlay.controller.cfg.crossing))
        self.assertFalse(overlay.wanted_local(dict(overlay.controller.cfg.crossing, local_displays=False)))
        self.assertFalse(overlay.wanted_local(dict(overlay.controller.cfg.crossing, glow=False)))
        self.assertFalse(overlay.wanted_local(dict(overlay.controller.cfg.crossing, own_screens_resistance=True)))
        overlay.disabled = True
        self.assertFalse(overlay.wanted_local(overlay.controller.cfg.crossing))

    def test_wanted_own_screen_covers_all_styles_and_custom_colours(self):
        custom_val = custom_colours.make(["#ff3366", "#33aaff"], angle=45)
        self.assertTrue(custom_colours.valid(custom_val))
        for style in ("glow", "beam", "rupture"):
            overlay = self._overlay(_Controller(style=style, colour=custom_val, resistance=True))
            self.assertTrue(overlay.wanted_own_screen(overlay.controller.cfg.crossing))
            self.assertFalse(overlay.wanted_own_screen(dict(overlay.controller.cfg.crossing, glow=False)))

    def test_departure_where_it_left_and_arrival_where_it_landed(self):
        overlay = self._overlay(_Controller(style="rupture"))
        overlay.local_crossing((2004, 1439), "bottom", (2004, 1441), "top")
        depart, arrival = overlay.player.depart, overlay.player.arrival
        self.assertIsNotNone(depart["crossed_at"])
        self.assertEqual((depart["region"]["edge"], depart["display"]), ("bottom", (0, 0, 3440, 1440)))
        self.assertEqual((arrival["edge"], arrival["at"], arrival["display"]),
                         ("top", (2004, 1441), (1074, 1440, 1920, 1080)))
        self.assertIs(overlay.fx, effects.effect("rupture"))
        overlay.timer.start.assert_called()
        self.assertFalse(overlay.disabled)

    def test_glow_and_beam_play_as_design_previews_with_locator_arrival(self):
        for style in ("glow", "beam"):
            with self.subTest(style=style):
                overlay = self._overlay(_Controller(style=style))
                overlay.local_crossing((2004, 1439), "bottom", (2004, 1441), "top")
                self.assertIs(overlay.fx, effects.preview_effect(style))
                # Glow and Beam have no arrival of their own: the ring shows where the pointer landed.
                self.assertIs(overlay.player.arrival["fx"], effects.LOCATOR)

    def test_every_style_draws_frames_on_landing_display(self):
        for style in ("glow", "beam", "aperture") + effects.EFFECT_IDS:
            with self.subTest(style=style):
                overlay = self._overlay(_Controller(style=style))
                overlay.local_crossing((2004, 1439), "bottom", (2004, 1441), "top")
                later = overlay.player.depart["crossed_at"] + 0.04
                pens = overlay.player.frames(later, overlay.fx, (3440.0, 2520.0, "mac"),
                                             overlay.palette, False, True)
                clips = {getattr(pen, "clip", None) for pen in pens}
                self.assertIn((1074, 1440, 2994, 2520), clips, style)

    def test_custom_colour_applies_to_local_crossing_and_own_screen_push(self):
        custom_val = custom_colours.make(["#ff3366", "#33aaff"], angle=45)
        expected_palette = custom_colours.palette(custom_val)
        self.assertIsNotNone(expected_palette)
        for style in ("glow", "beam", "rupture"):
            with self.subTest(style=style):
                overlay = self._overlay(_Controller(style=style, colour=custom_val, resistance=True))
                overlay.own_screen("bottom", 0.5, False, (2004, 1439), resistance_px=120,
                                   source_display=(0, 0, 3440, 1440))
                self.assertEqual(overlay.palette, expected_palette)
                self.assertIs(overlay.fx, effects.preview_effect(style))
                self.assertIsNotNone(overlay.player.depart)
                self.assertIsNone(overlay.player.depart["crossed_at"])
                self.assertEqual(overlay.player.depart["at"], (2004, 1439))
                self.assertIsNotNone(overlay.pressure_now)

                overlay.own_screen("bottom", 1.0, True, (2004, 1439), resistance_px=120,
                                   source_display=(0, 0, 3440, 1440),
                                   landing=(2004, 1444), entry_edge="top")
                self.assertIsNotNone(overlay.player.depart["crossed_at"])
                self.assertIsNone(overlay.pressure_now)
                self.assertEqual(overlay.player.arrival["at"], (2004, 1444))
                self.assertEqual(overlay.player.arrival["edge"], "top")
                self.assertEqual(overlay.player.arrival["display"], (1074, 1440, 1920, 1080))
                if style in ("glow", "beam"):
                    self.assertIs(overlay.player.arrival["fx"], effects.LOCATOR)
                self.assertFalse(overlay.disabled)

    def test_local_crossing_after_switched_does_not_keep_stale_locator_fx(self):
        overlay = self._overlay(_Controller(style="glow"))
        overlay.fx = effects.LOCATOR
        overlay.player.arrival = {"method": "switch", "at": (100, 100), "edge": "left",
                                  "started": time.monotonic(), "switch": True,
                                  "display": (0, 0, 3440, 1440), "fx": effects.LOCATOR}
        overlay.local_crossing((2004, 1439), "bottom", (2004, 1441), "top")
        self.assertIs(overlay.fx, effects.preview_effect("glow"))


class ArrivalPointCenterTest(unittest.TestCase):
    def test_default_center_false_preserves_edge_arrival(self):
        bounds = (0, 0, 1728, 1117)
        self.assertEqual(crossing.CrossingEngine.arrival_point("left", 0.5, bounds), (2.0, 558.0))
        self.assertEqual(crossing.arrival_point("left", 0.5, bounds), (2.0, 558.0))

    def test_center_true_lands_at_bounds_or_selected_display_centre(self):
        bounds = (0, 0, 1920, 1080)
        self.assertEqual(crossing.arrival_point("left", 0.1, bounds, center=True), (960.0, 540.0))

        # Multi-display stacked: bottom arrival selects display 1 (1074..2994, 1440..2520).
        displays = [(0, 0, 3440, 1440), (1074, 1440, 2994, 2520)]
        union = (0, 0, 3440, 2520)
        self.assertEqual(
            crossing.arrival_point("bottom", 0.5, union, displays=displays, center=True),
            (2034.0, 1980.0),
        )
        # Explicit target display with or without side centres on that display.
        self.assertEqual(
            crossing.arrival_point("right", 0.2, union, displays=displays, display="1", side="left", center=True),
            (2034.0, 1980.0),
        )
        self.assertEqual(
            crossing.arrival_point(None, None, union, displays=displays, display="1", center=True),
            (2034.0, 1980.0),
        )
        # Shortcut switch (edge=None, no target display) centres on the primary display.
        self.assertEqual(
            crossing.arrival_point(None, None, union, displays=displays, center=True),
            (1720.0, 720.0),
        )


if __name__ == "__main__":
    unittest.main()
