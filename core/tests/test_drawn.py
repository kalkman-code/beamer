"""A crossing drawn on the screen: its geometry, the zones it compiles to, both engines' hit-tests,
and a drawing that wraps a corner pushed through end to end."""

import copy
import math
import unittest

from core import crossing_state, drawn, protocol, receiver, return_edge, ways
from core.return_edge import Rect
from core.tests import test_crossing_e2e as e2e
from core.tests.responder_harness import ident
from mac_app import crossing as mac_crossing

OWN, A, B = [protocol.id_text(ident(seed)) for seed in (90, 60, 120)]
W, H = 1600, 1000
# Down the right edge from 60% of the way, round the top-right corner and 20% back along the top.
WRAPPED = {"display": "0", "path": [{"side": "right", "span": [0.0, 0.6]}, {"side": "top", "span": [0.8, 1.0]}]}


def settings(drawing=None, peers=None):
    entries = peers or [{"id": A, "port": 24820, "side": "right"}]
    if drawing is not None:
        entries[0]["drawn"] = copy.deepcopy(drawing)
    return {"machine_id": OWN, "peers": entries, "zones": [],
            "layout": {OWN: dict(x=0, y=0, w=160, h=100, displays={"0": dict(x=0, y=0, w=W, h=H)}),
                       A: dict(x=160, y=0, w=160, h=100)},
            "layout_set_at": 1, "layout_by": OWN}


def compiled(state):
    result = ways.compile_layout(state, state["layout"], capable={OWN, A, B}, now=10)
    return result


