"""Collapsed painted gaps must never become unrestricted crossing routes."""

import copy
import unittest

from core import (
    desk_zones,
    drawn,
    portal_runtime,
    profiles,
    protocol,
    receiver,
    return_edge,
    secure_desktop,
    ways,
)
from mac_app.crossing import CrossingEngine, Ways

OWN = protocol.id_text(bytes(range(16)))
PEER_BYTES = bytes(range(16, 32))
PEER = protocol.id_text(PEER_BYTES)
OTHER_BYTES = bytes(range(32, 48))
OTHER = protocol.id_text(OTHER_BYTES)
GAPS = [[.00001, .33332], [.33334, .99999]]
LEFTOVER_ZERO_AND_SLIVER_SPANS = (
    [0.0, 0.0],
    [0.33, 0.33],
    [0.3333, 0.3333],
    [1.0, 1.0],
    [0.0, 0.0001],
    [0.3332, 0.3334],
    [0.3333, 0.3334],
    [0.9999, 1.0],
)


def collapsed_routes():
    return [dict(peer=PEER, kind="edge", side="right", contact_span=span)
            for span in ([0, 0], [.33, .33], [.3333, .3333], [1, 1])]


def leftover_sliver_routes():
    return [dict(peer=PEER, kind="edge", side="right", contact_span=span)
            for span in LEFTOVER_ZERO_AND_SLIVER_SPANS]


def screenshot_document(computer, display):
    document = desk_zones.empty()
    document["zones"] = [dict(id="held-right", computer=computer, display=display,
        path=[dict(side="right", span=span) for span in GAPS], job=None)]
    for corner in desk_zones.CORNERS:
        document["zones"].append(dict(id="held-" + corner, computer=computer, display=display,
            shape="corner", corner=corner, edge=corner.split("_")[0], path=[], job=None))
    return document


