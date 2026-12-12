"""Current-destination hold must leave input ownership and press origins intact."""

import unittest
from types import SimpleNamespace

from core.owner import Owner, Send, TAKE_WAIT


class CrossingHoldTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        self.owner = Owner("A", lambda: self.now)
        for peer in ("B", "C"):
            self.owner.link_up(peer, True)

    def away(self):
        self.owner.go("B")
        self.owner.accept("B", {"route": self.owner.route})

    def request(self):
        actions = self.owner.toggle_crossing_hold(True)
        requests = [a.message["data"] for a in actions
                    if isinstance(a, Send) and a.message["type"] == "crossing_hold"]
        self.assertEqual(len(requests), 1)
        return requests[0]

    def ack(self, request, **changes):
        data = dict(request, accepted=True, local_held=False)
        data.update(changes)
        return self.owner.crossing_hold_result("B", data)

    def test_home_hold_blocks_edges_but_explicit_jump_remains_possible(self):
        self.assertEqual(self.owner.toggle_crossing_hold(False), [])
        self.assertTrue(self.owner.crossing_paused)
        self.assertEqual(self.owner.go("B", edge="right", offset=0.5), [])
        self.owner.go("B")
        self.assertEqual(self.owner.on, "B")
        self.assertTrue(self.owner.crossing_paused)

    def test_home_hold_can_be_cleared_after_an_explicit_jump_to_any_peer(self):
        for supported in (False, True):
            with self.subTest(supported=supported):
                self.setUp()
                self.owner.toggle_crossing_hold(False)
                self.away()
                self.owner.input({"type": "keydown", "data": {"key": "ctrl"}})
                pressed = dict(self.owner._pressed["B"])
                self.owner.toggle_crossing_hold(supported)
                self.assertFalse(self.owner.crossing_paused)
                self.assertFalse(self.owner.crossing_hold_pending)
                self.assertEqual(self.owner.crossing_hold_reason, "")
                self.assertEqual(self.owner.on, "B")
                self.assertEqual(self.owner._pressed["B"], pressed)
                self.assertEqual(self.owner.input({"type": "keyup", "data": {"key": "ctrl"}}),
                                 [Send("B", {"type": "keyup", "data": {"key": "ctrl"}})])

    def test_remote_ack_preserves_held_key_and_button_until_their_real_releases(self):
        self.away()
        for kind, data in (("keydown", {"key": "ctrl"}), ("mousedown", {"button": "left"})):
            self.owner.input({"type": kind, "data": data})
        pressed = dict(self.owner._pressed["B"])
        request = self.request()
        self.assertTrue(self.owner.crossing_hold_pending)
        self.assertFalse(self.owner.crossing_paused)
        self.ack(request)
        self.assertTrue(self.owner.crossing_paused)
        self.assertEqual(self.owner.on, "B")
        self.assertEqual(self.owner._pressed["B"], pressed)
        self.assertFalse(self.owner._swallow)
        for kind, data in (("keyup", {"key": "ctrl"}), ("mouseup", {"button": "left"})):
            actions = self.owner.input({"type": kind, "data": data})
            self.assertEqual(actions, [Send("B", {"type": kind, "data": data})])

    def test_rapid_unhold_supersedes_delayed_ack(self):
        self.away()
        hold = self.request()
        unhold = self.request()
        self.assertFalse(unhold["held"])
        self.assertGreater(unhold["request_id"], hold["request_id"])
        self.ack(hold)
        self.assertTrue(self.owner.crossing_hold_pending)
        self.ack(unhold)
        self.assertFalse(self.owner.crossing_paused)
        self.assertFalse(self.owner.crossing_hold_pending)
        self.ack(hold)
        self.assertFalse(self.owner.crossing_paused)

    def test_timeout_unholds_same_visit_without_moving_or_claiming_success(self):
        self.away()
        request = self.request()
        self.assertEqual(self.owner.deadline(), self.now + TAKE_WAIT)
        self.now += TAKE_WAIT
        actions = self.owner.tick()
        cleanup = [a.message["data"] for a in actions if isinstance(a, Send)
                   and a.message["type"] == "crossing_hold"]
        self.assertEqual(len(cleanup), 1)
        self.assertFalse(cleanup[0]["held"])
        self.assertEqual(cleanup[0]["visit_route"], request["visit_route"])
        self.assertEqual(self.owner.on, "B")
        self.assertFalse(self.owner.crossing_paused)
        self.assertFalse(self.owner.crossing_hold_pending)
        self.assertEqual(self.owner.crossing_hold_reason, "timeout")
        self.ack(request)
        self.assertFalse(self.owner.crossing_paused)

    def test_stay_rearm_preserves_visit_binding_and_accepts_its_ack(self):
        self.away()
        request = self.request()
        self.owner.link_up("D", True)
        self.assertGreater(self.owner.route, request["route"])
        self.ack(request)
        self.assertTrue(self.owner.crossing_paused)

    def test_unsupported_and_wrong_visit_never_report_held(self):
        self.away()
        self.assertEqual(self.owner.toggle_crossing_hold(False), [])
        self.assertEqual(self.owner.on, "B")
        self.assertFalse(self.owner.crossing_paused)
        self.assertEqual(self.owner.crossing_hold_reason, "unsupported")
        request = self.request()
        self.ack(request, visit_route=request["visit_route"] + 1)
        self.assertFalse(self.owner.crossing_paused)
        self.assertTrue(self.owner.crossing_hold_pending)

    def test_receiver_local_hold_remains_visible_after_source_unhold(self):
        self.away()
        self.ack(self.request())
        self.ack(self.request(), local_held=True)
        self.assertTrue(self.owner.crossing_paused)
        self.assertFalse(self.owner.crossing_hold_requested)

    def test_pending_chain_is_cancelled_without_home_or_releasing_presses(self):
        self.away()
        self.owner.input({"type": "keydown", "data": {"key": "a"}})
        self.owner.switch("B", {"route": self.owner.route, "next": "C", "edge": "right", "offset": 0.5})
        self.owner.input({"type": "keyup", "data": {"key": "a"}})
        actions = self.owner.toggle_crossing_hold(True)
        self.assertEqual(self.owner.on, "B")
        self.assertIsNone(self.owner._wait)
        self.assertTrue(any(isinstance(a, Send) and a.message["type"] == "keyup" for a in actions))
        self.assertFalse(self.owner.crossing_paused)
        self.assertEqual(self.owner.crossing_hold_reason, "unstable")

    def test_edges_blocked_during_hold_but_home_and_link_loss_clear_it(self):
        self.away()
        request = self.request()
        self.assertEqual(self.owner.switch("B", {"route": self.owner.route, "next": "C", "edge": "right"}), [])
        self.assertEqual(self.owner.switch("B", {"route": self.owner.route, "next": "A", "edge": "left"}), [])
        self.ack(request)
        self.owner.go(None)
        self.assertIsNone(self.owner.on)
        self.assertFalse(self.owner.crossing_paused)
        self.away()
        self.ack(self.request())
        self.owner.link_down("B")
        self.assertIsNone(self.owner.on)
        self.assertFalse(self.owner.crossing_paused)

    def test_keyboard_only_lease_uses_local_hold_without_remote_control(self):
        self.owner.set_input_mode("keyboard")
        self.owner.go("B")
        self.owner.accept("B", {"route": self.owner.route, "inputs": "keyboard"})
        self.assertEqual(self.owner.toggle_crossing_hold(False), [])
        self.assertTrue(self.owner.crossing_paused)
        self.assertEqual(self.owner.on, "B")

    def test_late_ack_after_deadline_is_timeout_even_without_a_tick(self):
        self.away()
        request = self.request()
        self.now += TAKE_WAIT
        actions = self.ack(request)
        self.assertFalse(self.owner.crossing_paused)
        self.assertEqual(self.owner.crossing_hold_reason, "timeout")
        self.assertTrue(any(isinstance(a, Send) and a.message["type"] == "crossing_hold"
                            and not a.message["data"]["held"] for a in actions))

    def test_rejection_clears_request_without_moving(self):
        self.away()
        self.ack(self.request(), accepted=False)
        self.assertEqual(self.owner.on, "B")
        self.assertFalse(self.owner.crossing_hold_requested)
        self.assertFalse(self.owner.crossing_paused)
        self.assertFalse(self.owner.crossing_hold_pending)
        self.assertEqual(self.owner.crossing_hold_reason, "rejected")

    def test_peer_jump_and_old_ack_cannot_hold_replacement_visit(self):
        self.away()
        request = self.request()
        self.owner.go("C")
        self.owner.accept("C", {"route": self.owner.route})
        self.ack(request)
        self.assertEqual(self.owner.on, "C")
        self.assertFalse(self.owner.crossing_paused)
        self.assertFalse(self.owner.crossing_hold_pending)

    def test_initial_take_does_not_become_a_confirmed_visit_by_pressing_pause(self):
        self.owner.go("B")
        self.assertEqual(self.owner.toggle_crossing_hold(True), [])
        self.assertEqual(self.owner.crossing_hold_reason, "unstable")
        self.assertIsNotNone(self.owner._wait)
        self.assertFalse(self.owner.crossing_hold_requested)

    def test_forced_home_without_edge_overrides_remote_hold(self):
        self.away()
        self.ack(self.request())
        self.owner.switch("B", {"route": self.owner.route, "next": "A"})
        self.assertIsNone(self.owner.on)
        self.assertFalse(self.owner.crossing_paused)

    def test_receiver_local_pause_updates_after_unhold_ack_follow_same_live_binding(self):
        self.away()
        self.ack(self.request())
        unhold = self.request()
        self.ack(unhold, local_held=True)
        self.assertTrue(self.owner.crossing_paused)
        self.ack(unhold, local_held=False)
        self.assertFalse(self.owner.crossing_paused)
        self.assertEqual(self.owner.crossing_hold_reason, "")
        self.ack(unhold, local_held=True)
        self.assertTrue(self.owner.crossing_paused)
        self.assertEqual(self.owner.crossing_hold_reason, "local_held")
        self.assertFalse(self.owner.crossing_hold_requested)
        self.assertFalse(self.owner.crossing_hold_pending)

    def test_superseded_or_timed_out_bindings_cannot_apply_local_pause_updates(self):
        self.away()
        hold = self.request()
        self.ack(hold)
        unhold = self.request()
        self.ack(hold, local_held=True)
        self.ack(unhold)
        self.ack(hold, local_held=True)
        self.assertFalse(self.owner.crossing_paused)
        pending = self.request()
        self.now += TAKE_WAIT
        self.owner.tick()
        self.ack(unhold, local_held=True)
        self.ack(pending, local_held=True)
        self.assertFalse(self.owner.crossing_paused)
        self.assertEqual(self.owner.crossing_hold_reason, "timeout")

    def test_local_pause_update_cannot_restore_ended_visit_or_rejected_binding(self):
        self.away()
        request = self.request()
        self.ack(request)
        self.owner.go(None)
        self.away()
        self.ack(request, local_held=True)
        self.assertFalse(self.owner.crossing_paused)
        request = self.request()
        self.ack(request, accepted=False)
        self.ack(request, local_held=True)
        self.assertFalse(self.owner.crossing_paused)

    def test_initial_accept_reports_existing_local_pause_and_subscribes_to_updates(self):
        self.owner.go("B")
        self.owner.input({"type": "keydown", "data": {"key": "ctrl"}})
        pressed = dict(self.owner._pressed["B"])
        actions = self.owner.accept("B", {"route": self.owner.route, "crossing_local_held": True})
        request = next(a.message["data"] for a in actions if isinstance(a, Send)
                       and a.message["type"] == "crossing_hold")
        self.assertFalse(request["held"])
        self.assertTrue(self.owner.crossing_paused)
        self.assertFalse(self.owner.crossing_hold_requested)
        self.assertEqual(self.owner._pressed["B"], pressed)
        self.ack(request, local_held=True)
        self.ack(request, local_held=False)
        self.assertFalse(self.owner.crossing_paused)

    def test_stay_accept_does_not_remove_source_hold_or_restart_subscription(self):
        self.away()
        self.ack(self.request())
        self.owner.link_up("D", True)
        actions = self.owner.accept("B", {"route": self.owner.route, "crossing_local_held": False})
        self.assertEqual(actions, [])
        self.assertTrue(self.owner.crossing_paused)
        self.assertTrue(self.owner.crossing_hold_requested)

    def test_chain_arrival_subscribes_to_new_pointer_visit(self):
        self.away()
        self.owner.switch("B", {"route": self.owner.route, "next": "C"})
        actions = self.owner.accept("C", {"route": self.owner.route, "crossing_local_held": True})
        request = next(a for a in actions if isinstance(a, Send)
                       and a.message["type"] == "crossing_hold")
        self.assertEqual(request.peer, "C")
        self.assertEqual(request.message["data"]["visit_route"], self.owner._visit_route)
        self.assertFalse(request.message["data"]["held"])
        self.assertEqual(self.owner.on, "C")
        self.assertTrue(self.owner.crossing_paused)

    def test_keyboard_only_accept_never_subscribes_to_another_pointer_lease(self):
        self.owner.set_input_mode("keyboard")
        self.owner.go("B")
        actions = self.owner.accept("B", {"route": self.owner.route, "inputs": "keyboard",
                                          "crossing_local_held": True})
        self.assertEqual(actions, [])
        self.assertFalse(self.owner.crossing_paused)

    def test_headless_accept_defers_subscription_until_bound_media_is_ready(self):
        binding = {"visit_id": "1" * 32, "output_id": "2" * 32, "display_id": "vm",
                   "mode": {"width": 100}, "generation": 1}
        self.owner.go("B", display_peer={}, headless_binding=binding)
        route = self.owner.route
        actions = self.owner.accept("B", {"route": route, "display_peer": True,
                                          "crossing_local_held": True})
        self.assertEqual(actions, [])
        self.assertFalse(self.owner.crossing_hold_pending)
        visit = SimpleNamespace(media_binding=binding, state="ENTERING", complete_enter=lambda: True)
        media = SimpleNamespace(ready_for=lambda *args, **kwargs: True)
        actions = self.owner.headless_ready("B", route=route, visit=visit, media_session=media,
                                            decoded_idr=True, reciprocal_accepted=True)
        self.assertTrue(any(isinstance(a, Send) and a.message["type"] == "crossing_hold" for a in actions))
        self.assertTrue(self.owner.crossing_hold_pending)
        self.assertTrue(self.owner.crossing_paused)


if __name__ == "__main__":
    unittest.main()
