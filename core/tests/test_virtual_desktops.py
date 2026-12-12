"""Local actions must never become routes, cycle from bursts, or infer a desktop boundary."""

import copy
import unittest

from core import return_edge
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from core import virtual_desktops as vd


def zone(action="wrap", edge="left", **fields):
    return dict(id="z", display="A", shape="edge", edge=edge, action=action,
                enabled=True, **fields)


class Persistence(unittest.TestCase):
    def test_upgrade_is_off_and_keeps_only_local_bindings(self):
        for platform, previous, following in (
                ("mac", "ctrl+left", "ctrl+right"),
                ("windows", "ctrl+cmd+left", "ctrl+cmd+right"),
                ("linux_x11", "cmd+page_up", "cmd+page_down"),
                ("wayland", "cmd+page_up", "cmd+page_down")):
            config = vd.normalise(None, platform=platform)
            self.assertEqual(config["actions"], [])
            self.assertEqual(config["shortcuts"]["previous"], previous)
            self.assertEqual(config["shortcuts"]["next"], following)
            self.assertEqual(config["shortcuts"]["normal"], "")

    def test_a_numbered_desktop_without_a_shortcut_keeps_no_tick(self):
        config = vd.normalise({"numbered_shortcuts": {"1": "ctrl+1", "2": "", "3": "not a chord"},
                               "numbered_checked": {"1": True, "2": True, "3": True}}, platform="windows")
        self.assertEqual(config["numbered_checked"], {"1": True, "2": False, "3": False})

    def test_malformed_rows_chords_and_unknown_fields_cannot_become_routes(self):
        value = {"actions": [None, {}, zone(display_bad="B"), zone(id_bad="y")],
                 "shortcuts": {"next": "shift+x", "previous": ["ctrl", "left"],
                               "normal": "ctrl+1"}, "layout": {"leak": True}}
        saved = copy.deepcopy(value)
        config = vd.normalise(value)
        self.assertEqual(value, saved)
        self.assertEqual(len(config["actions"]), 1)
        self.assertNotIn("layout", config)
        self.assertNotIn("display_bad", config["actions"][0])
        self.assertEqual(config["shortcuts"], {"next": "", "previous": "", "normal": "ctrl+1"})

    def test_invalid_geometry_numbers_and_missing_display_are_rejected(self):
        rows = [zone(span=[0, float("nan")]), zone(span=[.8, .2]),
                zone(shape_bad="rectangle", span=[-1, 1]),
                dict(zone(), display=""), dict(zone("escape"), shape="rectangle", rect=[0, 0, 2, 1]),
                dict(zone("next"), shape="corner", corner="not_a_corner"),
                zone(edge="unknown"), zone("escape", target="invented")]
        self.assertEqual(vd.normalise({"actions": rows})["actions"], [])

    def test_new_rows_default_disabled_and_conflict_latch_survives_normalisation(self):
        row = zone()
        del row["enabled"]
        self.assertFalse(vd.normalise({"actions": [row]})["actions"][0]["enabled"])
        row.update(enabled=True, conflict="machine")
        self.assertEqual(vd.normalise({"actions": [row]})["actions"][0]["conflict"], "machine")

    def test_ssh_action_round_trips_with_only_supported_local_shapes(self):
        row = dict(id="ssh", display="A", shape="corner", edge="right", corner="top_right",
                   action="ssh", ssh={"host": "lab.example", "user": "sam", "port": 22,
                                      "peer": "AQEBAQEBAQEBAQEBAQEBAQ"}, enabled=True)
        self.assertEqual(vd.normalise({"actions": [row]})["actions"], [row])
        for shape in ("rectangle",):
            self.assertEqual(vd.normalise({"actions": [{**row, "shape": shape, "rect": [0, 0, .2, .2]}]})["actions"], [])
        self.assertEqual(vd.normalise({"actions": [{**row, "peer": "AQEBAQEBAQEBAQEBAQEBAQ"}]})["actions"], [])
        self.assertEqual(vd.normalise({"actions": [{**row, "peer": ""}]})["actions"], [])
        self.assertEqual(vd.normalise({"actions": [{**row, "continuation": "peer"}]})["actions"], [])
        self.assertEqual(vd.normalise({"actions": [{**row, "push_count": 2}]})["actions"], [])

    def test_unknown_action_rows_are_dropped_without_affecting_valid_rows(self):
        ssh = dict(id="ssh", display="A", shape="corner", edge="right", corner="top_right",
                   action="ssh", ssh={"alias": "lab"}, enabled=True)
        unknown = {**ssh, "id": "future", "action": "newer-action"}
        rows = vd.normalise({"actions": [unknown, ssh]})["actions"]
        self.assertEqual([row["id"] for row in rows], ["ssh"])


