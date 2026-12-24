
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import capture_portal
import desktop_portal
import portal_edges
from core import return_edge
from core.return_edge import Rect

ONE = {"0": Rect(0, 0, 1280, 800)}
STAGGERED = {"0": Rect(0, 0, 1920, 1080), "1": Rect(1920, 300, 1920, 1080)}

CORNERED = dict(STAGGERED, **{"2": Rect(300, 1080, 1620, 1080)})


class EdgesTest(unittest.TestCase):
    def test_gnome_offers_the_whole_of_every_outer_edge_and_every_corner(self):
        for displays in (ONE, {"0": Rect(0, 0, 960, 600)}, STAGGERED):
            with self.subTest(displays=displays):
                edges = portal_edges.Edges(displays, "gnome")
                self.assertEqual(edges.kept, {})
                self.assertTrue(edges.crosses("0", "left") and edges.crosses("0", "top"))
                self.assertTrue(all(edges.corner_crosses(key, corner) for key in displays
                                    for corner in return_edge.CORNERS))
        self.assertTrue(portal_edges.Edges(ONE, "gnome").crosses("0", "right", (0.0, 33 / 800)))

    def test_kde_cannot_cross_on_an_edge_partly_beside_another_screen(self):
        edges = portal_edges.Edges(STAGGERED, "kde")
        self.assertFalse(edges.crosses("0", "right"))
        self.assertFalse(edges.crosses("1", "left"))
        self.assertEqual(edges.kept, {("0", "right"): [(0.0, 300 / 1080)], ("1", "left"): [(780 / 1080, 1.0)]})
        self.assertTrue(edges.crosses("0", "left"))
        edges = portal_edges.Edges(CORNERED, "kde")
        self.assertEqual([corner for corner in return_edge.CORNERS if not edges.corner_crosses("0", corner)],
                         ["bottom_right"])

    def test_the_answers_agree_with_the_barriers_the_portal_is_given(self):
        for desktop in ("", "gnome", "kde"):
            for displays in (ONE, STAGGERED, CORNERED):
                edges = portal_edges.Edges(displays, desktop)
                for display in displays:
                    for side in return_edge.EDGES:
                        placed = capture_portal.barriers([return_edge.ReturnEdge(side, display=display)],
                                                         list(displays.values()), whole_edges=desktop == "kde",
                                                         display_map=displays)
                        self.assertEqual(edges.crosses(display, side), bool(placed), (desktop, display, side))

    def test_a_screen_the_desktop_has_not_described_is_not_ruled_out(self):
        edges = portal_edges.Edges({}, "gnome")
        self.assertTrue(edges.crosses("0", "right", (0.0, 0.01)) and edges.corner_crosses("0", "top_left"))

    def test_a_screen_waiting_for_its_size_is_unknown_and_does_not_block_its_neighbour(self):
        for desktop in ("gnome", "kde"):
            for size in ((0, 0), (0, 800), (1280, 0)):
                with self.subTest(desktop=desktop, size=size):
                    with mock.patch.object(desktop_portal, "_screens", [ONE["0"], Rect(1280, 0, *size)]):
                        edges = portal_edges.Edges(desktop_portal.display_map(), desktop)
                    self.assertTrue(edges.corner_crosses("1", "top_left"))
                    self.assertTrue(edges.crosses("0", "right"))
                    self.assertEqual(edges.kept, {})


class CurrentEdgesTest(unittest.TestCase):
    def test_the_desktop_decides_which_edges_are_kept(self):
        for name, kept in (("ubuntu:GNOME", set()), ("KDE", {("0", "right"), ("1", "left")})):
            with self.subTest(desktop=name), \
                 mock.patch.object(desktop_portal, "display_map", return_value=STAGGERED), \
                 mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": name}):
                edges = portal_edges.current()
                self.assertEqual(set(edges.kept), kept)
                self.assertTrue(edges.corner_crosses("0", "top_left"))


if __name__ == "__main__":
    unittest.main()
