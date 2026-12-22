import unittest
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core.return_edge import (CROSS, HOLD, PASS, Rect, ReturnEdge, _normalised_span,
                              arrival_position, edge_offset, landing_monitor, union)


class FakeClock:
    def __init__(self, now=0.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


# A 1080p monitor hanging off the left of a 1440p primary, so the bounding box
# starts at x=-1920 and the primary is not its origin.
LEFT = Rect(-1920, 200, 1920, 1080)
PRIMARY = Rect(0, 0, 2560, 1440)
ARRANGEMENT = [PRIMARY, LEFT]
BOUNDS = union(ARRANGEMENT)


class GeometryTests(unittest.TestCase):
    def test_union_spans_a_negative_origin(self):
        self.assertEqual(BOUNDS, Rect(-1920, 0, 4480, 1440))
        self.assertEqual(BOUNDS.right, 2559)
        self.assertEqual(BOUNDS.bottom, 1439)

    def test_offset_is_measured_along_the_edge_against_the_bounding_box(self):
        self.assertAlmostEqual(edge_offset(BOUNDS, "left", (-1920, 720)), 0.5)
        self.assertAlmostEqual(edge_offset(BOUNDS, "top", (-1920 + 1120, 0)), 0.25)
        self.assertEqual(edge_offset(BOUNDS, "right", (2559, 99999)), 1.0)

    def test_last_display_pixel_round_trips_at_the_end_of_its_edge(self):
        display = Rect(0, 0, 8, 8)
        offset = edge_offset(display, "bottom", (7, 7))

        self.assertEqual(offset, 0.875)
        self.assertEqual(arrival_position([display], "top", offset,
                                          display="peer", side="bottom",
                                          display_map={"peer": display}), (7, 7))

    def test_landing_monitor_treats_bottom_pixel_as_inside_its_inclusive_span(self):
        top = Rect(0, 0, 100, 100)
        lower_left = Rect(-100, 100, 100, 100)

        self.assertEqual(landing_monitor([lower_left, top], "left", 99), top)

    def test_normalised_span_clamps_floating_point_noise_at_one(self):
        span = _normalised_span((0.25, 1.0000000000000002))

        self.assertEqual(span, (0.25, 1.0))
        self.assertIsNone(_normalised_span((0.0, 1.01)))

    def test_arrival_lands_on_the_monitor_owning_each_edge(self):
        # The offset is taken against the whole box, and lands on the outermost monitor spanning
        # that point: the left monitor for most of the left edge, the primary above it, where the
        # primary's own left edge is the wall.
        self.assertEqual(arrival_position(ARRANGEMENT, "left", 0.5), (-1920, 720))
        # The very end of an edge lands LANDING_CLEAR_PX in, clear of the edge and corner beside it.
        self.assertEqual(arrival_position(ARRANGEMENT, "left", 0.0), (0, 10))
        # right: the primary, at its last pixel column.
        self.assertEqual(arrival_position(ARRANGEMENT, "right", 0.5), (2559, 720))
        # top: 10% of 4480 from x=-1920 is over the left monitor, whose top is exposed at y=200.
        self.assertEqual(arrival_position(ARRANGEMENT, "top", 0.1), (-1472, 200))
        self.assertEqual(arrival_position(ARRANGEMENT, "top", 0.75), (1440, 0))
        # bottom: the primary reaches y=1439; the left monitor stops at 1279.
        self.assertEqual(arrival_position(ARRANGEMENT, "bottom", 1.0), (2549, 1439))

    def test_arrival_can_target_a_named_display_side(self):
        displays = {"panel-right": Rect(100, 0, 100, 100)}
        self.assertEqual(arrival_position([Rect(0, 0, 100, 100), displays["panel-right"]],
                                          "left", 0.5, display="panel-right", side="right",
                                          display_map=displays), (199, 50))

    def test_1440p_and_1080p_screens_round_trip_at_top_and_bottom_alignment(self):
        source = Rect(0, 0, 2560, 1440)
        target = Rect(0, 0, 1920, 1080)
        cases = (("top", (0.0, 0.75), 720),
                 ("bottom", (0.25, 1.0), 360))
        for alignment, source_span, target_y in cases:
            with self.subTest(alignment=alignment):
                forward = ReturnEdge("right", resistance_px=1, clock=FakeClock(), display="source",
                                     target_display="target", target_side="left",
                                     contact_span=source_span, target_span=(0.0, 1.0))
                outgoing = forward.feed([source], (source.right, 720), 1, 0,
                                        display_map={"source": source})
                self.assertEqual((outgoing.action, outgoing.edge), (CROSS, "left"))
                landed = arrival_position([target], outgoing.edge, outgoing.offset,
                                          outgoing.display, outgoing.side, {"target": target})
                self.assertEqual(landed, (target.x, target_y))

                backward = ReturnEdge("left", resistance_px=1, clock=FakeClock(), display="target",
                                      target_display="source", target_side="right",
                                      contact_span=(0.0, 1.0), target_span=source_span)
                returned = backward.feed([target], landed, -1, 0, display_map={"target": target})
                self.assertEqual((returned.action, returned.edge), (CROSS, "right"))
                home = arrival_position([source], returned.edge, returned.offset,
                                        returned.display, returned.side, {"source": source})
                self.assertEqual(home, (source.right, 720))


class PressureTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.edge = ReturnEdge("left", resistance_px=120, clock=self.clock)

    def feed(self, pointer, dx, dy=0, after=0.0):
        self.clock.advance(after)
        return self.edge.feed(ARRANGEMENT, pointer, dx, dy)

    def test_movement_away_from_the_edge_passes_through(self):
        self.assertEqual(self.feed((-1000, 500), -40).action, PASS)
        self.assertEqual(self.feed((-1920, 500), 5).action, PASS)
        self.assertEqual(self.edge.pressure, 0.0)

    def test_display_zone_holds_and_crosses_at_an_internal_seam(self):
        clock = FakeClock()
        left, right = Rect(0, 0, 100, 100), Rect(100, 0, 100, 100)
        edge = ReturnEdge("right", resistance_px=10, clock=clock, display="left")
        first = edge.feed([left, right], (99, 50), 6, 0, display_map={"left": left, "right": right})
        self.assertEqual((first.action, first.position), (HOLD, (99, 50)))
        second = edge.feed([left, right], (99, 50), 6, 0, display_map={"left": left, "right": right})
        self.assertEqual((second.action, second.edge, second.offset), (CROSS, "left", 0.5))

    def test_crossing_returns_the_receiving_display_and_side(self):
        clock = FakeClock()
        left, right = Rect(0, 0, 100, 100), Rect(100, 0, 100, 100)
        edge = ReturnEdge("right", resistance_px=10, clock=clock, display="left",
                          target_display="panel-right", target_side="left")
        edge.feed([left, right], (99, 50), 6, 0, display_map={"left": left, "right": right})
        result = edge.feed([left, right], (99, 50), 6, 0, display_map={"left": left, "right": right})
        self.assertEqual((result.display, result.side), ("panel-right", "left"))

    def test_adjacent_display_edge_does_not_match_neighbours_display_scoped_zone(self):
        left, right = Rect(0, 0, 100, 100), Rect(100, 0, 100, 100)
        displays = {"left": left, "right": right}
        left_right_edge = ReturnEdge("right", resistance_px=0, clock=FakeClock(), display="left")
        right_left_edge = ReturnEdge("left", resistance_px=0, clock=FakeClock(), display="right")
        # Pointer landed on right's left edge (x=100) moving right must not trigger left's right edge.
        self.assertEqual(left_right_edge.feed([left, right], (100, 50), 5, 0, display_map=displays).action, PASS)
        # Pointer landed on left's right edge (x=99) moving left must not trigger right's left edge.
        self.assertEqual(right_left_edge.feed([left, right], (99, 50), -5, 0, display_map=displays).action, PASS)

        top, bottom = Rect(0, 0, 100, 100), Rect(0, 100, 100, 100)
        v_displays = {"top": top, "bottom": bottom}
        top_bottom_edge = ReturnEdge("bottom", resistance_px=0, clock=FakeClock(), display="top")
        bottom_top_edge = ReturnEdge("top", resistance_px=0, clock=FakeClock(), display="bottom")
        self.assertEqual(top_bottom_edge.feed([top, bottom], (50, 100), 0, 5, display_map=v_displays).action, PASS)
        self.assertEqual(bottom_top_edge.feed([top, bottom], (50, 99), 0, -5, display_map=v_displays).action, PASS)

    def test_outward_push_at_the_edge_holds_and_accumulates(self):
        outcome = self.feed((-1920, 500), -30, 4)
        self.assertEqual(outcome.action, HOLD)
        self.assertAlmostEqual(outcome.pressure, 0.25)
        # Pinned to the edge; the lateral component still slides along it.
        self.assertEqual(outcome.position, (-1920, 504))
        outcome = self.feed((-1920, 504), -30)
        self.assertAlmostEqual(outcome.pressure, 0.5)

    def test_inward_movement_subtracts(self):
        self.feed((-1920, 500), -60)
        outcome = self.feed((-1920, 500), 24)
        self.assertEqual(outcome.action, PASS)
        self.assertAlmostEqual(self.edge.pressure, 0.3)

    def test_pressure_decays_to_nothing_over_400ms(self):
        self.feed((-1920, 500), -60)
        self.assertAlmostEqual(self.feed((-1920, 500), 0, after=0.2).pressure, 0.0)
        self.feed((-1920, 500), -60)
        self.assertAlmostEqual(self.feed((-1920, 500), 0, after=0.1).pressure, 0.25)

    def test_pressure_at_is_side_effect_free_and_uses_fixed_decay_at_120_and_500(self):
        for resistance in (120, 500):
            clock = FakeClock()
            edge = ReturnEdge("left", resistance_px=resistance, clock=clock)
            edge.feed(ARRANGEMENT, (-1920, 500), -100, 0)
            clock.advance(0.2)
            with self.subTest(resistance=resistance):
                self.assertAlmostEqual(edge.pressure_at(clock()) * resistance, 40.0)
                self.assertAlmostEqual(edge._travel, 100.0)


    def test_track_endpoints_and_fill_head_share_the_same_coordinate_scale(self):
        from core.resistance_strip import resistance_x

        self.assertEqual(resistance_x(720, 0), 18.0)
        self.assertEqual(resistance_x(720, 2000), 702.0)
        self.assertEqual(resistance_x(720, 1000), 360.0)
        self.assertEqual(resistance_x(720, 2500), resistance_x(720, 2000))

    def test_breakthrough_sends_the_opposite_edge_and_the_offset(self):
        self.feed((-1920, 720), -100)
        outcome = self.feed((-1920, 720), -20)
        self.assertEqual(outcome.action, CROSS)
        self.assertEqual(outcome.edge, "right")
        self.assertAlmostEqual(outcome.offset, 0.5)
        self.assertEqual(outcome.pressure, 1.0)
        # Disarmed until the Mac's next switch: deltas still in flight pass.
        self.assertFalse(self.edge.armed)
        self.assertEqual(self.feed((-1920, 720), -200).action, PASS)

    def test_zero_resistance_crosses_on_contact(self):
        edge = ReturnEdge("bottom", resistance_px=0, clock=self.clock)
        outcome = edge.feed(ARRANGEMENT, (100, 1439), 0, 1)
        self.assertEqual(outcome.action, CROSS)
        self.assertEqual(outcome.edge, "top")

    def test_a_shorter_monitors_outer_edge_counts(self):
        # The left monitor stops at y=1279, well short of the box's 1439, with
        # nothing below it: the pointer is stopped there, so it is a way home.
        edge = ReturnEdge("bottom", resistance_px=120, clock=self.clock)
        self.assertEqual(edge.feed(ARRANGEMENT, (-1000, 1279), 0, 50).action, HOLD)
        self.assertEqual(edge.feed(ARRANGEMENT, (1000, 1439), 0, 50).action, HOLD)
        top = ReturnEdge("top", resistance_px=120, clock=self.clock)
        self.assertEqual(top.feed(ARRANGEMENT, (-1000, 200), 0, -50).action, HOLD)

    def test_an_edge_shared_with_another_monitor_does_not_count(self):
        # x=0 on the primary meets the left monitor between y=200 and 1279.
        edge = ReturnEdge("left", resistance_px=120, clock=self.clock)
        self.assertEqual(edge.feed(ARRANGEMENT, (0, 500), -50, 0).action, PASS)
        self.assertEqual(edge.feed(ARRANGEMENT, (0, 100), -50, 0).action, HOLD)

    def test_rejects_an_unknown_edge(self):
        with self.assertRaises(ValueError):
            ReturnEdge("sideways")



class PartEdgeTests(unittest.TestCase):
    def test_only_the_chosen_thirds_cross(self):
        from core.return_edge import PartEdge

        # Thirds are the pointer's own display's: the left monitor spans 200 to 1280, so they
        # break at 560 and 920.
        for y, crosses in ((300, False), (700, True), (1100, False)):
            with self.subTest(y=y):
                model = PartEdge("left", ("middle",), resistance_px=40, clock=FakeClock())
                outcome = None
                for _ in range(5):
                    outcome = model.feed(ARRANGEMENT, (-1920, y), -20, 0)
                    if outcome.action == CROSS:
                        break
                self.assertEqual(outcome.action == CROSS, crosses)

    def test_a_short_display_beside_a_tall_one_keeps_every_third(self):
        # Measured on the 1440-tall bounding box, the 900-tall display's end third would start at
        # 960 and most of it would not exist.
        from core.return_edge import display_fraction

        short, tall = Rect(0, 0, 1440, 900), Rect(-2560, 0, 2560, 1440)
        self.assertAlmostEqual(display_fraction([tall, short], "right", (1439, 800)), 800 / 900)

    def test_parts_are_named_by_thirds(self):
        from core.return_edge import in_parts, part_of

        self.assertEqual([part_of(f) for f in (0.0, 0.34, 0.99, 1.0)], ["start", "middle", "end", "end"])
        self.assertFalse(in_parts(0.1, ("middle",)))


class LandingMonitorTests(unittest.TestCase):
    def test_two_stacked_monitors_each_take_their_own_stretch_of_the_edge(self):
        stacked = [Rect(0, 0, 1920, 1080), Rect(0, 1080, 1920, 1080)]
        self.assertEqual(arrival_position(stacked, "left", 0.2), (0, 432))
        self.assertEqual(arrival_position(stacked, "left", 0.8), (0, 1728))

    def test_side_by_side_monitors_share_the_bottom_edge(self):
        side = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080)]
        self.assertEqual(arrival_position(side, "bottom", 0.75)[0], 2880)

    def test_a_staggered_arrangement_lands_on_whichever_edge_is_the_wall(self):
        staggered = [Rect(0, 0, 1920, 1080), Rect(1920, 300, 1280, 720)]
        # Past the short monitor's bottom, the tall one's right edge is the wall.
        self.assertEqual(arrival_position(staggered, "right", 0.95), (1919, 1026))
        self.assertEqual(arrival_position(staggered, "right", 0.5), (3199, 540))

    def test_a_monitor_left_of_and_above_the_primary(self):
        monitors = [Rect(0, 0, 1728, 1117), Rect(-2560, -200, 2560, 1440)]
        self.assertEqual(arrival_position(monitors, "left", 0.0), (-2560, -190))
        self.assertEqual(arrival_position(monitors, "right", 0.5)[0], 1727)


