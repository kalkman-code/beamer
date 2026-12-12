"""Collapsed painted gaps must never become unrestricted crossing routes."""

import copy
import unittest

from core import desk_zones, drawn, profiles, protocol, receiver
from mac_app.crossing import CrossingEngine

OWN = protocol.id_text(bytes(range(16)))
PEER_BYTES = bytes(range(16, 32))
PEER = protocol.id_text(PEER_BYTES)
GAPS = [[.00001, .33332], [.33334, .99999]]


def collapsed_routes():
    return [dict(peer=PEER, kind="edge", side="right", contact_span=span)
            for span in ([0, 0], [.3333, .3333], [1, 1])]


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

    def test_saved_runtime_collapsed_routes_are_dropped_at_load(self):
        partial = dict(peer=PEER, kind="edge", side="left", contact_span=[.2, .8])
        whole = dict(peer=PEER, kind="edge", side="bottom")
        raw = dict(machine_id=OWN, peers=[], zones=[*collapsed_routes(), partial, whole])
        original = copy.deepcopy(raw)
        loaded, _ = profiles.before_load(raw, now=100)
        self.assertEqual(loaded["zones"], [partial, whole])
        self.assertEqual(raw, original)

    def test_mask_does_not_expand_an_invalid_saved_contact_to_full_edge(self):
        document = desk_zones.paint(desk_zones.empty(), OWN, None,
            [{"side": "right", "span": [.2, .8]}], None, zone_id="hold")
        self.assertEqual(desk_zones.mask_automatic_zones(collapsed_routes(), document, OWN), [])

    def test_both_engines_reject_explicit_invalid_contacts_but_keep_whole_edges(self):
        peers = [dict(id=PEER, side="right", port=24820)]
        crossing = dict(resistance_px=0, block_while_dragging=True)
        for span in ([0, 0], [.3333, .3333], [1, 1], [1 / 3, .3333], [0], "bad"):
            with self.subTest(span=span):
                zones = [dict(peer=PEER, kind="edge", side="right", contact_span=span)]
                with self.subTest(engine="mac"):
                    self.assertFalse(CrossingEngine.from_zones(crossing, zones, peers).armed)
                with self.subTest(engine="receiver"):
                    self.assertEqual(receiver.zone_models(zones, peers, {PEER_BYTES}, 0), [])
        zones = [dict(peer=PEER, kind="edge", side="right")]
        self.assertTrue(CrossingEngine.from_zones(crossing, zones, peers).armed)
        self.assertEqual(len(receiver.zone_models(zones, peers, {PEER_BYTES}, 0)), 1)


if __name__ == "__main__":
    unittest.main()
