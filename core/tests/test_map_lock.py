
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import map_viewport, ways
from core.map_viewport import LOCK_SIZE, MapViewport, lock_box, map_height, names_top, room
from core.tests.app_methods import load_methods

SCREENS = {"0": dict(x=0, y=0, w=1920, h=1080), "1": dict(x=1920, y=0, w=1920, h=1080)}


class Placement(unittest.TestCase):
    def test_a_lock_sits_centred_under_the_names(self):
        top, fits = names_top(200, 100, 28, 20, True)
        self.assertTrue(fits)
        x, y, width, height = lock_box((10, 20, 200, 100), 20 + top + 28)
        self.assertEqual((width, height), (LOCK_SIZE, LOCK_SIZE))
        self.assertAlmostEqual(x + width / 2, 110, delta=.5)
        self.assertGreaterEqual(y, 20 + top + 28)
        self.assertLessEqual(y + height, 120)

    def test_a_small_tile_keeps_its_names_where_they_were_and_has_no_lock(self):
        for width, height in ((40, 100), (200, 70)):
            top, fits = names_top(width, height, 28, 20, True)
            self.assertFalse(fits)
            self.assertEqual(top, max(2.0, (height - 20 - 28) / 2))
        self.assertIsNone(lock_box((0, 0, 40, 100), 40))
        self.assertIsNone(lock_box((0, 0, 200, 70), 40))
        self.assertIsNone(lock_box((0, 0, 200, 100), 40, taken=[(90, 50, 16, 16)]))

    def test_the_map_grows_with_the_page_within_its_limits(self):
        self.assertEqual([map_height(value) for value in (300, 617, 5000)], [288, 383, 520])

    def test_a_wide_map_leaves_room_and_a_narrow_one_keeps_its_screens_large(self):
        self.assertEqual(room(380, 288)[0], 12)
        self.assertGreaterEqual(room(963, 383)[0], 90)
        self.assertGreaterEqual(room(963, 383)[1], 45)


class MacMap(unittest.TestCase):
    def setUp(self):
        self.placed = {}

        def place(canvas, rows, is_locked, boxes=None):
            self.placed = {row[:2]: (boxes[row[:2]], bool(is_locked(*row[:2]))) for row in rows}

        cls = load_methods("mac_app/diagram.py", "AtlasCanvas", [
            "_map", "_padlock_frames", "_lock_boxes", "place_padlocks", "padlock_pressed", "_screen_label",
            "_screen_name", "_shows_lock", "_is_screen_locked", "_is_locked", "_locked"],
            {"core_ways": ways, "map_viewport": map_viewport, "identify_screens": __import__(
                "core.identify_screens", fromlist=["identify_screens"]), "RESIZE_GRIP": 16, "SCREEN_NAMES": 30.0,
             })
        tools = patch.dict(sys.modules, edge_tools=SimpleNamespace(place_tile_padlocks=place))
        tools.start()
        self.addCleanup(tools.stop)
        self.canvas = canvas = cls()
        canvas.viewport, canvas.INSET, canvas.dragging = MapViewport(), 14.0, None
        canvas.tiles = {"own": dict(x=0, y=0, w=384, h=108, displays=SCREENS), "peer": dict(x=384, y=0, w=172, h=111)}
        canvas.labels, canvas.states, canvas.screen_names = {"own": "This Mac", "peer": "PC"}, {}, {}
        canvas.read_only, canvas.arranging, canvas.easy_mode = False, True, True
        canvas._grip_box = lambda key: None
        canvas.setNeedsDisplay_ = canvas.announce = Mock()
        self.locked = set()
        canvas.locked_at = lambda computer, display: (computer, display) in self.locked
        canvas.on_screen_lock = lambda *key: self.locked.symmetric_difference_update({key})
        self.size(963, 383)

    def size(self, width, height):
        self.canvas.bounds = lambda: SimpleNamespace(size=SimpleNamespace(width=width, height=height))

    def test_every_screen_has_a_lock_under_its_name_in_easy_and_advanced(self):
        for advanced in (False, True):
            self.canvas.advanced_edges = advanced
            self.canvas.place_padlocks()
            self.assertEqual(set(self.placed), {("own", "0"), ("own", "1"), ("peer", "0")})
            frames = {row[:2]: row[4] for row in self.canvas._padlock_frames()}
            for key, (box, _locked) in self.placed.items():
                x, y, width, height = frames[key]
                self.assertAlmostEqual(box[0] + box[2] / 2, x + width / 2, delta=1)
                self.assertLessEqual(box[1] + box[3], y + height)
                self.assertGreater(box[1], y + 30)

    def test_pressing_locks_then_unlocks(self):
        for expected in (True, False):
            self.canvas.padlock_pressed("own", "1")
            self.assertEqual(self.placed["own", "1"][1], expected)

    def test_a_small_tile_has_no_lock_and_says_to_use_the_menu(self):
        self.size(300, 150)
        self.locked.add(("own", "0"))
        self.canvas.place_padlocks()
        self.assertIsNone(self.placed["own", "0"][0])
        self.assertTrue(self.canvas._locked("own", "0"))
        self.canvas.announce.assert_called_with("This screen is locked. Right-click it to unlock it.")

    def test_a_map_that_cannot_lock_shows_none(self):
        self.canvas.on_screen_lock = None
        self.canvas.place_padlocks()
        self.assertEqual({box for box, _ in self.placed.values()}, {None})

    def test_the_mac_map_leaves_room_around_the_screens(self):
        frames, _scale = self.canvas._map()
        self.assertGreaterEqual(min(frame[0] for frame in frames.values()), 90)
        self.assertGreaterEqual(963 - max(frame[0] + frame[2] for frame in frames.values()), 90)


