"""Reciprocal crossing choices use synthetic settings and no desktop toolkit."""

import copy
import unittest

from core import profiles, protocol, ways

A, B, C = [protocol.id_text(bytes([n]) * 16) for n in (1, 2, 3)]


def settings(own=A, peer=B, side="right"):
    x, y = {"right": (160, 0), "left": (-160, 0), "top": (0, -100), "bottom": (0, 100)}[side]
    return {"schema": 6, "machine_id": own, "peers": [
        {"id": peer, "port": 24820, "side": side, "send": True, "allow_drive": True,
         "ways": {"edge": True, "thirds": ["start", "middle"], "edges": ["top"],
                  "corner": True, "corner_at": "top_right", "corners": ["top_right"],
                  "notch": True}, "notch_return": False}],
        "zones": [], "layout": {own: dict(x=0, y=0, w=160, h=100),
                                  peer: dict(x=x, y=y, w=160, h=100)},
        "layout_set_at": 1, "layout_by": own}


class CrossingFollowTests(unittest.TestCase):
    def test_occupied_opposite_edge_cannot_be_adopted_as_a_corner(self):
        follower = settings(B, A)
        follower["peers"].append({"id": C, "port": 24820, "side": "left"})
        follower["layout"][C] = dict(x=-160, y=0, w=160, h=100)
        out = self.follow(follower, A, self.api().snapshot(settings()))
        self.assertFalse(out["accepted"])
        self.assertEqual(out["reason"], "opposite_edge_occupied")
        self.assertEqual(out["settings"], follower)

    def test_all_selected_corners_survive_opposite_mapping_and_compilation(self):
        source = settings()
        source["peers"][0]["ways"].update(corners=list(ways.CORNERS), corner_at=ways.CORNERS[0])
        out = self.follow(settings(B, A), A, self.api().snapshot(source))
        self.assertEqual(out["settings"]["peers"][0]["ways"]["corners"], list(ways.CORNERS))

    def api(self):
        from core import crossing_follow
        return crossing_follow

    def follow(self, target, source, snapshot, platform="pc"):
        return self.api().follow(target, source, snapshot, platform=platform,
                                 capable=(A, B, C), live=lambda _: True,
                                 gone=lambda _: False, now=200)

    def test_snapshot_is_bounded_to_safe_crossing_choices(self):
        source = settings()
        source["peers"][0].update(token="synthetic", address="synthetic", drawn={"private": True})
        source["peers"].append({"id": C, "port": 0, "ways": {"edge": True}})
        snap = self.api().snapshot(source)
        self.assertEqual(set(snap), {B})
        self.assertEqual(set(snap[B]), {"side", "edge", "thirds", "edges", "corners"})
        self.assertEqual(snap[B]["side"], "right")
        self.assertEqual(snap, self.api().read(snap))
        snap[B]["thirds"].clear()
        self.assertEqual(source["peers"][0]["ways"]["thirds"], ["start", "middle"])

    def test_follow_uses_reciprocal_pair_and_replaces_stale_facing_side(self):
        for source, target, side, expected in ((A, B, "right", "left"),
                                                (B, A, "left", "right")):
            with self.subTest(source=source):
                leader = settings(source, target, side)
                follower = settings(target, source, side)
                incoming = self.api().snapshot(leader)
                before = copy.deepcopy(follower)
                out = self.follow(follower, source, incoming, platform="mac")
                self.assertTrue(out["changed"])
                self.assertTrue(out["send_picture"])
                self.assertEqual(out["settings"]["peers"][0]["side"], expected)
                self.assertTrue(any(zone.get("side") == expected and not zone.get("off")
                                    for zone in out["settings"]["zones"]))
                self.assertEqual(follower, before)

    def test_reciprocal_edges_and_corners_preserve_thirds(self):
        out = self.follow(settings(B, A), A, self.api().snapshot(settings()))
        intent = out["settings"]["peers"][0]["ways"]
        self.assertEqual(intent["thirds"], ["start", "middle"])
        self.assertEqual(intent["edges"], ["bottom"])
        self.assertEqual(intent["corners"], ["bottom_left"])

    def test_vertical_facing_side_and_explicit_routes_are_opposite(self):
        source = settings()
        source["peers"][0]["side"] = "top"
        out = self.follow(settings(B, A), A, self.api().snapshot(source))
        intent = out["settings"]["peers"][0]["ways"]
        self.assertEqual(out["settings"]["peers"][0]["side"], "bottom")
        self.assertEqual(intent["edges"], ["bottom"])
        self.assertEqual(intent["corners"], ["bottom_left"])

    def test_local_notch_choices_and_unrelated_peer_are_preserved(self):
        follower = settings(B, A)
        unrelated = {"id": C, "port": 24820, "side": "bottom", "send": True,
                     "ways": {"edge": False, "notch": False}, "notch_return": True}
        follower["peers"].append(copy.deepcopy(unrelated))
        follower["layout"][C] = dict(x=400, y=400, w=160, h=100)
        before = ways._read_intent(follower, C)
        out = self.follow(follower, A, self.api().snapshot(settings()), platform="mac")
        self.assertTrue(out["settings"]["peers"][0]["ways"]["notch"])
        self.assertFalse(out["settings"]["peers"][0]["notch_return"])
        self.assertEqual(ways._read_intent(out["settings"], C), before)
        self.assertEqual(out["settings"]["peers"][1]["send"], unrelated["send"])

    def test_stale_drawn_override_is_removed_even_when_choices_match(self):
        follower = settings(B, A)
        follower["peers"][0]["drawn"] = {"display": "0", "pieces": []}
        out = self.follow(follower, A, self.api().snapshot(settings()))
        self.assertNotIn("drawn", out["settings"]["peers"][0])

    def test_shared_profile_row_is_updated_and_survives_reconcile(self):
        from core import crossing_state
        follower, _ = profiles.before_load(settings(B, A), now=100)
        follower, _ = profiles.after_load(follower, platform="mac", now=100)
        follower = crossing_state.set_same_ways(follower, True, platform="mac", now=101)["settings"]
        out = self.follow(follower, A, self.api().snapshot(settings()), platform="mac")
        row, shared = profiles.in_force(out["settings"])
        self.assertTrue(shared)
        self.assertEqual(row[A]["ways"]["corners"], ["bottom_left"])
        again, _ = profiles.reconcile(out["settings"], platform="mac", capable=(A, B), now=201)
        self.assertEqual(again["peers"][0]["ways"], out["settings"]["peers"][0]["ways"])
        self.assertTrue(out["send_desk"])

    def test_snapshot_uses_effective_profile_choice(self):
        from core import crossing_state
        source, _ = profiles.before_load(settings(), now=100)
        source, _ = profiles.after_load(source, platform="mac", now=100)
        source = crossing_state.set_same_ways(source, True, platform="mac", now=101)["settings"]
        profile = source["crossing_desk"]["profiles"][profiles.DESK_ID]
        profile["rows"][A]["value"][B]["ways"]["edge"] = False
        self.assertFalse(self.api().snapshot(source)[B]["edge"])

    def test_missing_invalid_and_unknown_pairs_do_not_create_peer_entries(self):
        follower = settings(B, A)
        for source, incoming in ((A, {}), (C, self.api().snapshot(settings())),
                                 (A, {"invalid": {}}), (A, None)):
            with self.subTest(source=source, incoming=incoming):
                out = self.follow(follower, source, incoming)
                self.assertFalse(out["changed"])
                self.assertEqual(out["settings"], follower)

    def test_gap_snapshot_keeps_layout_and_only_reverses_explicit_routes(self):
        incoming = self.api().snapshot(settings())
        incoming[B]["side"] = ""
        follower = settings(B, A)
        out = self.follow(follower, A, incoming)
        self.assertEqual(out["settings"]["layout"], follower["layout"])
        self.assertFalse(out["send_picture"])
        self.assertEqual(out["settings"]["peers"][0]["ways"]["edges"], ["bottom"])

    def test_notch_only_source_does_not_enable_ordinary_edges(self):
        leader = settings()
        leader["peers"][0]["ways"].update(edge=False, corner=False, corners=[], edges=[])
        out = self.follow(settings(B, A), A, self.api().snapshot(leader), platform="mac")
        self.assertFalse(out["settings"]["peers"][0]["ways"]["edge"])
        self.assertTrue(out["settings"]["peers"][0]["ways"]["notch"])

    def test_disabled_or_left_out_source_stays_unchanged(self):
        for disabled in ({"send": False}, {"left_out": True}, {"in_use": False}, {"port": 0}):
            follower = settings(B, A)
            follower["peers"][0].update(disabled)
            out = self.follow(follower, A, self.api().snapshot(settings()))
            self.assertFalse(out["changed"], disabled)
            self.assertEqual(out["settings"], follower)

    def test_reader_rejects_malformed_choices_and_never_returns_aliases(self):
        valid = self.api().snapshot(settings())
        for change in ({"edge": 1}, {"thirds": []}, {"thirds": ["start", "start"]},
                       {"edges": ["wrong"]}, {"corners": ["top_left", "top_left"]},
                       {"side": None}, {"notch_return": True}, {"thirds": float("nan")}):
            incoming = copy.deepcopy(valid)
            incoming[B].update(change)
            self.assertIsNone(self.api().read(incoming), change)
        for incoming in ([], None, {"bad": valid[B]}, {protocol.id_text(bytes([n]) * 16): valid[B] for n in range(1, 34)}):
            self.assertIsNone(self.api().read(incoming))
        accepted = self.api().read(valid)
        accepted[B]["edges"].clear()
        self.assertEqual(valid[B]["edges"], ["top"])


if __name__ == "__main__":
    unittest.main()
