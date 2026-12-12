"""A local desktop edge crosses the display once its switch is accepted."""

import unittest

from core import local_actions, return_edge, virtual_desktops
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


PEER = "AQEBAQEBAQEBAQEBAQEBAQ"


class Backend:
    def __init__(self):
        self.point = (-100, 0)
        self.rects = {"A": return_edge.Rect(-100, -50, 200, 100),
                      "B": return_edge.Rect(100, 20, 80, 200)}
        self.flags = dict(effects=False, resistance_px=10, topology=1)
        self.status = "accepted"
        self.placements = []
        self.switches = []

    def state(self):
        return dict(self.flags)

    def displays(self):
        return dict(self.rects)

    def pointer(self):
        return self.point

    def place(self, point):
        self.point = point
        self.placements.append(point)

    def switch(self, decision):
        self.switches.append(decision)
        return self.status

    def feedback(self, decision):
        pass

    def save(self, config):
        pass


class Traversal(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.backend = Backend()

    def runtime(self, edge="left", action="next", **extra):
        row = dict(id="cross", display="A", shape="edge", edge=edge,
                   action=action, enabled=True, **extra)
        return local_actions.Runtime(self.backend, dict(actions=[row]),
                                     clock=lambda: self.now)

    def test_four_edges_land_on_same_display_with_residual_movement(self):
        for edge, point, delta, expected in (
                ("left", (-100, 0), (-20, 8), (85, 8)),
                ("right", (99, 0), (20, 8), (-86, 8)),
                ("top", (0, -50), (8, -20), (8, 35)),
                ("bottom", (0, 49), (8, 20), (8, -36))):
            with self.subTest(edge=edge):
                self.backend = Backend()
                self.backend.point = point
                runtime = self.runtime(edge, "previous")
                self.assertEqual(runtime.motion(*delta), (True, True))
                self.assertEqual(self.backend.placements, [expected])
                self.assertIsNone(self.backend.switches[0].position)
                self.assertEqual(runtime.last_decision.kind, "accepted")

    def test_interior_crossing_consumes_resistance_once_and_preserves_tangent(self):
        self.backend.point = (-90, 0)
        runtime = self.runtime()
        runtime.motion(-30, 12)
        self.assertEqual(self.backend.placements, [(85, 12)])

    def test_queued_switch_buffers_motion_and_completion_places_once(self):
        self.backend.status = "queued"
        runtime = self.runtime()
        runtime.motion(-20, 8)
        request = self.backend.switches[0].request_id
        self.assertEqual(self.backend.placements, [])
        self.assertEqual(runtime.motion(-15, 3), (True, True))
        self.assertEqual(runtime.motion(5, -2), (True, True))
        result = runtime.complete(request, "observed")
        self.assertEqual((result.kind, result.position), ("observed", (75, 9)))
        self.assertEqual(self.backend.placements, [(75, 9)])
        self.backend.point = (60, 9)
        runtime.complete(request, "accepted")
        self.assertEqual(self.backend.point, (60, 9))
        self.assertEqual(self.backend.placements, [(75, 9)])

    def test_failure_and_unsupported_never_move_pointer(self):
        for status in ("failed_unknown", "unsupported", "boundary"):
            with self.subTest(status=status):
                self.backend = Backend()
                self.backend.status = status
                runtime = self.runtime()
                runtime.motion(-20, 0)
                self.assertEqual(self.backend.placements, [])
        self.backend = Backend()
        self.backend.flags["supported"] = ()
        self.runtime().motion(-20, 0)
        self.assertEqual(self.backend.placements, [])
        self.assertEqual(self.backend.switches, [])

    def test_completion_revalidates_safety_and_context_before_landing(self):
        for change in (dict(paused=True), dict(locked=True), dict(permission=False),
                       dict(buttons=True), dict(modifiers=True), dict(topology=2)):
            with self.subTest(change=change):
                self.backend = Backend()
                self.backend.status = "queued"
                runtime = self.runtime()
                runtime.motion(-20, 0)
                request = self.backend.switches[0].request_id
                self.backend.flags.update(change)
                result = runtime.complete(request, "observed")
                self.assertIsNone(result.position)
                self.assertEqual(self.backend.placements, [])
                self.assertFalse(runtime.request_active(request))

    def test_observed_foreground_change_is_expected_after_a_desktop_switch(self):
        self.backend.status = "queued"
        runtime = self.runtime()
        runtime.motion(-20, 0)
        request = self.backend.switches[0].request_id
        self.backend.flags.update(window="new", app="new", fullscreen="windowed")
        runtime.tick()
        runtime.complete(request, "observed")
        self.assertEqual(self.backend.placements, [(85, 0)])

    def test_unreadable_completion_state_cancels_instead_of_leaving_a_late_warp(self):
        self.backend.status = "queued"
        runtime = self.runtime()
        runtime.motion(-20, 0)
        request = self.backend.switches[0].request_id

        def unavailable():
            raise RuntimeError("state unavailable")

        self.backend.state = unavailable
        with self.assertLogs(local_actions.LOGGER, level="ERROR"):
            result = runtime.complete(request, "observed")
        self.assertEqual(result.kind, "failed_unknown")
        self.assertEqual(self.backend.placements, [])
        self.assertFalse(runtime.request_active(request))

    def test_late_cancelled_or_changed_geometry_completion_never_lands(self):
        for cancellation in ("timeout", "cancel", "geometry", "settings"):
            with self.subTest(cancellation=cancellation):
                self.backend = Backend()
                self.backend.status = "queued"
                runtime = self.runtime()
                runtime.motion(-20, 0)
                request = self.backend.switches[0].request_id
                if cancellation == "timeout":
                    self.now += 2.1
                elif cancellation == "cancel":
                    runtime.cancel()
                elif cancellation == "settings":
                    runtime.replace({})
                else:
                    self.backend.rects["A"] = return_edge.Rect(-100, -50, 100, 100)
                runtime.complete(request, "observed")
                self.assertEqual(self.backend.placements, [])

    def test_arrival_guard_allows_progress_and_next_deliberate_departure(self):
        runtime = self.runtime()
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.point, (85, 0))
        self.assertEqual(runtime.motion(100, 0), (False, True))
        self.backend.point = (85, 0)
        self.assertEqual(runtime.motion(-160, 0), (False, False))
        self.backend.point = (-100, 0)
        runtime.motion(-20, 0)
        self.assertEqual(len(self.backend.switches), 2)

    def test_request_count_never_substitutes_for_a_verified_last_desktop(self):
        runtime = self.runtime(continuation=PEER, push_count=2)
        self.backend.handoff = lambda decision: "accepted"
        runtime.motion(-20, 0)
        first = self.backend.switches[0].request_id
        runtime.complete(first, "observed")
        runtime.motion(-20, 0)
        self.backend.point = (-100, 0)
        runtime.motion(-20, 0)
        second = self.backend.switches[1].request_id
        runtime.complete(second, "observed")
        runtime.motion(-20, 0)
        self.backend.point = (-100, 0)
        runtime.motion(-20, 0)
        self.assertEqual(runtime.last_decision.kind, "accepted")
        self.assertEqual(len(self.backend.switches), 3)
        runtime.motion(-20, 0)
        self.backend.point = (-100, 0)
        self.backend.flags["terminal"] = dict(authoritative=True, fresh=True, terminal=True,
                                              topology=1, direction="next")
        runtime.invalidate()
        runtime.motion(-20, 0)
        self.assertEqual(runtime.last_decision.kind, "machine")
        self.assertEqual(len(self.backend.switches), 3)

    def test_queued_request_does_not_count_or_handoff_until_completed(self):
        self.backend.status = "queued"
        runtime = self.runtime(continuation=PEER, push_count=1)
        runtime.motion(-20, 0)
        request = self.backend.switches[0].request_id
        runtime.motion(-200, 0)
        self.assertEqual(len(self.backend.switches), 1)
        self.assertNotEqual(runtime.last_decision.kind, "machine")
        runtime.complete(request, "observed")
        self.assertEqual(self.backend.point, (-100, 0))
        self.backend.handoff = lambda decision: "accepted"
        runtime.motion(-20, 0)
        self.assertEqual(runtime.last_decision.kind, "switch")
        self.assertEqual(len(self.backend.switches), 2)

    def test_continuation_alone_reserves_only_its_selected_machine_contact(self):
        runtime = self.runtime(continuation=PEER)
        self.backend.flags["machine_zones"] = [dict(
            display="A", shape="edge", edge="left", span=[0, 1], peer=PEER)]
        runtime.motion(-20, 0)
        self.assertEqual(len(self.backend.switches), 1)
        self.assertNotIn("conflict", runtime.config["actions"][0])

    def test_accepted_edge_request_is_final_and_no_timeout_can_snap_back(self):
        runtime = self.runtime()
        runtime.motion(-20, 0)
        request = self.backend.switches[0].request_id
        self.assertFalse(runtime.request_active(request))
        self.backend.point = (40, 0)
        self.now = 3
        runtime.tick()
        runtime.complete(request, "observed")
        self.assertEqual(self.backend.point, (40, 0))
        self.assertNotEqual(runtime.last_decision.kind, "failed_unknown")

    def test_terminal_proof_skips_switch_and_failure_cannot_invent_it(self):
        runtime = self.runtime(continuation=PEER)
        self.backend.flags["terminal"] = dict(authoritative=True, fresh=True, terminal=True,
                                              topology=1, direction="next")
        self.backend.handoff = lambda decision: "accepted"
        runtime.motion(-20, 0)
        self.assertEqual(runtime.last_decision.kind, "machine")
        self.assertEqual(self.backend.placements, [])
        self.assertEqual(self.backend.switches, [])

    def test_hotkey_remote_numbered_escape_and_corner_do_not_gain_wrapping(self):
        rows = [dict(shape="hotkey", action="next", hotkey="ctrl+shift+1"),
                dict(shape="edge", action="next", peer=PEER, edge="left"),
                dict(shape="edge", action="desktop", desktop=2, edge="left"),
                dict(shape="edge", action="escape", target="next", edge="left"),
                dict(shape="corner", action="next", corner="top_left", edge="left")]
        for fields in rows:
            with self.subTest(fields=fields):
                engine = virtual_desktops.Engine(dict(actions=[dict(
                    id="other", display="A", enabled=True, **fields)]), clock=lambda: self.now)
                row = engine.config["actions"][0]
                decision = engine.trigger(row, self.backend.rects, (-100, -50),
                                          fullscreen="confirmed", supported=("switch", "escape", "numbered"))
                self.assertEqual(decision.kind, "switch")
                completed = engine.complete(decision.request_id, "observed")
                self.assertIsNone(completed.position)


if __name__ == "__main__":
    unittest.main()