class MacWindow(unittest.TestCase):
    def test_the_mac_map_height_follows_the_window(self):
        crossing_page = SimpleNamespace(MAP_FLOOR=190.0, MAP_HEIGHT=300.0, DECK_ROOM=200.0)
        cls = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow", ["_fit_crossing_stage"],
                           {"crossing_page": crossing_page, "CROSSING_STAGE_PINNED_TOP": 16,
                            "map_viewport": map_viewport})
        for view, wanted in ((617, 383), (440, 288), (1400, 520)):
            with self.subTest(view=view):
                window, held = cls(), [288.0]
                height = SimpleNamespace(constant=lambda: held[0], setPriority_=Mock(),
                                         setConstant_=lambda value: held.__setitem__(0, value))
                size = SimpleNamespace(bounds=lambda: SimpleNamespace(size=SimpleNamespace(height=view)))
                window.crossing_page = SimpleNamespace(
                    frame=SimpleNamespace(isHidden=lambda: False), map_height=height, grouped_panels={})
                window.page, window.page_host = "crossing", size
                window.crossing_stage_host = SimpleNamespace(
                    fittingSize=lambda: SimpleNamespace(height=0), edgeInsets=lambda: SimpleNamespace(top=16),
                    superview=lambda: size)
                window.atlas_legend, window.window = Mock(), Mock()
                window.crossing_stage_width = SimpleNamespace(constant=lambda: 900)
                window._pin_crossing_stage = Mock()
                window._fit_crossing_stage()
                self.assertEqual(held[0], wanted)

    def test_the_mac_says_what_matching_did_under_the_button(self):
        crossing_state = SimpleNamespace(match_real_sizes=object())
        cls = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow", ["_match_real_sizes"],
                           {"crossing_state": crossing_state, "SettingsError": ValueError})
        for accepted, words, tone in ((True, "This Mac, Screen 1: size worked out from the resolution.", "ink_2"),
                                      (False, "would change the arrangement", "fault")):
            window = cls()
            window._flush = window._load_ways = window._show_arrangement = window._say = Mock()
            window._crossing_args = lambda: {}
            window.atlas_canvas = SimpleNamespace(screen_caption=lambda machine, display: "This Mac, Screen 1")
            window.controller = SimpleNamespace(crossing_event=lambda *_a, **_k: dict(
                accepted=accepted, changed=accepted, reason="", sizes={"by_resolution": [["own", "0"]]}))
            window.crossing_page = SimpleNamespace(show_match_note=Mock())
            window._match_real_sizes()
            self.assertIn(words, window.crossing_page.show_match_note.call_args.args[0])
            self.assertEqual(window._say.call_args.args[1], tone)


if __name__ == "__main__":
    unittest.main()