class ZeroWidthAndHoldBoundaryTests(unittest.TestCase):
    def test_zero_width_0_33_100_zones_never_arm_or_cross(self):
        from core import protocol, receiver

        peer_bytes = bytes(range(16, 32))
        peer_id = protocol.id_text(peer_bytes)
        peers = [{"id": peer_id, "side": "right", "port": 24820}]
        screen = Rect(0, 0, 1000, 1000)
        spans = (
            [0.0, 0.0],
            [0.33, 0.33],
            [0.3333, 0.3333],
            [1.0, 1.0],
            [0.0, 0.0001],
            [0.3333, 0.3334],
            [0.9999, 1.0],
        )
        zones = [{"peer": peer_id, "kind": "edge", "side": "right", "contact_span": s} for s in spans]
        self.assertEqual(receiver.zone_models(zones, peers, {peer_bytes}, 0), [])
        for span in spans:
            edge = ReturnEdge("right", resistance_px=0, clock=FakeClock(), contact_span=span)
            self.assertFalse(edge.armed)
            for y in (0, 330, 333, 500, 999):
                self.assertEqual(edge.feed([screen], (999, y), 30, 0).action, PASS)

    def test_keep_pointer_here_hold_blocks_right_edge_boundary_evaluation(self):
        from core import protocol, receiver

        peer_bytes = bytes(range(16, 32))
        peer_id = protocol.id_text(peer_bytes)
        peers = [{"id": peer_id, "side": "right", "port": 24820}]
        screen = Rect(0, 0, 1000, 1000)
        zones = [
            {"peer": peer_id, "kind": "edge", "side": "right"},
            {"peer": peer_id, "kind": "edge", "side": "right", "contact_span": [0.0, 0.0]},
            {"peer": peer_id, "kind": "edge", "side": "right", "contact_span": [0.33, 0.33]},
            {"peer": peer_id, "kind": "edge", "side": "right", "contact_span": [1.0, 1.0]},
        ]
        holds = [{"kind": "hold", "side": "right", "display": "0"}]
        models = receiver.zone_models(zones, peers, {peer_bytes}, 0, holds=holds)
        for y in (0, 330, 333, 500, 999):
            for _peer, model in models:
                self.assertEqual(
                    model.feed([screen], (999, y), 30, 0, display_map={"0": screen}).action,
                    PASS,
                )


if __name__ == "__main__":
    unittest.main()