class Geometry(unittest.TestCase):
    def test_the_nearest_edge_is_taken_whatever_the_distance_from_it(self):
        self.assertEqual(drawn.project(W, H, 800, 3), 800)
        self.assertEqual(drawn.project(W, H, 800, 400), 800)
        self.assertEqual(drawn.project(W, H, 1590, 500), W + 500)
        self.assertEqual(drawn.project(W, H, 400, 990), W + H + 1200)
        self.assertEqual(drawn.project(W, H, 5, 250), 2 * W + H + 750)
        self.assertEqual(drawn.project(W, H, -50, 250), 2 * W + H + 750)

    def test_a_step_past_the_top_left_corner_goes_on_instead_of_jumping_round(self):
        total = drawn.perimeter(W, H)
        self.assertEqual(drawn.step(W, H, 10, total - 10), -20)
        self.assertEqual(drawn.step(W, H, total - 10, 10), 20)
        self.assertEqual(drawn.step(W, H, 100, 300), 200)

    def test_a_line_round_a_corner_is_a_piece_of_each_edge_in_the_order_drawn(self):
        start = W + 0.6 * H
        travel = -(0.6 * H + 0.2 * W)
        self.assertEqual(drawn.path(W, H, start, travel), [
            {"side": "right", "span": [0.0, 0.6]}, {"side": "top", "span": [0.8, 1.0]}])
        self.assertEqual(drawn.path(W, H, 0.8 * W, -travel), [
            {"side": "top", "span": [0.8, 1.0]}, {"side": "right", "span": [0.0, 0.6]}])

    def test_bottom_and_left_spans_run_in_their_own_direction(self):
        start = W + H + 0.25 * W  # 75% of the way along the bottom, measured left to right
        self.assertEqual(drawn.path(W, H, start, 0.75 * W + 0.5 * H), [
            {"side": "bottom", "span": [0.0, 0.75]}, {"side": "left", "span": [0.5, 1.0]}])

    def test_a_line_through_the_top_left_corner_wraps_the_perimeter(self):
        self.assertEqual(drawn.path(W, H, 2 * W + 1.5 * H, 0.5 * H + 0.1 * W), [
            {"side": "left", "span": [0.0, 0.5]}, {"side": "top", "span": [0.0, 0.1]}])

    def test_a_whole_loop_is_every_edge_whole(self):
        self.assertEqual([piece["span"] for piece in drawn.path(W, H, 300, drawn.perimeter(W, H) + 5)],
                         [[0.0, 1.0]] * 4)

    def test_point_at_inverts_project_on_every_edge(self):
        for x, y in ((800, 0), (W, 500), (400, H), (0, 250)):
            self.assertEqual(drawn.point_at(W, H, drawn.project(W, H, x, y)), (x, y))

    def test_the_drawn_line_rounds_each_corner_on_a_quarter_circle(self):
        r = 20.0
        for corner_at, centre in ((0.0, (r, r)), (W, (W - r, r)), (W + H, (W - r, H - r)), (2 * W + H, (r, H - r))):
            for offset in (-r, -r / 2, 0.0, r / 3, r):
                with self.subTest(corner=corner_at, offset=offset):
                    x, y = drawn.rounded_point(W, H, corner_at + offset, radius=r)
                    self.assertAlmostEqual(math.hypot(x - centre[0], y - centre[1]), r, places=6)
        self.assertEqual(drawn.rounded_point(W, H, 800, inset=6, radius=r), (800.0, 6.0))
        bottom = drawn.project(W, H, 400, H - 30)
        self.assertEqual(drawn.rounded_point(W, H, bottom, inset=8, radius=r), (400.0, H - 8.0),
                         "an inset line stays level with the pointer on the far edges too")
        self.assertEqual(drawn.rounded_point(W, H, W - r, radius=r), (W - r, 0.0))

    def test_a_stroke_follows_the_pointer_and_a_slip_does_not_end_it(self):
        stroke = drawn.Stroke(W, H)
        self.assertEqual(stroke.hover(1590, 600), (W, 600))
        stroke.begin(1590, 600)
        self.assertIsNone(stroke.finish(1585, 610), "a second click 10 px on is a slip")
        self.assertTrue(stroke.drawing)
        for y in range(600, -1, -50):
            stroke.move(1500, y)
        stroke.move(1400, 30)
        self.assertEqual(stroke.finish(1280, 40), [
            {"side": "right", "span": [0.0, 0.6]}, {"side": "top", "span": [0.8, 1.0]}])

    def test_a_stroke_cannot_wind_more_than_once_round(self):
        stroke = drawn.Stroke(W, H)
        stroke.begin(800, 0)
        for lap in range(3):
            for x, y in ((W, 0), (W, H), (0, H), (0, 0), (800, 0)):
                stroke.move(x, y)
        self.assertEqual(stroke.travel, drawn.perimeter(W, H))

    def test_read_keeps_a_drawing_and_refuses_anything_else(self):
        self.assertEqual(drawn.read(WRAPPED), WRAPPED)
        self.assertEqual(drawn.read({"display": None, "path": [{"side": "left", "span": [0, 1]}]})["path"][0]["span"],
                         [0.0, 1.0])
        for bad in (None, [], {"path": []}, {"display": 3, "path": WRAPPED["path"]},
                    {"path": [{"side": "up", "span": [0, 1]}]}, {"path": [{"side": "top", "span": [0.5, 0.5]}]},
                    {"path": [{"side": "top", "span": [0.2, 1.5]}]}, {"path": [{"side": "top", "span": [True, 1]}]},
                    {"path": [{"side": "top", "span": [0, 1]}] * 9}):
            with self.subTest(bad=bad):
                self.assertIsNone(drawn.read(bad))


