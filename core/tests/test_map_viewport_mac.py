"""Exercise the native map adapter without launching a window server."""

import copy
import math
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core import map_viewport, ways
from core.map_viewport import MapViewport
from core.tests.app_methods import load_methods


Canvas = load_methods(
    "mac_app/diagram.py",
    "AtlasCanvas",
    [
        "_map",
        "fit_map",
        "_zoom_at",
        "scrollWheel_",
        "magnifyWithEvent_",
        "_viewport_zoomed",
        "_is_locked",
        "_nearest_side",
        "_recentre_side",
        "_is_centred",
        "_can_recentre_tile",
        "_show_recentre",
        "recentre_selected",
    ],
    {"math": math, "core_ways": ways, "map_viewport": map_viewport},
)


class MacMapViewportTests(unittest.TestCase):
    def setUp(self):
        self.canvas = Canvas()
        self.canvas.viewport = MapViewport()
        self.canvas.INSET = 14
        self.canvas.dragging = self.canvas.segment_drag = None
        self.canvas.bounds = lambda: SimpleNamespace(size=SimpleNamespace(width=720, height=260))
        self.canvas._draw = Mock()
        self.canvas.convertPoint_fromView_ = lambda point, _: point

    def test_fit_and_zoom_at_pointer(self):
        for count in (1, 2, 6, 30):
            with self.subTest(count=count):
                canvas = self.canvas
                canvas.tiles = {str(i): dict(x=i % 6 * 1500, y=i // 6 * 1300,
                                             w=800 + i % 2 * 500, h=600 + i % 3 * 200)
                                for i in range(count)}
                before = copy.deepcopy(canvas.tiles)
                frames, scale = canvas._map()
                for x, y, w, h in frames.values():
                    self.assertGreaterEqual(x, 14 - 1e-8)
                    self.assertGreaterEqual(y, 45 - 1e-8)
                    self.assertLessEqual(x + w, 706 + 1e-8)
                    self.assertLessEqual(y + h, 215 + 1e-8)
                x, y, w, h = frames["0"]
                anchor = SimpleNamespace(x=x + w / 2, y=y + h / 2)
                event = SimpleNamespace(locationInWindow=lambda: anchor,
                                        scrollingDeltaY=lambda: 36,
                                        hasPreciseScrollingDeltas=lambda: True,
                                        magnification=lambda: .25)
                canvas.scrollWheel_(event)
                zoomed, zoomed_scale = canvas._map()
                zx, zy, zw, zh = zoomed["0"]
                self.assertAlmostEqual(zx + zw / 2, anchor.x)
                self.assertAlmostEqual(zy + zh / 2, anchor.y)
                self.assertAlmostEqual(zoomed_scale / scale, math.exp(.2))
                canvas.magnifyWithEvent_(event)
                self.assertAlmostEqual(canvas._map()[1] / zoomed_scale, 1.25)
                self.assertEqual(canvas.tiles, before)
                canvas.fit_map()
                self.assertEqual(canvas._map(), (frames, scale))

    def test_drag_keeps_zoomed_coordinates_frozen(self):
        canvas = self.canvas
        canvas.tiles = {"one": dict(x=0, y=0, w=160, h=100),
                        "two": dict(x=160, y=0, w=160, h=100)}
        canvas._map()
        canvas.viewport.zoom_at(400, 140, 720, 260, .4)
        frames, scale = canvas._map()
        x, y, _, _ = frames["one"]
        canvas.dragging = {"scale": scale, "map_x": x, "map_y": y}
        canvas.tiles["two"]["x"] += 17
        after, after_scale = canvas._map()
        self.assertAlmostEqual(after["two"][0] - frames["two"][0], 17 * scale)
        self.assertEqual(after_scale, scale)
        self.assertEqual(after["one"], frames["one"])
        canvas.dragging = None
        canvas._map()
        self.assertEqual(canvas.viewport.zoom, 1)

    def test_recentre_resets_zoom_for_unlocked_and_locked_tiles(self):
        canvas = self.canvas
        canvas.read_only = False
        canvas.own_id = "one"
        canvas.selected = "two"
        canvas.fixed_machine_id = None
        canvas.on_layout_change = Mock()
        locked = {"two": False}
        canvas.locked_at = lambda peer, display=None: locked.get(peer, False)
        canvas.tiles = {"one": dict(x=0, y=0, w=160, h=100),
                        "two": dict(x=180, y=40, w=160, h=100)}
        canvas._map()
        canvas.viewport.zoom_at(400, 140, 720, 260, -0.5)
        self.assertTrue(canvas._show_recentre())
        self.assertTrue(canvas.recentre_selected())
        self.assertEqual(canvas.viewport.zoom, 1.0)
        self.assertEqual(canvas.viewport.pan, (0.0, 0.0))
        self.assertEqual(canvas.tiles["two"]["x"], 160)
        self.assertEqual(canvas.tiles["two"]["y"], 0)
        canvas.on_layout_change.assert_called_once()

        # Locked and off-centre: Recentre hides when not zoomed, and fits zoom without moving when zoomed.
        canvas.on_layout_change.reset_mock()
        canvas.tiles["two"] = dict(x=180, y=40, w=160, h=100)
        locked["two"] = True
        canvas._map()
        self.assertFalse(canvas._show_recentre())
        canvas.viewport.zoom_at(400, 140, 720, 260, -0.5)
        self.assertTrue(canvas._show_recentre())
        self.assertTrue(canvas.recentre_selected())
        self.assertEqual(canvas.viewport.zoom, 1.0)
        self.assertEqual(canvas.viewport.pan, (0.0, 0.0))
        self.assertEqual(canvas.tiles["two"], dict(x=180, y=40, w=160, h=100))
        canvas.on_layout_change.assert_not_called()
