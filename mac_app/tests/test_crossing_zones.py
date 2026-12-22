"""The Mac's crossing engine with zones for several machines (WIRE.md section 8): each push says
which machine its zone leads to, zones are checked corners first, then edges, then thirds, then
the notch, and a machine with no side can still be reached by its corner or the notch."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from crossing import CrossingEngine

BOUNDS = (0, 0, 1728, 1117)
RIGHT_X, LEFT_X, TOP_Y = 1727.0, 0.0, 0.0
A, B, C = "machine-a", "machine-b", "machine-c"


def peer(ident, side):
    return {"id": ident, "side": side}


def engine(peers, zones, **overrides):
    crossing = {"resistance_px": 0, "block_while_dragging": True}
    crossing.update(overrides)
    return CrossingEngine.from_zones(crossing, zones, peers)


def push(machine, x, y, dx, dy, notch_range=None, displays=None):
    return machine.feed(x, y, dx, dy, BOUNDS, 1.0, notch_range, False, displays)


class EachZoneSaysItsMachine(unittest.TestCase):
    def test_two_corners_on_one_edge_both_arm_for_the_same_machine(self):
        machine = engine([peer(A, "right")], [
            {"peer": A, "kind": "corner", "corner": "top_right", "edge": "right"},
            {"peer": A, "kind": "corner", "corner": "bottom_right", "edge": "right"},
        ])
        self.assertEqual({way.corner for way in machine.ways}, {"top_right", "bottom_right"})
        self.assertEqual(push(machine, RIGHT_X, 2.0, 20, -20).peer, A)
        self.assertEqual(push(machine, RIGHT_X, 1114.0, 20, 20).peer, A)

    def test_two_machines_on_two_edges_each_take_their_own_push(self):
        machine = engine([peer(A, "right"), peer(B, "left")],
                         [{"peer": A, "kind": "edge"}, {"peer": B, "kind": "edge"}])
        right = push(machine, RIGHT_X, 500.0, 20, 0)
        self.assertTrue(right.crossed)
        self.assertEqual((right.peer, right.edge, right.mac_edge), (A, "left", "right"))
        left = push(machine, LEFT_X, 500.0, -20, 0)
        self.assertTrue(left.crossed)
        self.assertEqual((left.peer, left.edge, left.mac_edge), (B, "right", "left"))

    def test_two_machines_share_one_edge_by_thirds(self):
        machine = engine([peer(A, "right"), peer(B, "right")], [
            {"peer": A, "kind": "part", "parts": ["start"]},
            {"peer": B, "kind": "part", "parts": ["end"]},
        ])
        self.assertEqual(push(machine, RIGHT_X, 100.0, 20, 0).peer, A)
        self.assertEqual(push(machine, RIGHT_X, 1000.0, 20, 0).peer, B)
        middle = push(machine, RIGHT_X, 560.0, 20, 0)
        self.assertFalse(middle.crossed)
        self.assertIsNone(middle.peer)

    def test_a_corner_wins_over_another_machines_edge(self):
        machine = engine([peer(A, "right"), peer(B, "top")], [
            {"peer": A, "kind": "edge"},
            {"peer": B, "kind": "corner", "corner": "top_right", "edge": "right"},
        ])
        step = push(machine, RIGHT_X, 2.0, 20, -20)
        self.assertTrue(step.crossed)
        self.assertEqual((step.peer, step.via), (B, "corner"))
        straight = push(machine, RIGHT_X, 2.0, 20, 0)
        self.assertEqual((straight.peer, straight.via), (A, "edge"))

    def test_a_machine_with_no_side_is_reached_by_its_corner_but_never_by_an_edge(self):
        zones = [{"peer": A, "kind": "edge"}, {"peer": A, "kind": "corner", "corner": "bottom_left", "edge": "left"}]
        self.assertFalse(push(engine([peer(A, "")], zones), LEFT_X, 500.0, -20, 0).crossed)
        corner = push(engine([peer(A, "")], zones), LEFT_X, 1115.0, -20, 20)
        self.assertEqual((corner.crossed, corner.peer), (True, A))

    def test_the_notch_leads_to_its_own_machine(self):
        machine = engine([peer(A, "right"), peer(B, "top")], [{"peer": A, "kind": "edge"}, {"peer": B, "kind": "notch"}])
        step = push(machine, 860.0, TOP_Y, 0, -20, notch_range=(800.0, 920.0))
        self.assertEqual((step.crossed, step.peer, step.via), (True, B, "notch"))

    def test_zones_that_are_off_or_name_a_machine_left_out_are_not_armed(self):
        machine = engine([peer(A, "right"), peer(B, "left")], [
            {"peer": A, "kind": "edge", "off": True},
            {"peer": B, "kind": "edge"},
            {"peer": C, "kind": "edge"},
        ])
        self.assertFalse(push(machine, RIGHT_X, 500.0, 20, 0).crossed)
        self.assertTrue(machine.armed)
        self.assertEqual(machine.peers, {B})

    def test_a_machine_not_in_use_keeps_its_zones_but_does_not_arm_them(self):
        machine = engine([peer(A, "right"), {**peer(B, "left"), "in_use": False}], [
            {"peer": A, "kind": "edge"}, {"peer": B, "kind": "edge"},
        ])
        self.assertEqual(machine.peers, {A})
        self.assertEqual(push(machine, LEFT_X, 500.0, -20, 0).crossed, False)

    def test_nothing_in_use_is_not_armed(self):
        machine = engine([peer(A, "right")], [{"peer": A, "kind": "edge", "off": True}])
        self.assertFalse(machine.armed)

    def test_each_edge_with_nothing_beyond_its_display_is_a_wall_for_its_own_machine(self):
        # Two displays side by side, the right one shorter: below it, the left display's right edge
        # is not exposed, and the right display's own bottom is.
        displays = [(0, 0, 1000, 1117), (1000, 0, 1728, 600)]
        machine = engine([peer(A, "right"), peer(B, "bottom")],
                         [{"peer": A, "kind": "edge"}, {"peer": B, "kind": "edge"}])
        step = push(machine, 1727.0, 300.0, 20, 0, displays=displays)
        self.assertEqual((step.crossed, step.peer), (True, A))
        under = push(machine, 1500.0, 599.0, 0, 20, displays=displays)
        self.assertEqual((under.crossed, under.peer), (True, B))


class OneMachineAsBefore(unittest.TestCase):
    def test_the_old_settings_still_build_an_engine_whose_steps_name_no_machine(self):
        machine = CrossingEngine(methods=("edge",), edge="right", resistance_px=0)
        step = push(machine, RIGHT_X, 500.0, 20, 0)
        self.assertTrue(step.crossed)
        self.assertIsNone(step.peer)
        self.assertEqual(machine.edge, "right")


class ZeroWidthAndKeepPointerHereTests(unittest.TestCase):
    def test_leftover_zero_width_zones_0_33_100_do_not_arm_or_cross(self):
        zones = [
            {"peer": A, "kind": "edge", "side": "right", "contact_span": span}
            for span in (
                [0.0, 0.0],
                [0.33, 0.33],
                [0.3333, 0.3333],
                [1.0, 1.0],
                [0.0, 0.0001],
                [0.3333, 0.3334],
                [0.9999, 1.0],
            )
        ]
        machine = engine([peer(A, "right")], zones)
        self.assertFalse(machine.armed)
        self.assertEqual(machine.peers, set())
        for y in (0.0, 368.6, 372.3, 558.0, 1116.0):
            step = push(machine, RIGHT_X, y, 25, 0)
            self.assertFalse(step.crossed)
            self.assertFalse(step.hold)

    def test_edge_level_keep_pointer_here_blocks_right_edge_and_allows_other_edges(self):
        zones = [
            {"peer": A, "kind": "edge", "side": "right"},
            {"peer": A, "kind": "edge", "side": "right", "contact_span": [0.0, 0.0]},
            {"peer": A, "kind": "edge", "side": "right", "contact_span": [0.33, 0.33]},
            {"peer": A, "kind": "edge", "side": "right", "contact_span": [1.0, 1.0]},
            {"kind": "hold", "side": "right"},
            {"peer": B, "kind": "edge", "side": "left"},
        ]
        machine = engine([peer(A, "right"), peer(B, "left")], zones)
        self.assertEqual(machine.peers, {B})
        for y, dy in ((0.0, -20), (0.0, 0), (372.0, 0), (558.0, 0), (1116.0, 0), (1116.0, 20)):
            step = push(machine, RIGHT_X, y, 25, dy)
            self.assertFalse(step.crossed)
            self.assertFalse(step.hold)
        push(machine, LEFT_X, 558.0, -RIGHT_X, 0)
        left_step = push(machine, LEFT_X, 558.0, -25, 0)
        self.assertTrue(left_step.crossed)
        self.assertEqual(left_step.peer, B)

        config_held = CrossingEngine.from_config({
            "methods": ["edge"],
            "edge": "right",
            "corner": "top_right",
            "resistance_px": 0,
            "block_while_dragging": True,
            "edge_modes": {"right": "hold"},
        })
        self.assertFalse(config_held.armed)
        self.assertFalse(push(config_held, RIGHT_X, 0.0, 25, 0).crossed)
        self.assertFalse(push(config_held, RIGHT_X, 372.0, 25, 0).crossed)
        self.assertFalse(push(config_held, RIGHT_X, 1116.0, 25, 0).crossed)

    def test_keep_pointer_here_blocks_corner_on_either_touching_edge_and_sideless_peer(self):
        top_edge_corner_right_hold = engine([peer(A, "right")], [
            {"peer": A, "kind": "corner", "corner": "top_right", "edge": "top"},
            {"kind": "hold", "side": "right"},
        ])
        self.assertFalse(top_edge_corner_right_hold.armed)
        self.assertEqual(top_edge_corner_right_hold.peers, set())
        self.assertFalse(push(top_edge_corner_right_hold, RIGHT_X, 2.0, 20, -20).crossed)

        right_edge_corner_top_hold = engine([peer(A, "right")], [
            {"peer": A, "kind": "corner", "corner": "top_right"},
            {"kind": "hold", "side": "top"},
        ])
        self.assertFalse(right_edge_corner_top_hold.armed)
        self.assertEqual(right_edge_corner_top_hold.peers, set())
        self.assertFalse(push(right_edge_corner_top_hold, RIGHT_X, 2.0, 20, -20).crossed)

        for held_side in ("left", "bottom"):
            sideless = engine([peer(A, "")], [
                {"peer": A, "kind": "corner", "corner": "bottom_left"},
                {"kind": "hold", "side": held_side},
            ])
            self.assertFalse(sideless.armed, held_side)
            self.assertEqual(sideless.peers, set(), held_side)
            self.assertFalse(push(sideless, LEFT_X, 1115.0, -20, 20).crossed, held_side)

        displays = [(0, 0, 1000, 1000), (1000, 0, 2000, 1000)]
        scoped_held = engine([peer(A, "right")], [
            {"peer": A, "kind": "corner", "corner": "top_right", "edge": "top"},
            {"kind": "hold", "display": "1", "side": "right"},
        ])
        self.assertFalse(scoped_held.feed(1999.0, 1.0, 20, -20, (0, 0, 2000, 1000), 1.0, displays=displays).crossed)
        scoped_open = engine([peer(A, "right")], [
            {"peer": A, "kind": "corner", "corner": "top_right", "edge": "top"},
            {"kind": "hold", "display": "0", "side": "right"},
        ])
        self.assertTrue(scoped_open.feed(1999.0, 1.0, 20, -20, (0, 0, 2000, 1000), 1.0, displays=displays).crossed)

        config_corner = CrossingEngine.from_config({
            "methods": ["corner"],
            "edge": "right",
            "corner": "top_right",
            "resistance_px": 0,
            "block_while_dragging": True,
            "edge_modes": {"top": "hold"},
        })
        self.assertFalse(config_corner.armed)
        self.assertFalse(push(config_corner, RIGHT_X, 2.0, 20, -20).crossed)


if __name__ == "__main__":
    unittest.main()