class Compiled(unittest.TestCase):
    def test_no_drawing_compiles_exactly_as_before(self):
        state = settings()
        zones = compiled(state)["settings"]["zones"]
        self.assertFalse(any("drawn" in zone for zone in zones))
        self.assertEqual([(zone["kind"], zone["side"]) for zone in zones], [("edge", "right")])

    def test_a_drawing_is_one_edge_zone_per_piece_and_replaces_the_contact(self):
        result = compiled(settings(WRAPPED))
        zones = result["settings"]["zones"]
        self.assertEqual([(zone["kind"], zone["side"], zone["display"], zone["contact_span"], zone["drawn"])
                          for zone in zones],
                         [("edge", "right", "0", [0.0, 0.6], True), ("edge", "top", "0", [0.8, 1.0], True)])
        self.assertTrue(result["tiles"][A]["drawn"])
        self.assertEqual(result["tiles"][A]["thirds"], ["start", "middle"])
        self.assertEqual(result["settings"]["peers"][0]["side"], "right")
        self.assertIsNone(ways.clash(result["settings"], "this PC"))
        self.assertTrue(ways.has_way(result["settings"], A))

    def test_edge_off_leaves_the_drawing_kept_but_unused(self):
        state = settings(WRAPPED)
        state["peers"][0]["ways"] = {"edge": False, "thirds": list(ways.PARTS)}
        zones = compiled(state)["settings"]["zones"]
        self.assertEqual(zones, [])
        self.assertEqual(compiled(state)["settings"]["peers"][0]["drawn"], WRAPPED)

    def test_a_drawing_on_a_display_that_has_gone_leaves_the_ordinary_ways(self):
        state = settings(dict(WRAPPED, display="7"))
        state["layout"][OWN]["displays"]["1"] = dict(x=W, y=0, w=W, h=H)
        zones = compiled(state)["settings"]["zones"]
        self.assertFalse(any(zone.get("drawn") for zone in zones))
        self.assertTrue(any(zone["kind"] in ("edge", "part") for zone in zones))

    def test_another_machine_keeps_out_of_the_thirds_a_drawing_crosses(self):
        state = settings(WRAPPED, peers=[{"id": A, "port": 24820, "side": "right"},
                                         {"id": B, "port": 24820, "side": "top"}])
        state["layout"][B] = dict(x=0, y=-100, w=160, h=100)
        result = compiled(state)
        others = [zone for zone in result["settings"]["zones"] if zone["peer"] == B]
        self.assertEqual([(zone["kind"], zone.get("parts")) for zone in others], [("part", ["start", "middle"])])
        self.assertIsNone(ways.clash(result["settings"], "this PC"))

    def test_two_drawings_never_cover_one_stretch(self):
        mine = {"display": "0", "path": [{"side": "top", "span": [0.0, 0.5]}]}
        theirs = {"display": "0", "path": [{"side": "top", "span": [0.4, 1.0]}, {"side": "left", "span": [0.0, 0.2]}]}
        state = settings(mine, peers=[{"id": A, "port": 24820, "side": "right"},
                                      {"id": B, "port": 24820, "side": "left", "drawn": theirs}])
        zones = compiled(state)["settings"]["zones"]
        self.assertEqual([(zone["peer"], zone["side"], zone["contact_span"]) for zone in zones if zone.get("drawn")],
                         [(A, "top", [0.0, 0.5]), (B, "left", [0.0, 0.2])])

    def test_a_piece_along_a_seam_with_another_own_display_is_cut_there(self):
        state = settings({"display": "0", "path": [{"side": "right", "span": [0.0, 1.0]}]})
        # Display 1 sits beside display 0's lower half: crossing into it is moving between own screens.
        state["layout"][OWN]["displays"]["1"] = dict(x=W, y=H // 2, w=W, h=H // 2)
        state["layout"][A] = dict(x=320, y=0, w=160, h=100)
        zones = [zone for zone in compiled(state)["settings"]["zones"] if zone.get("drawn")]
        self.assertEqual([zone["contact_span"] for zone in zones], [[0.0, 0.5]])

    def test_a_drawing_lands_mapped_along_the_contact_when_the_peer_keys_no_display(self):
        state = settings({"display": "0", "path": [{"side": "right", "span": [0.0, 1.0]}]})
        state["layout"][A] = dict(x=160, y=50, w=160, h=100)
        zone = next(zone for zone in compiled(state)["settings"]["zones"] if zone.get("drawn"))
        self.assertEqual(zone["target_span"], [0.0, 0.5])
        self.assertNotIn("target_display", zone)

    def test_a_tile_overlapping_this_one_gets_no_drawn_way(self):
        state = settings(WRAPPED)
        state["layout"][A] = dict(x=80, y=0, w=160, h=100)
        self.assertFalse(any(zone.get("drawn") for zone in compiled(state)["settings"]["zones"]))

    def test_the_newest_drawing_wins_where_two_overlap(self):
        older = {"display": "0", "path": [{"side": "top", "span": [0.0, 0.6]}]}
        state = compiled(settings(None, peers=[{"id": A, "port": 24820, "side": "right"},
                                               {"id": B, "port": 24820, "side": "top", "drawn": older}]))["settings"]
        newer = {"display": "0", "path": [{"side": "top", "span": [0.4, 1.0]}]}
        saved = crossing_state.draw(state, A, newer, platform="pc", live=None, gone=None, now=20,
                                    capable={OWN, A, B})["settings"]
        self.assertEqual(ways._entry(saved, B)["drawn"]["path"], [{"side": "top", "span": [0.0, 0.4]}])
        self.assertEqual(sorted((zone["peer"] == A, zone["contact_span"]) for zone in saved["zones"] if zone.get("drawn")),
                         [(False, [0.0, 0.4]), (True, [0.4, 1.0])])
        covered = crossing_state.draw(saved, A, {"display": "0", "path": [{"side": "top", "span": [0.0, 1.0]}]},
                                      platform="pc", live=None, gone=None, now=30, capable={OWN, A, B})["settings"]
        self.assertNotIn("drawn", ways._entry(covered, B))

    def test_a_drawn_piece_clashes_only_where_it_overlaps(self):
        state = compiled(settings(WRAPPED))["settings"]
        state["peers"].append({"id": B, "port": 24820, "side": "top"})
        state["zones"].append({"peer": B, "kind": "part", "side": "top", "display": "0", "parts": ["start"]})
        self.assertIsNone(ways._clashing(state))
        state["zones"][-1]["parts"] = ["end"]
        self.assertIsNotNone(ways._clashing(state))
        self.assertIn("top edge of screen 1 of this PC", ways.clash(state, "this PC"))

    def test_draw_keeps_it_on_the_entry_and_a_page_pick_replaces_it(self):
        base = compiled(settings())["settings"]
        out = crossing_state.draw(base, A, WRAPPED, platform="pc", live=None, gone=None, now=20, capable={OWN, A})
        saved = out["settings"]
        self.assertEqual(saved["peers"][0]["drawn"], WRAPPED)
        self.assertEqual(sum(1 for zone in saved["zones"] if zone.get("drawn")), 2)
        kept = crossing_state.edit_ways(saved, A, platform="pc", edge=True, thirds=list(ways.PARTS), corner=True,
                                        live=None, gone=None, now=25, capable={OWN, A})["settings"]
        self.assertEqual(kept["peers"][0]["drawn"], WRAPPED, "an Edge write that resends the thirds keeps it")
        again = crossing_state.edit_ways(saved, A, platform="pc", thirds=["middle"], live=None, gone=None, now=30,
                                         capable={OWN, A})["settings"]
        self.assertNotIn("drawn", again["peers"][0])
        self.assertFalse(any(zone.get("drawn") for zone in again["zones"]))
        cleared = crossing_state.draw(saved, A, None, platform="pc", live=None, gone=None, now=40,
                                      capable={OWN, A})["settings"]
        self.assertNotIn("drawn", cleared["peers"][0])
        with self.assertRaises(ValueError):
            crossing_state.draw(base, A, {"path": []}, platform="pc", live=None, gone=None, now=20)

    def test_the_drawing_never_reaches_the_shared_ways(self):
        out = crossing_state.draw(compiled(settings())["settings"], A, WRAPPED, platform="pc",
                                  live=None, gone=None, now=20, capable={OWN, A})
        from core import profiles
        self.assertNotIn("drawn", repr(profiles.live_row(out["settings"])))


class Engines(unittest.TestCase):
    """Both engines fire on the drawn pieces and nowhere else on those edges."""

    DISPLAY = Rect(0, 0, W, H)

    def zones(self):
        return compiled(settings(WRAPPED))["settings"]

    def test_the_pc_engine_crosses_on_each_piece_only(self):
        saved = self.zones()
        models = receiver.zone_models(saved["zones"], saved["peers"], {protocol.read_id(A)}, 40)
        self.assertEqual(len(models), 2)

        def fires(point, delta):
            for _peer, model in receiver.zone_models(saved["zones"], saved["peers"], {protocol.read_id(A)}, 40):
                for _ in range(6):
                    outcome = model.feed([self.DISPLAY], point, *delta, display_map={"0": self.DISPLAY})
                    if outcome.action == return_edge.CROSS:
                        return outcome
            return None

        self.assertIsNotNone(fires((W - 1, int(0.3 * H)), (30, 0)))
        self.assertIsNone(fires((W - 1, int(0.8 * H)), (30, 0)), "below the drawing the right edge is a wall")
        top = fires((int(0.9 * W), 0), (0, -30))
        self.assertIsNotNone(top, "round the corner, on the top")
        self.assertEqual(top.edge, "bottom")
        self.assertIsNone(fires((int(0.5 * W), 0), (0, -30)), "the rest of the top is a wall")

    def test_the_mac_engine_crosses_on_each_piece_only(self):
        saved = self.zones()

        def fires(point, delta):
            engine = mac_crossing.CrossingEngine.from_zones({"resistance_px": 40, "block_while_dragging": True},
                                                            saved["zones"], saved["peers"])
            x, y = point
            for index in range(8):
                step = engine.feed(x, y, *delta, (0, 0, W, H), now=index * 0.005, displays=[(0, 0, W, H)])
                if step.crossed:
                    return step
            return None

        self.assertIsNotNone(fires((W - 1, 0.3 * H), (30, 0)))
        self.assertIsNone(fires((W - 1, 0.8 * H), (30, 0)))
        self.assertIsNotNone(fires((0.9 * W, 0), (0, -30)))
        self.assertIsNone(fires((0.5 * W, 0), (0, -30)))


class DrawnEndToEnd(e2e.Pair):
    def test_a_drawing_round_a_corner_crosses_on_both_edges_and_nowhere_else(self):
        self.assertTrue(self.place(self.mac, self.pc, "right"))
        self.settled()
        drawing = {"display": "0", "path": [{"side": "right", "span": [0.0, 0.5]}, {"side": "top", "span": [0.75, 1.0]}]}
        self.assertTrue(self.mac.shell.draw(self.pc, drawing))
        self.settled()
        self.assertIs(self.net.push(self.mac, "right", 0.8), self.mac, "the right edge below the drawing is a wall")
        self.assertIs(self.net.push(self.mac, "top", 0.4), self.mac, "the top before the drawing is a wall")
        self.assertIs(self.net.push(self.mac, "right", 0.25), self.pc)
        self.assertIs(self.net.push(self.pc, "left"), self.mac)
        self.assertIs(self.net.push(self.mac, "top", 0.9), self.pc, "round the corner")
        self.assertEqual(self.net.bad_zones(), [])
        self.assertTrue(self.mac.shell.draw(self.pc, None))
        self.settled()
        self.assertIs(self.net.push(self.pc, "left"), self.mac)
        self.assertIs(self.net.push(self.mac, "right", 0.8), self.pc, "cleared: the whole edge again")


if __name__ == "__main__":
    unittest.main()
