import unittest

from core import screen_identification as identify, ways
from core.return_edge import Rect
from win_app.desktop_portal import _match_rectangles
from win_app.effect_overlay_x11 import dispatch


class ScreenIdentificationTests(unittest.TestCase):
    def test_labels_follow_display_keys_not_position_or_dictionary_order(self):
        displays = {"2": Rect(-1600, 0, 1600, 900), "0": Rect(0, 0, 1920, 1080),
                    "1": Rect(0, -1440, 2560, 1440)}
        self.assertEqual([(key, label) for key, label, _ in identify.screens(displays)],
                         [("2", "3"), ("0", "1"), ("1", "2")])
        tile = {"x": 0, "y": 0, "w": 320, "h": 240,
                "displays": {key: {"x": r.x, "y": r.y, "w": r.width, "h": r.height}
                             for key, r in displays.items()}}
        self.assertEqual([identify.label(frame["display"]) for frame in ways._display_frames(tile)],
                         ["2", "3", "1"])

    def test_map_offsets_do_not_change_screen_identity(self):
        tile = {"x": 0, "y": 0, "w": 200, "h": 100,
                "displays": {"0": {"x": 0, "y": 0, "w": 100, "h": 100},
                             "1": {"x": 100, "y": 0, "w": 100, "h": 100}},
                "display_offsets": {"0": {"x": 300, "y": -100}}}
        self.assertEqual([(frame["x"], identify.label(frame["display"]))
                          for frame in ways._display_frames(tile)], [(300, "1"), (100, "2")])

    def test_empty_desktop_and_named_display_keys(self):
        self.assertEqual(identify.screens({}), [])
        self.assertEqual(identify.label("HDMI-1"), "HDMI-1")

    def test_conflict_messages_use_the_same_number_as_the_map(self):
        for region in ({"kind": "edge", "side": "right", "display": "0"},
                       {"kind": "corner", "corner": "top_left", "display": "0"}):
            zone = {"peer": "peer", **region}
            self.assertIn("screen 1 of this PC", ways.clash({"peers": [], "zones": [zone, dict(zone)]}, "this PC"))

    def test_badge_is_centred_inside_negative_origin_and_small_screens(self):
        self.assertEqual(identify.badge(Rect(-1920, -1080, 1920, 1080)), (-1040, -620, 160, 160))
        self.assertEqual(identify.badge(Rect(0, 0, 80, 60)), (10, 0, 60, 60))

    def test_physical_enumeration_is_matched_to_qt_order_across_scales(self):
        physical = {"0": Rect(0, 0, 3840, 2160), "1": Rect(-1920, 0, 1920, 1080)}
        qt = [Rect(-1920, 0, 1920, 1080), Rect(0, 0, 1920, 1080)]
        matched = _match_rectangles(qt, list(physical.values()))
        self.assertEqual([next(label for _, label, r in identify.screens(physical) if r == rect)
                          for rect in matched], ["2", "1"])

    def test_xwayland_command_preserves_keys_rectangles_and_appearance(self):
        class Identifier:
            def show(self, displays, *, dark):
                self.displays, self.dark = displays, dark

        identifier = Identifier()
        dispatch({"op": "identify_screens", "displays": {"1": [-1920, 0, 1920, 1080],
                  "0": [0, 0, 3840, 2160]}, "dark": False}, None, None, None, identifier=identifier)
        self.assertEqual(identifier.displays, {"1": Rect(-1920, 0, 1920, 1080),
                                               "0": Rect(0, 0, 3840, 2160)})
        self.assertFalse(identifier.dark)


if __name__ == "__main__":
    unittest.main()