class ZeroZoneTests(unittest.TestCase):
    def test_cut_discards_remainders_that_collapse_after_rounding(self):
        self.assertEqual(drawn.cut([0, 1], GAPS), [])
        self.assertEqual(drawn.cut([.3333, .3333], []), [])

    def test_cut_discards_reversed_remainders_at_unrounded_third(self):
        result = drawn.cut([1 / 3, 2 / 3], [[.33334, .6]])
        self.assertEqual(result, [[.6, 2 / 3]])

    def test_draw_round_corner_drops_collapsed_piece_but_keeps_visible_piece(self):
        self.assertEqual(drawn.path(1000, 1000, 999.99, 100.01),
                         [{"side": "right", "span": [0, .1]}])

    def test_drawn_read_strips_zero_and_sub_min_span_pieces(self):
        self.assertIsNone(drawn.read({
            "display": "0",
            "path": [
                {"side": "right", "span": [0.0, 0.0001]},
                {"side": "right", "span": [0.3333, 0.3334]},
                {"side": "right", "span": [0.9999, 1.0]},
            ],
        }))
        kept = drawn.read({
            "display": "0",
            "path": [
                {"side": "right", "span": [0.0, 0.0001]},
                {"side": "right", "span": [0.25, 0.75]},
            ],
        })
        self.assertEqual(kept, {"display": "0", "path": [{"side": "right", "span": [0.25, 0.75]}]})

    def test_saved_runtime_collapsed_routes_are_dropped_at_load(self):
        partial = dict(peer=PEER, kind="edge", side="left", contact_span=[.2, .8])
        whole = dict(peer=PEER, kind="edge", side="bottom")
        raw = dict(machine_id=OWN, peers=[], zones=[*leftover_sliver_routes(), partial, whole])
        original = copy.deepcopy(raw)
        loaded, _ = profiles.before_load(raw, now=100)
        self.assertEqual(loaded["zones"], [partial, whole])
        self.assertEqual(raw, original)

    def test_mask_does_not_expand_an_invalid_saved_contact_to_full_edge(self):
        document = desk_zones.paint(desk_zones.empty(), OWN, None,
            [{"side": "right", "span": [.2, .8]}], None, zone_id="hold")
        self.assertEqual(desk_zones.mask_automatic_zones(leftover_sliver_routes(), document, OWN), [])
        self.assertEqual(desk_zones.mask_automatic_zones(leftover_sliver_routes(), desk_zones.empty(), OWN), [])

    def test_both_engines_reject_explicit_invalid_contacts_but_keep_whole_edges(self):
        peers = [dict(id=PEER, side="right", port=24820)]
        crossing = dict(resistance_px=0, block_while_dragging=True)
        for span in (*LEFTOVER_ZERO_AND_SLIVER_SPANS, [1 / 3, .3333], [0], "bad"):
            with self.subTest(span=span):
                zones = [dict(peer=PEER, kind="edge", side="right", contact_span=span)]
                with self.subTest(engine="mac"):
                    self.assertFalse(CrossingEngine.from_zones(crossing, zones, peers).armed)
                with self.subTest(engine="receiver"):
                    self.assertEqual(receiver.zone_models(zones, peers, {PEER_BYTES}, 0), [])
        zones = [dict(peer=PEER, kind="edge", side="right")]
        self.assertTrue(CrossingEngine.from_zones(crossing, zones, peers).armed)
        self.assertEqual(len(receiver.zone_models(zones, peers, {PEER_BYTES}, 0)), 1)

    def test_direct_boundary_models_never_cross_on_zero_width_0_33_100_zones(self):
        bounds_mac = (0, 0, 1000, 1000)
        monitors_pc = [return_edge.Rect(0, 0, 1000, 1000)]
        probe_ys = (0, 330, 333, 500, 999)
        for span in LEFTOVER_ZERO_AND_SLIVER_SPANS:
            with self.subTest(span=span):
                mac_engine = CrossingEngine(
                    resistance_px=0,
                    ways=[Ways(PEER, frozenset({"edge"}), "right", frozenset(), "top_right",
                               contact_span=tuple(span))],
                )
                self.assertFalse(mac_engine.armed)
                pc_edge = return_edge.ReturnEdge("right", resistance_px=0, contact_span=span)
                self.assertFalse(pc_edge.armed)
                for y in probe_ys:
                    step = mac_engine.feed(999, y, 50, 0, bounds_mac, 1.0)
                    self.assertFalse(step.crossed)
                    self.assertFalse(step.hold)
                    outcome = pc_edge.feed(monitors_pc, (999, y), 50, 0)
                    self.assertEqual(outcome.action, return_edge.PASS)

    def test_portal_and_secure_desktop_reject_zero_width_leftover_spans(self):
        monitors = [return_edge.Rect(0, 0, 1000, 1000)]
        arrival_top = {"edge": "right", "offset": 0.0, "display": None, "side": None}
        arrival_third = {"edge": "right", "offset": 0.33, "display": None, "side": None}
        arrival_bottom = {"edge": "right", "offset": 1.0, "display": None, "side": None}
        zones = leftover_sliver_routes()
        for arrival in (arrival_top, arrival_third, arrival_bottom):
            self.assertFalse(portal_runtime.local_arrival_allowed(
                arrival, zones, PEER, "right", monitors, {}))
        for zone in zones:
            self.assertIsNone(secure_desktop._sanitise_zone(zone, {PEER}))

    def test_keep_pointer_here_edge_blocks_crossing_even_with_leftover_or_stale_routes(self):
        peers = [dict(id=PEER, side="right", port=24820), dict(id=OTHER, side="left", port=24820)]
        crossing = dict(resistance_px=0, block_while_dragging=True)
        bounds_mac = (0, 0, 1000, 1000)
        monitors_pc = [return_edge.Rect(0, 0, 1000, 1000)]
        stale_and_leftover = [
            *leftover_sliver_routes(),
            dict(peer=PEER, kind="edge", side="right", display="0"),
            dict(peer=PEER, kind="edge", side="right"),
            dict(peer=PEER, kind="part", side="right", parts=["start", "middle", "end"]),
            dict(peer=PEER, kind="corner", corner="top_right", edge="right"),
            dict(peer=PEER, kind="corner", corner="bottom_right", edge="right"),
            dict(peer=OTHER, kind="edge", side="left"),
        ]
        documents = (
            ("easy_whole_hold", desk_zones.easy_set_edge(desk_zones.empty(), OWN, "0", "right", "whole", None)),
            ("screenshot_gaps", screenshot_document(OWN, "0")),
        )
        for label, doc in documents:
            with self.subTest(document=label):
                holds = desk_zones.held_regions(doc, OWN)
                right_holds = [h for h in holds if h["kind"] == "edge" and h["side"] == "right"]
                self.assertEqual(len(right_holds), 1)
                self.assertEqual(right_holds[0]["contact_span"], [0.0, 1.0])
                self.assertTrue(right_holds[0]["whole"])

                mac_engine = CrossingEngine.from_zones(crossing, stale_and_leftover, peers, holds=holds)
                pc_models = receiver.zone_models(
                    stale_and_leftover, peers, {PEER_BYTES, OTHER_BYTES}, 0, holds=holds)

                for y, dy in ((0, -25), (0, 0), (330, 0), (333, 0), (500, 0), (999, 0), (999, 25)):
                    step = mac_engine.feed(999, y, 50, dy, bounds_mac, 1.0, displays=[bounds_mac])
                    self.assertFalse(step.crossed, f"Mac crossed on held right edge at y={y}, dy={dy}")
                    self.assertFalse(step.hold)
                    for target_peer, model in pc_models:
                        outcome = model.feed(monitors_pc, (999, y), 50, dy,
                                             display_map={"0": monitors_pc[0]})
                        self.assertNotEqual(
                            (target_peer, outcome.action),
                            (PEER_BYTES, return_edge.CROSS),
                            f"Receiver crossed on held right edge at y={y}, dy={dy}",
                        )

                # Unheld left edge continues to cross to OTHER once the pointer reaches x=0 and pushes out.
                mac_engine.feed(0, 500, -999, 0, bounds_mac, 1.9, displays=[bounds_mac])
                left_step = mac_engine.feed(0, 500, -50, 0, bounds_mac, 2.0, displays=[bounds_mac])
                self.assertTrue(left_step.crossed)
                self.assertEqual(left_step.peer, OTHER)
                left_outcomes = [
                    (target_peer, model.feed(monitors_pc, (0, 500), -50, 0,
                                             display_map={"0": monitors_pc[0]}).action)
                    for target_peer, model in pc_models
                ]
                self.assertIn((OTHER_BYTES, return_edge.CROSS), left_outcomes)

    def test_keep_pointer_here_edge_preserves_explicit_corner_override_and_second_display(self):
        doc = desk_zones.easy_set_edge(desk_zones.empty(), OWN, "0", "right", "whole", None)
        doc = desk_zones.easy_set_corner(
            doc, OWN, "0", "top_right", {"kind": "cross", "target": PEER})
        compiled = desk_zones.compile_runtime(doc, OWN)
        holds = desk_zones.held_regions(doc, OWN)
        peers = [dict(id=PEER, side="right", port=24820)]
        crossing = dict(resistance_px=0, block_while_dragging=True)
        d0, d1 = (0, 0, 1000, 1000), (1000, 0, 2000, 1000)
        zones = [
            *compiled["zones"],
            dict(peer=PEER, kind="edge", side="right", display="1"),
        ]
        mac_engine = CrossingEngine.from_zones(crossing, zones, peers, holds=holds)
        # Straight push anywhere along display 0's right edge stays held.
        for y in (0, 330, 500, 999):
            self.assertFalse(mac_engine.feed(999, y, 50, 0, (0, 0, 2000, 1000), 1.0,
                                             displays=[d0, d1]).crossed)
        # Explicit top-right corner override on display 0 still crosses on a diagonal push.
        corner_step = mac_engine.feed(999, 1, 30, -30, (0, 0, 2000, 1000), 2.0, displays=[d0, d1])
        self.assertTrue(corner_step.crossed)
        self.assertEqual((corner_step.peer, corner_step.via), (PEER, "corner"))
        # Display 1's unheld right edge still crosses.
        d1_step = mac_engine.feed(1999, 500, 50, 0, (0, 0, 2000, 1000), 3.0, displays=[d0, d1])
        self.assertTrue(d1_step.crossed)
        self.assertEqual(d1_step.peer, PEER)

    def test_reconcile_strips_leftover_0_33_100_zones_and_masks_legacy_right_edge(self):
        raw = {
            "machine_id": OWN,
            "peers": [
                {"id": PEER, "name": "Desk PC", "token": "aa" * 32, "port": 24820,
                 "side": "right", "send": True, "in_use": True,
                 "ways": {"edge": True, "thirds": ["start", "middle", "end"],
                          "corner": False, "notch": False}},
            ],
            "zones": leftover_sliver_routes(),
        }
        loaded, _ = profiles.before_load(raw, now=100)
        loaded, _ = profiles.after_load(loaded, platform="mac", now=100)
        active = loaded["crossing_desk"]["active"]["value"]
        held_doc = desk_zones.easy_set_edge(desk_zones.empty(), OWN, "0", "right", "whole", None)
        loaded["crossing_desk"]["profiles"][active]["zones"] = profiles.register(held_doc, 101, OWN)
        loaded["zones"] = leftover_sliver_routes()
        self.assertFalse(profiles.reconciled(loaded, platform="mac"))
        reconciled, _ = profiles.reconcile(loaded, platform="mac", now=102)
        self.assertEqual(reconciled["zones"], [])

        legacy_settings = {
            "peers": [{"id": "", "from_1_4": True, "port": 24820}],
            "zones": [
                {"peer": "", "kind": "edge", "side": "right", "contact_span": [0.0, 0.0]},
                {"peer": "", "kind": "edge", "side": "right", "contact_span": [0.33, 0.33]},
                {"peer": "", "kind": "edge", "side": "right", "contact_span": [1.0, 1.0]},
                {"peer": "", "kind": "edge", "side": "right", "contact_span": [0.0, 0.0001]},
                {"peer": "", "kind": "edge", "side": "right"},
            ],
        }
        self.assertEqual(
            ways.legacy_zones(legacy_settings),
            [{"peer": "", "kind": "edge", "side": "right"}],
        )
        self.assertEqual(
            desk_zones.mask_automatic_zones(ways.legacy_zones(legacy_settings), held_doc, OWN),
            [],
        )

    def test_part_edge_without_display_uses_per_monitor_holds_on_stacked_monitors(self):
        peers = [dict(id=PEER, side="left", port=24820)]
        monitors = [return_edge.Rect(0, 0, 1920, 1080), return_edge.Rect(0, 1080, 1920, 1080)]
        zones = [dict(peer=PEER, kind="part", side="left", parts=["start"])]
        holds = [dict(kind="edge", display=None, side="left", contact_span=[0.0, 0.1])]
        models = receiver.zone_models(zones, peers, {PEER_BYTES}, 0, holds=holds)
        self.assertTrue(models)
        for y in (50, 1130):
            for _, model in models:
                self.assertNotEqual(model.feed(monitors, (0, y), -50, 0).action, return_edge.CROSS)
        for y in (200, 1280):
            fresh = receiver.zone_models(zones, peers, {PEER_BYTES}, 0, holds=holds)
            actions = [model.feed(monitors, (0, y), -50, 0).action for _, model in fresh]
            self.assertIn(return_edge.CROSS, actions, f"Did not cross at y={y}")


if __name__ == "__main__":
    unittest.main()