class Actions(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        self.displays = {"A": return_edge.Rect(-100, -50, 200, 100),
                         "B": return_edge.Rect(100, -50, 80, 100)}
        self.make()

    def make(self, rows=None, **config):
        self.engine = vd.Engine(dict(actions=[zone()] if rows is None else rows, **config),
                                clock=lambda: self.now)

    def feed(self, pointer=(-100, 0), dx=-120, dy=0, **state):
        state.setdefault("effects", False)
        return self.engine.feed(self.displays, pointer, dx, dy, **state)

    def test_default_off_and_removed_display_never_fall_back_to_another(self):
        self.make([])
        self.assertEqual(self.feed().kind, "pass")
        self.make([dict(zone(), display="absent")])
        self.assertEqual(self.feed().kind, "pass")

    def test_four_same_display_wraps_and_preserved_orthogonal_coordinate(self):
        for edge, pointer, delta, landing in (
                ("left", (-100, 7), (-120, 0), (95, 7)),
                ("right", (99, 7), (120, 0), (-96, 7)),
                ("top", (5, -50), (0, -120), (5, 45)),
                ("bottom", (5, 49), (0, 120), (5, -46))):
            with self.subTest(edge=edge):
                self.make([zone(edge=edge)])
                result = self.feed(pointer, *delta)
                self.assertEqual((result.kind, result.position), ("wrap", landing))
                self.assertEqual(result.action["display"], "A")

    def test_pressure_accumulates_and_decays_like_existing_crossings(self):
        self.assertEqual(self.feed(dx=-80).kind, "hold")
        self.now += .2
        self.assertEqual(self.feed(dx=-80).kind, "hold")
        self.assertEqual(self.feed(dx=-20).kind, "wrap")

    def test_partial_stretch_and_corner_reservation(self):
        self.make([zone(span=[.4, .6])])
        self.assertEqual(self.feed(pointer=(-100, -40)).kind, "pass")
        self.assertEqual(self.feed(pointer=(-100, 0)).kind, "wrap")
        self.make([zone(), dict(zone("next"), id="corner", shape="corner", corner="top_left")])
        result = self.feed(pointer=(-100, -50), dx=-120, dy=-120)
        self.assertEqual((result.kind, result.action["id"]), ("switch", "corner"))

    def test_corner_requires_diagonal_push(self):
        self.make([dict(zone("next"), shape="corner", corner="top_left")])
        self.assertEqual(self.feed(pointer=(-100, -50), dx=-120).kind, "pass")
        self.assertEqual(self.feed(pointer=(-100, -50), dx=-120, dy=-120).kind, "switch")

    def test_wrap_ties_choose_horizontal_but_first_threshold_wins(self):
        rows = [zone(edge="top"), dict(zone(), id="left")]
        self.make(rows)
        result = self.feed(pointer=(-100, -50), dx=-120, dy=-120)
        self.assertEqual(result.action["edge"], "left")
        self.make(rows)
        self.feed(pointer=(-100, -50), dx=-20, dy=-90)
        result = self.feed(pointer=(-100, -50), dx=-120, dy=-40)
        self.assertEqual(result.action["edge"], "top")

    def test_machine_conflicts_are_latched_even_when_peer_is_offline(self):
        machine = dict(zone("machine"), peer="peer", online=False)
        self.assertEqual(self.feed(machine_zones=[machine]).kind, "pass")
        self.assertEqual(self.engine.config["actions"][0]["conflict"], "machine")
        self.assertEqual(self.feed(machine_zones=[]).kind, "pass")
        persisted = copy.deepcopy(self.engine.config)
        self.make([], **{k: v for k, v in persisted.items() if k != "actions"})
        self.engine = vd.Engine(persisted, clock=lambda: self.now)
        self.assertEqual(self.feed().kind, "pass")

    def test_conflict_on_any_stretch_disables_the_whole_assignment(self):
        machine = dict(zone("machine", span=[0, .2]), peer="p")
        self.assertEqual(self.feed(pointer=(-100, 20), machine_zones=[machine]).kind, "pass")
        self.assertEqual(self.engine.config["actions"][0]["conflict"], "machine")

    def test_reserved_machine_corner_blocks_overlapping_wrap_assignment(self):
        machine = dict(zone("machine"), shape="corner", corner="top_left")
        self.assertEqual(self.feed(machine_zones=[machine]).kind, "pass")
        self.assertEqual(self.engine.config["actions"][0]["conflict"], "machine")

    def test_separate_corner_assignments_keep_their_own_footprints(self):
        self.make([dict(zone("next"), shape="corner", corner="top_left"),
                   dict(zone("previous", "right"), id="other", shape="corner", corner="bottom_right")])
        result = self.feed(pointer=(99,49), dx=120, dy=120)
        self.assertEqual((result.kind, result.chord), ("switch", "ctrl+left"))
        self.assertTrue(all("conflict" not in row for row in self.engine.config["actions"]))

    def test_desktop_wins_malformed_overlap_without_wrap_fallback(self):
        self.make([zone(), dict(zone("next"), id="next")])
        result = self.feed()
        self.assertEqual(result.kind, "switch")
        self.assertEqual(self.engine.config["actions"][0]["conflict"], "desktop")

    def test_confirmed_escape_overrides_machine_and_fullscreen_hold(self):
        self.make([zone("escape", target="normal")], shortcuts={"normal": "ctrl+1"})
        result = self.feed(fullscreen="confirmed", fullscreen_hold=True,
                           machine_zones=[zone("machine")])
        self.assertEqual((result.kind, result.chord), ("switch", "ctrl+1"))

    def test_unknown_and_excluded_fullscreen_leave_underlying_hold(self):
        rows = [zone(), dict(zone("escape", target="normal"), id="escape")]
        for fullscreen, app in (("unknown", ""), ("suspected", ""), ("confirmed", "game")):
            self.make(rows, shortcuts={"normal": "ctrl+1"}, excluded_apps=["game"])
            result = self.feed(fullscreen=fullscreen, app=app, fullscreen_hold=True)
            self.assertEqual(result.kind, "hold")
            self.assertIsNone(result.chord)

    def test_windowed_escape_restores_underlying_wrap(self):
        self.make([zone(), dict(zone("escape", target="next"), id="escape")])
        self.assertEqual(self.feed(fullscreen="windowed").kind, "wrap")

    def test_interior_escape_requires_uninterrupted_500ms_dwell_and_leaving_rearms(self):
        self.make([dict(zone("escape", target="next"), shape="rectangle", rect=[.2,.2,.3,.3])])
        initial = self.feed(pointer=(-40,-20), dx=1, fullscreen="confirmed")
        self.assertEqual(initial.kind, "dwell")
        self.assertIsNone(initial.position)
        self.now += .49
        self.assertEqual(self.feed(pointer=(-40,-20), dx=0, fullscreen="confirmed").kind, "dwell")
        self.feed(pointer=(1,1), dx=0, fullscreen="confirmed")
        self.now += .1
        self.assertEqual(self.feed(pointer=(-40,-20), dx=0, fullscreen="confirmed").kind, "dwell")
        self.now += .5
        result = self.feed(pointer=(-40,-20), dx=0, fullscreen="confirmed")
        self.assertEqual(result.kind, "switch")
        self.engine.complete(result.request_id, "observed")
        self.now += 1
        self.assertTrue(self.feed(pointer=(-40,-20), dx=0, fullscreen="confirmed").suppress_all)
        self.feed(pointer=(1,1), dx=0, fullscreen="confirmed")
        self.assertFalse(self.feed(pointer=(-40,-20), dx=0, fullscreen="confirmed").suppress_all)

    def test_all_safety_guards_cancel_pressure_and_prevent_escape(self):
        for guard in (dict(paused=True), dict(locked=True), dict(permission=False),
                      dict(buttons=True), dict(modifiers=True)):
            with self.subTest(guard=guard):
                self.make([zone("escape", target="next")])
                self.feed(dx=-100, fullscreen="confirmed")
                self.assertEqual(self.feed(fullscreen="confirmed", **guard).kind, "pass")
                self.assertEqual(self.feed(dx=-20, fullscreen="confirmed").kind, "hold")

    def test_effect_pause_is_nonblocking_and_retreat_button_or_topology_cancel(self):
        for cancellation in (dict(dx=1), dict(buttons=True), dict(topology=2)):
            self.make()
            cue = self.feed(effects=True, topology=1)
            self.assertEqual((cue.kind, cue.delay), ("cue", .08))
            self.now += .04
            state = dict(effects=True, topology=1, dx=0)
            state.update(cancellation)
            self.assertNotEqual(self.feed(**state).kind, "wrap")
            self.now += .08
            self.assertNotEqual(self.feed(dx=0, effects=True, topology=state["topology"]).kind, "wrap")

    def test_effect_pause_resolves_once_at_deadline(self):
        cue = self.feed(effects=True)
        self.now += .079
        self.assertEqual(self.feed(dx=0, effects=True).kind, "cue")
        self.now += .0011
        self.assertEqual(self.feed(dx=0, effects=True).kind, "wrap")
        self.assertTrue(self.feed(pointer=(95,0), dx=120).suppress_all)

    def test_landing_suppresses_all_actions_until_twelve_pixel_inward_retreat(self):
        self.make([zone(), dict(zone("next", edge="right"), id="next")])
        self.assertEqual(self.feed().kind, "wrap")
        self.assertTrue(self.feed(pointer=(95,0), dx=120).suppress_all)
        self.feed(pointer=(95,0), dx=-11)
        self.assertTrue(self.feed(pointer=(84,0), dx=120).suppress_all)
        self.feed(pointer=(84,0), dx=-1)
        self.assertEqual(self.feed(pointer=(99,0), dx=120).kind, "switch")

    def test_desktop_intent_does_not_depend_on_edge_and_lands_opposite_after_success(self):
        self.make([zone("next", edge="top")])
        result = self.feed(pointer=(12,-50), dx=0, dy=-120)
        self.assertEqual((result.kind, result.chord, result.position), ("switch", "ctrl+right", None))
        self.assertEqual(self.engine.complete(result.request_id, "accepted").position, (12,45))

    def test_one_request_in_flight_and_two_second_timeout_is_unknown_not_boundary(self):
        self.make([zone("next", continuation="peer")])
        result = self.feed()
        self.assertEqual(self.engine.complete(result.request_id, "queued").kind, "pass")
        self.assertTrue(self.feed().suppress_all)
        self.now += 2.01
        timed_out = self.feed(dx=0)
        self.assertEqual(timed_out.kind, "failed_unknown")
        self.assertIsNone(timed_out.peer)
        self.assertEqual(self.engine.complete(result.request_id, "observed").kind, "pass")

    def test_completion_distinguishes_observation_boundary_unsupported_and_unknown(self):
        for status in ("observed", "boundary", "unsupported", "failed_unknown"):
            self.make([zone("next", continuation="peer")])
            result = self.feed()
            final = self.engine.complete(result.request_id, status)
            self.assertEqual(final.kind, status)
            self.assertIsNone(final.peer)

    def test_only_fresh_authoritative_matching_terminal_proof_may_continue(self):
        valid = dict(authoritative=True, fresh=True, topology=5, direction="next", terminal=True)
        for proof in (None, {}, dict(valid, authoritative=False), dict(valid, fresh=False),
                      dict(valid, topology=4), dict(valid, direction="previous")):
            self.make([zone("next", continuation="peer")])
            self.assertEqual(self.feed(topology=5, terminal=proof).kind, "switch")
        self.make([zone("next", continuation="peer")])
        result = self.feed(topology=5, terminal=valid)
        self.assertEqual((result.kind, result.peer, result.chord), ("machine", "peer", None))

    def test_permission_and_capability_failure_never_inject_or_wrap_fallback(self):
        self.make([zone("next")], shortcuts={"next": ""})
        self.assertEqual(self.feed().kind, "unsupported")
        self.make()
        self.assertEqual(self.feed(supported=("switch",)).kind, "unsupported")
        self.make([zone("next")])
        self.assertEqual(self.feed(supported=("wrap",)).kind, "unsupported")

    def test_window_topology_and_geometry_changes_cancel_pressure(self):
        for change in (dict(window="new"), dict(topology=2)):
            self.make()
            self.feed(dx=-100, window="old", topology=1)
            state = dict(window="old", topology=1)
            state.update(change)
            self.assertEqual(self.feed(dx=-20, **state).kind, "hold")
        self.make()
        self.feed(dx=-100)
        self.displays["A"] = return_edge.Rect(-100,-50,200,110)
        self.assertEqual(self.feed(dx=-20).kind, "hold")

    def test_nonfinite_motion_cannot_accumulate_pressure(self):
        self.feed(dx=-100)
        self.assertEqual(self.feed(dx=float("nan")).kind, "pass")
        self.assertEqual(self.feed(dx=-20).kind, "hold")

    def test_tiny_display_wrap_is_clamped_inside_same_display(self):
        self.displays = {"A": return_edge.Rect(-2,-1,3,2)}
        result = self.feed(pointer=(-2,0))
        self.assertEqual((result.kind, result.position), ("wrap", (-2,0)))

    def test_motion_reaching_an_internal_seam_is_held_before_native_travel(self):
        self.make([zone(edge="right")])
        result = self.feed(pointer=(95,0), dx=20)
        self.assertEqual((result.kind, result.position), ("hold", (99,0)))
        self.assertAlmostEqual(result.pressure, 16/120)
        result = self.feed(pointer=(99,0), dx=104)
        self.assertEqual((result.kind, result.position), ("wrap", (-96,0)))

    def test_interior_motion_only_arms_the_stretch_it_intersects(self):
        self.make([zone(edge="right", span=[.4,.6])])
        self.assertEqual(self.feed(pointer=(80,-45), dx=40, dy=10).kind, "pass")
        result = self.feed(pointer=(80,-10), dx=40, dy=20)
        self.assertEqual((result.kind, result.position), ("hold", (99,10)))
        self.assertAlmostEqual(result.pressure, 21/120)

    def test_removed_landing_display_does_not_block_other_machine_actions(self):
        self.feed()
        del self.displays["A"]
        result = self.feed(pointer=(150,0), dx=1, topology=2)
        self.assertFalse(result.suppress_all)

    def test_pending_traversal_holds_motion_for_its_single_successful_landing(self):
        self.make([zone("next")])
        result = self.feed()
        self.engine.complete(result.request_id, "queued")
        pending = self.feed(pointer=(-50,0), dx=20)
        self.assertTrue(pending.suppress_all)
        self.assertEqual(pending.kind, "hold")
        self.assertIsNone(pending.position)
        self.assertEqual(self.engine.complete(result.request_id, "observed").position, (99,0))

    def test_cancelled_or_expired_request_cannot_run_a_queued_backend_chord(self):
        self.make([zone("next")])
        result = self.feed()
        self.assertTrue(self.engine.request_active(result.request_id))
        self.assertFalse(self.engine.request_active(result.request_id + 1))
        self.engine.complete(result.request_id, "queued")
        self.assertTrue(self.engine.request_active(result.request_id))
        self.now += 2.01
        self.assertFalse(self.engine.request_active(result.request_id))
        self.engine.cancel()
        self.assertFalse(self.engine.request_active(result.request_id))

    def test_one_inward_move_rearms_before_a_fresh_outward_push(self):
        self.make([zone(), dict(zone("next", edge="right"), id="next")])
        self.feed()
        self.feed(pointer=(95,0), dx=-12)
        self.assertEqual(self.feed(pointer=(83,0), dx=140).kind, "switch")

    def test_late_completion_is_unknown_even_without_an_intervening_pointer_event(self):
        self.make([zone("next")])
        result = self.feed()
        self.now += 2.01
        self.assertEqual(self.engine.complete(result.request_id, "observed").kind, "failed_unknown")

    def test_window_change_cancels_pending_request_with_visible_unknown_result(self):
        self.make([dict(zone("next", continuation="peer"), shape="corner", corner="top_left")])
        result = self.feed(pointer=(-100,-50), dy=-120, window="old")
        self.engine.complete(result.request_id, "accepted")
        cancelled = self.feed(pointer=(-90,0), dx=1, window="new")
        self.assertEqual((cancelled.kind, cancelled.request_id), ("failed_unknown", result.request_id))
        self.assertIsNone(cancelled.peer)
        self.assertFalse(self.engine.request_active(result.request_id))
        self.assertEqual(self.engine.complete(result.request_id, "observed").kind, "pass")

    def test_leaving_a_partial_wrap_stretch_cancels_its_cue(self):
        self.make([zone(span=[.4,.6])])
        self.assertEqual(self.feed(effects=True).kind, "cue")
        self.now += .04
        self.assertEqual(self.feed(pointer=(-100,30), dx=0, effects=True).kind, "pass")
        self.now += .1
        self.assertNotEqual(self.feed(dx=0, effects=True).kind, "wrap")

    def test_bad_resistance_falls_back_to_existing_threshold(self):
        for threshold in ("bad", None, float("inf"), -1):
            self.make()
            self.assertEqual(self.feed(dx=-100, resistance_px=threshold).kind, "hold")
            self.assertEqual(self.feed(dx=-20, resistance_px=threshold).kind, "wrap")

    def test_second_duplicate_assignment_is_inactive_not_an_alternate_fallback(self):
        self.make([zone(), dict(zone(), id="duplicate")])
        self.assertEqual(self.feed().action["id"], "z")
        self.assertEqual(self.engine.config["actions"][1]["conflict"], "assignment")


if __name__ == "__main__":
    unittest.main()
