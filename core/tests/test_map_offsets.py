"""A computer's displays draw inside its labelled frame, and nothing overlaps another computer.

Each computer has one display, and both carry a display offset kept
from an older layout (DESK-WIN11 {x:-70, y:52}, the laptop {x:-98, y:0}). The map drew those
displays as unlabelled boxes apart from, and over, the labelled frames.
"""

import copy
import unittest

from core import ways
from core.tests.test_crossing_state import OWN, A, settings


def single_display_layout():
    return {
        A: {"x": 160, "y": 0, "w": 160, "h": 100, "name": "DESK-WIN11",
            "displays": {"0": {"x": 0, "y": 0, "w": 1024, "h": 768}},
            "display_offsets": {"0": {"x": -70, "y": 52}}},
        OWN: {"x": 0, "y": 0, "w": 160, "h": 100, "name": "Studio-Laptop",
              "displays": {"0": {"x": 0, "y": 0, "w": 1728, "h": 1117, "mm_w": 344, "mm_h": 223}},
              "display_offsets": {"0": {"x": -98, "y": 0}},
              "display_picture": {"0": {"x": 0, "y": 0, "w": 344, "h": 223}}},
    }


def box(rect):
    return tuple(rect[key] for key in ("x", "y", "w", "h"))


def inside(inner, outer, slack=1e-9):
    return (inner["x"] >= outer["x"] - slack and inner["y"] >= outer["y"] - slack
            and inner["x"] + inner["w"] <= outer["x"] + outer["w"] + slack
            and inner["y"] + inner["h"] <= outer["y"] + outer["h"] + slack)


class MapOffsets(unittest.TestCase):
    def test_each_lone_display_is_exactly_its_labelled_frame(self):
        for peer, tile in single_display_layout().items():
            with self.subTest(peer=peer):
                frames = ways._display_frames(tile)
                self.assertEqual(len(frames), 1)
                self.assertEqual(box(frames[0]), box(tile))

    def test_no_display_or_frame_overlaps_another_computer(self):
        layout = single_display_layout()
        for peer, tile in layout.items():
            for other, other_tile in layout.items():
                if other == peer:
                    continue
                targets = [other_tile] + ways._display_frames(other_tile)
                for frame in [tile] + ways._display_frames(tile):
                    for target in targets:
                        with self.subTest(peer=peer, other=other, frame=box(frame), target=box(target)):
                            self.assertFalse(ways._overlaps(frame, target))

    def test_the_two_computers_still_meet_where_their_frames_meet(self):
        layout = single_display_layout()
        mac, rig = ways._display_frames(layout[OWN])[0], ways._display_frames(layout[A])[0]
        self.assertEqual(ways._rect_contact(mac, rig)[0], "right")
        held = settings()
        held["layout"] = layout
        result = ways.compile_layout(held, copy.deepcopy(layout), capable={OWN, A}, platform="mac", now=100)
        self.assertTrue(result["accepted"])
        self.assertTrue([zone for zone in result["settings"]["zones"] if zone["kind"] in ("edge", "part")])

    def test_several_displays_without_offsets_fill_their_frame(self):
        tile = {"x": 10, "y": 20, "w": 300, "h": 100,
                "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080},
                             "1": {"x": 1920, "y": 0, "w": 1920, "h": 1080}}}
        frames = ways._display_frames(tile)
        self.assertEqual(len(frames), 2)
        for frame in frames:
            self.assertTrue(inside(frame, tile))

    def test_a_placed_screen_of_several_still_moves_on_its_own(self):
        tile = {"x": 0, "y": 0, "w": 200, "h": 100,
                "displays": {"0": {"x": 0, "y": 0, "w": 100, "h": 100},
                             "1": {"x": 100, "y": 0, "w": 100, "h": 100}},
                "display_offsets": {"1": {"x": 40, "y": 60}}}
        moved = next(frame for frame in ways._display_frames(tile) if frame["display"] == "1")
        self.assertEqual(box(moved), (140, 60, 100, 100))

    def test_offline_peer_keeps_its_last_reported_size(self):
        held = settings()
        held["layout"] = single_display_layout()
        # The peer's own picture omits its tile while it is away: its last real displays stay.
        arriving = {OWN: copy.deepcopy(held["layout"][OWN])}
        kept = ways.retain_held_peer_tiles(held, arriving, held["layout"])
        self.assertEqual(kept[A]["displays"], {"0": {"x": 0, "y": 0, "w": 1024, "h": 768}})
        derived = ways.derive_layout(held)
        self.assertEqual(derived[A]["displays"], {"0": {"x": 0, "y": 0, "w": 1024, "h": 768}})
        self.assertEqual(box(ways._display_frames(derived[A])[0]), box(held["layout"][A]))


if __name__ == "__main__":
    unittest.main()
