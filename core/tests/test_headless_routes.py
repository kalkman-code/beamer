import unittest
from unittest import mock

from core import headless_routes, headless_visit, owner, protocol, return_edge
from core.tests import made_up_time
from core.tests.responder_harness import Machine, entry, reset_receiver_cursor


@made_up_time.each_test
class HeadlessRouteTests(unittest.TestCase):
    def setUp(self):
        self.displays = {"laptop": {"x": 0, "y": 0, "w": 1512, "h": 982}}
        self.machine_id = protocol.id_text(b"L" * 16)
        self.peer_id = protocol.id_text(b"M" * 16)

    def compile(self, **overrides):
        fields = dict(
            displays=self.displays,
            machine_id=self.machine_id,
            peer=self.peer_id,
            source_display="laptop",
            output_display="virtual-session-7",
            side="right",
            contact_span=(0.2, 0.8),
            target_span=(0.1, 0.7),
            live=True,
            authorised=True,
        )
        fields.update(overrides)
        return headless_routes.compile_route(**fields)

    def test_single_physical_display_gets_temporary_overlay_and_reciprocal_partial_route(self):
        result = self.compile()
        self.assertEqual(result["inactive"], {})
        route = result["route"]
        self.assertEqual(route["zone"], {
            "peer": self.peer_id, "kind": "edge", "display": "laptop", "side": "right",
            "target_display": "virtual-session-7", "target_side": "left",
            "contact_span": [0.2, 0.8], "target_span": [0.1, 0.7],
        })
        self.assertEqual(route["return_zone"], {
            "peer": self.machine_id, "kind": "edge", "display": "virtual-session-7", "side": "left",
            "target_display": "laptop", "target_side": "right",
            "contact_span": [0.1, 0.7], "target_span": [0.2, 0.8],
        })
        self.assertEqual(route["overlay_lease"], {
            "departure_display": "laptop", "viewer_output": "laptop", "remote_output": "virtual-session-7",
        })

    def test_all_edges_use_reciprocal_opposite_edges(self):
        opposite = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}
        for side, target_side in opposite.items():
            with self.subTest(side=side):
                route = self.compile(side=side)["route"]
                self.assertEqual(route["zone"]["side"], side)
                self.assertEqual(route["zone"]["target_side"], target_side)
                self.assertEqual(route["return_zone"]["side"], target_side)
                self.assertEqual(route["return_zone"]["target_side"], side)

    def test_invalid_span_unready_peer_and_untrusted_route_fail_closed(self):
        for fields, reason in (
            ({"contact_span": (0.7, 0.2)}, "invalid_span"),
            ({"target_span": (0.0, 1.1)}, "invalid_span"),
            ({"live": False}, "peer_offline"),
            ({"authorised": False}, "not_authorised"),
        ):
            with self.subTest(fields=fields):
                result = self.compile(**fields)
                self.assertIsNone(result["route"])
                self.assertEqual(result["inactive"], {"laptop": reason})

    def test_malformed_ids_flags_and_overlapping_display_maps_fail_closed(self):
        for fields, reason in (
            ({"peer": "ordinary-name"}, "invalid_peer"),
            ({"live": 1}, "peer_offline"),
            ({"authorised": "yes"}, "not_authorised"),
            ({"side": []}, "invalid_side"),
            ({"source_display": []}, "host_topology_changed"),
            ({"displays": {"a": {"x": 0, "y": 0, "w": 100, "h": 100},
                           "b": {"x": 50, "y": 0, "w": 100, "h": 100}}}, "host_topology_changed"),
        ):
            with self.subTest(fields=fields):
                result = self.compile(**fields)
                self.assertIsNone(result["route"])
                self.assertEqual(next(iter(result["inactive"].values())), reason)

    def test_binary_machine_ids_are_emitted_as_canonical_protocol_text(self):
        result = self.compile(machine_id=b"L" * 16, peer=b"M" * 16)
        self.assertEqual(result["route"]["zone"]["peer"], protocol.id_text(b"M" * 16))
        self.assertEqual(result["route"]["return_zone"]["peer"], protocol.id_text(b"L" * 16))


@made_up_time.each_test
class HeadlessVisitTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        self.visit = headless_visit.Visit(clock=lambda: self.now)
        self.lease = {"output": "panel-1", "foreground": "editor-9", "pointer": (1511, 490)}
        self.args = dict(visit_id="a" * 32, output_id="b" * 32, display_id="remote-display-1",
                         mode={"pixels": [3024, 1964], "scale": 2},
                         generation=4, lease=self.lease)

    def prepare(self):
        self.assertTrue(self.visit.begin(**self.args))
        self.assertEqual(self.visit.state, headless_visit.PREPARING)

    def mark_ready(self, **changes):
        fields = dict(visit_id="a" * 32, output_id="b" * 32, display_id="remote-display-1",
                      mode={"pixels": [3024, 1964], "scale": 2},
                      generation=4, callback_token=self.visit.callback_token,
                      decoded_idr=True, grant_valid=True, reciprocal_accepted=True)
        fields.update(changes)
        class Media:
            def ready_for(_self, visit_id, output_id, display_id, mode, generation, *, decoded_idr,
                          reciprocal_accepted, direction):
                return (fields["grant_valid"] is True and visit_id == fields["visit_id"]
                        and output_id == fields["output_id"] and display_id == fields["display_id"]
                        and direction == "receive" and mode == fields["mode"]
                        and generation == fields["generation"] and decoded_idr is True
                        and reciprocal_accepted is True)
        return self.visit.media_ready(Media(), **{key: value for key, value in fields.items()
                                                   if key != "grant_valid"})

    def test_exact_mode_current_generation_idr_grant_and_reciprocal_accept_are_all_required(self):
        self.prepare()
        for changes in (
            {"decoded_idr": False}, {"grant_valid": False}, {"reciprocal_accepted": False},
            {"generation": 3}, {"mode": {"pixels": [1920, 1080], "scale": 1}},
            {"output_id": "c" * 32}, {"display_id": "other-display"}, {"visit_id": "d" * 32},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(self.mark_ready(**changes))
                self.assertEqual(self.visit.state, headless_visit.PREPARING)
        self.assertTrue(self.mark_ready())
        self.assertEqual(self.visit.state, headless_visit.READY)

    def test_one_second_preparation_deadline_returns_local(self):
        self.prepare()
        self.now += 0.999
        self.assertEqual(self.visit.tick(), None)
        self.now += 0.001
        restored = self.visit.tick()
        self.assertEqual(self.visit.state, headless_visit.LOCAL)
        self.assertEqual(restored, self.lease)

    def test_late_frame_cannot_rescue_expired_preparation_and_generation_must_be_positive(self):
        self.assertFalse(self.visit.begin(visit_id="e" * 32, output_id="b" * 32, display_id="remote-display-1",
                                          mode={"pixels": [1, 1]},
                                          generation=0, lease=self.lease))
        self.prepare()
        self.now += 1.0
        self.assertFalse(self.mark_ready())
        self.assertEqual(self.visit.state, headless_visit.LOCAL)
        self.assertEqual(self.visit.take_restore(), self.lease)

    def test_ordered_vm2_replay_keeps_moves_around_click(self):
        self.prepare()
        self.mark_ready()
        self.assertTrue(self.visit.enter())
        events = [
            {"type": "mousemove", "x": 200, "y": 100},
            {"type": "mousedown", "button": "left"},
            {"type": "mouseup", "button": "left"},
            {"type": "mousemove", "x": 240, "y": 130},
        ]
        for event in events:
            self.assertTrue(self.visit.buffer_input(event))
        replay = self.visit.entered()
        self.assertEqual(replay, events)
        self.assertEqual(self.visit.state, headless_visit.REMOTE)

    def test_entering_readiness_has_a_bounded_deadline_and_restores_the_lease(self):
        self.prepare()
        self.mark_ready()
        self.assertTrue(self.visit.enter())
        self.now += headless_visit.ENTERING_SECONDS
        self.assertEqual(self.visit.tick(), self.lease)
        self.assertEqual(self.visit.state, headless_visit.LOCAL)
        self.assertFalse(self.visit.complete_enter())

    def test_leaving_close_fence_has_a_bounded_deadline(self):
        self.prepare()
        self.mark_ready()
        self.visit.enter()
        self.visit.entered()
        self.assertTrue(self.visit.begin_leave())
        self.now += headless_visit.LEAVING_SECONDS
        self.assertEqual(self.visit.tick(), self.lease)
        self.assertEqual(self.visit.state, headless_visit.LOCAL)
        self.assertFalse(self.visit.local_input_suppressed)

    def test_entered_after_deadline_without_tick_restores_instead_of_completing(self):
        self.prepare()
        self.mark_ready()
        self.visit.enter()
        self.assertTrue(self.visit.buffer_input({"type": "mousemove", "x": 8, "y": 9}))
        self.now += headless_visit.ENTERING_SECONDS
        self.assertEqual(self.visit.entered(), [])
        self.assertEqual(self.visit.state, headless_visit.LOCAL)
        self.assertEqual(self.visit.take_restore(), self.lease)

    def test_overflow_emergency_teardown_discards_replay_and_restores_lease(self):
        self.visit = headless_visit.Visit(clock=lambda: self.now, input_limit=1)
        self.visit.begin(**self.args)
        self.mark_ready()
        self.visit.enter()
        self.assertTrue(self.visit.buffer_input({"type": "mousemove", "x": 1, "y": 1}))
        restored = self.visit.buffer_input({"type": "mousedown", "button": "left"})
        self.assertEqual(self.visit.state, headless_visit.LOCAL)
        self.assertEqual(restored, self.lease)
        self.assertEqual(self.visit.entered(), [])

    def test_close_keeps_local_input_suppressed_until_fence_then_restores_exact_lease(self):
        self.prepare()
        self.mark_ready()
        self.visit.enter()
        self.visit.entered()
        self.assertTrue(self.visit.local_input_suppressed)
        self.assertTrue(self.visit.begin_leave())
        self.assertTrue(self.visit.local_input_suppressed)
        self.assertEqual(self.visit.close_fence(), self.lease)
        self.assertFalse(self.visit.local_input_suppressed)
        self.assertEqual(self.visit.state, headless_visit.LOCAL)

    def test_topology_or_trust_invalidation_tears_down_immediately_and_stale_callbacks_cannot_reenter(self):
        for reason in ("topology_changed", "trust_revoked"):
            with self.subTest(reason=reason):
                self.setUp()
                self.prepare()
                old_token = self.visit.callback_token
                self.mark_ready()
                self.visit.enter()
                restored = self.visit.invalidate(reason)
                self.assertEqual(restored, self.lease)
                self.assertEqual(self.visit.state, headless_visit.LOCAL)
                self.assertFalse(self.mark_ready())
                self.assertTrue(self.visit.begin(**self.args))
                self.assertFalse(self.mark_ready(callback_token=old_token))
                self.assertTrue(self.mark_ready())


@made_up_time.each_test
class HeadlessOwnerTests(unittest.TestCase):
    def test_entering_timeout_cancels_vm2_wait_and_discards_held_input(self):
        host_id, mini_id = protocol.id_text(b"H" * 16), protocol.id_text(b"M" * 16)
        route = {"zone": {"peer": mini_id, "side": "right", "target_display": "virtual",
                           "target_side": "left"},
                 "return_zone": {"peer": host_id, "kind": "edge", "display": "virtual",
                                 "side": "left", "target_display": "panel", "target_side": "right",
                                 "contact_span": [0.2, 0.8], "target_span": [0.1, 0.7]}}
        now = [10.0]
        own = owner.Owner(host_id, lambda: now[0])
        own.link_up(mini_id, True)
        visit = headless_visit.Visit(clock=lambda: now[0])
        visit.start_owner(own, route, visit_id="a" * 32, output_id="b" * 32, mode={"w": 3024},
                          generation=4, lease={"output": "panel"}, edge_offset=0.5)
        self.assertTrue(visit.media_ready(self.media("a" * 32, "b" * 32, "virtual"),
                                          **visit.media_binding, callback_token=visit.callback_token,
                                          decoded_idr=True, reciprocal_accepted=True))
        self.assertTrue(visit.enter())
        own.input({"type": "mousemove", "data": {"x": 1, "y": 1}})
        now[0] += headless_visit.ENTERING_SECONDS
        self.assertEqual(visit.tick(), {"output": "panel"})
        self.assertIsNone(own.on)
        self.assertIsNone(own._wait)
        self.assertEqual(own._held, [])
        self.assertFalse(any(isinstance(action, owner.Send) and action.message.get("type") == "mousemove"
                             for action in visit.take_owner_actions()))

    def test_late_owner_media_ready_without_tick_cancels_and_does_not_replay_held_input(self):
        host_id, mini_id = protocol.id_text(b"H" * 16), protocol.id_text(b"M" * 16)
        now = [10.0]
        own = owner.Owner(host_id, lambda: now[0])
        own.link_up(mini_id, True)
        route = {"zone": {"peer": mini_id, "side": "right", "target_display": "virtual",
                           "target_side": "left"},
                 "return_zone": {"peer": host_id, "kind": "edge", "display": "virtual",
                                 "side": "left", "target_display": "panel", "target_side": "right",
                                 "contact_span": [0.2, 0.8], "target_span": [0.1, 0.7]}}
        visit = headless_visit.Visit(clock=lambda: now[0])
        visit.start_owner(own, route, visit_id="a" * 32, output_id="b" * 32, mode={"w": 3024},
                          generation=4, lease={"output": "panel"}, edge_offset=0.5)
        visit.media_ready(self.media(), **visit.media_binding, callback_token=visit.callback_token,
                          decoded_idr=True, reciprocal_accepted=True)
        visit.enter()
        own.accept(mini_id, {"route": own.route, "display_peer": True})
        event = {"type": "mousemove", "data": {"x": 3, "y": 4}}
        self.assertEqual(own.input(event), [])
        now[0] += headless_visit.ENTERING_SECONDS
        self.assertEqual(visit.release_owner(self.media(), decoded_idr=True, reciprocal_accepted=True), [])
        self.assertEqual(visit.state, headless_visit.LOCAL)
        self.assertEqual(visit.take_restore(), {"output": "panel"})
        self.assertIsNone(own.on)
        self.assertEqual(own._held, [])
        self.assertFalse(any(isinstance(action, owner.Send) and action.message == event
                             for action in visit.take_owner_actions()))

    def test_accept_does_not_replay_headless_input_until_media_ready_and_keeps_event_order(self):
        host_id, mini_id = protocol.id_text(b"H" * 16), protocol.id_text(b"M" * 16)
        own = owner.Owner(host_id, lambda: 1.0)
        own.link_up(mini_id, True)
        route = {"zone": {"peer": mini_id, "side": "right", "target_display": "virtual",
                           "target_side": "left"},
                 "return_zone": {"peer": host_id, "kind": "edge", "display": "virtual",
                                 "side": "left", "target_display": "panel", "target_side": "right",
                                 "contact_span": [0.2, 0.8], "target_span": [0.1, 0.7]}}
        visit = headless_visit.Visit(clock=lambda: 1.0)
        self.assertEqual(visit.start_owner(own, route, visit_id="a" * 32, output_id="b" * 32, mode={"w": 3024},
                                           generation=4, lease={"output": "panel"}, edge_offset=0.5), [])
        self.assertIsNone(own.on)
        local_move = {"type": "mousemove", "data": {"x": 2, "y": 3}}
        self.assertEqual(own.input(local_move), [owner.LOCAL])
        events = [
            {"type": "mousemove", "data": {"x": 10, "y": 20}},
            {"type": "mousedown", "data": {"button": "left"}},
            {"type": "mouseup", "data": {"button": "left"}},
            {"type": "mousemove", "data": {"x": 30, "y": 40}},
        ]
        self.assertFalse(visit.media_ready(self.media(), **visit.media_binding,
                                           callback_token=visit.callback_token,
                                           decoded_idr=True, reciprocal_accepted=False))
        self.assertIsNone(own.on)
        self.assertEqual(own.input(local_move), [owner.LOCAL])
        self.assertTrue(visit.media_ready(self.media(), **visit.media_binding,
                                          callback_token=visit.callback_token,
                                          decoded_idr=True, reciprocal_accepted=True))
        self.assertIsNone(own.on)
        self.assertEqual(own.input(local_move), [owner.LOCAL])
        self.assertTrue(visit.enter())
        self.assertTrue(any(isinstance(action, owner.Send) and action.message["type"] == "focus"
                            for action in visit.take_owner_actions()))
        for event in events:
            self.assertEqual(own.input(event), [])
        self.assertEqual(own.accept(mini_id, {"route": 1, "display_peer": True}), [])
        self.assertEqual(own.headless_ready(mini_id, route=1, visit=object(), media_session=self.media(),
                                             decoded_idr=True, reciprocal_accepted=True), [])
        self.assertEqual(visit.release_owner(self.media(), decoded_idr=True, reciprocal_accepted=False), [])
        self.assertEqual(visit.state, headless_visit.ENTERING)
        replay = visit.release_owner(self.media(), decoded_idr=True, reciprocal_accepted=True)
        self.assertEqual([action.message for action in replay], events)
        self.assertEqual(visit.state, headless_visit.REMOTE)
        self.assertTrue(visit.begin_leave())
        self.assertEqual([action.message["type"] for action in visit.take_owner_actions()
                          if isinstance(action, owner.Send)], ["focus"])
        self.assertEqual(visit.close_fence(), {"output": "panel"})
        self.assertEqual(own.headless_ready(mini_id, route=1, visit=visit, media_session=self.media(),
                                             decoded_idr=True, reciprocal_accepted=True), [])
        self.assertFalse(visit.begin(visit_id="c" * 32, output_id="d" * 32, display_id="virtual", mode={"w": 3024},
                                     generation=5, lease={"output": "panel"}))
        self.assertTrue(visit.teardown_ack("a" * 32))
        self.assertTrue(visit.begin(visit_id="c" * 32, output_id="d" * 32, display_id="virtual", mode={"w": 3024},
                                    generation=5, lease={"output": "panel"}))

    def test_headless_input_buffer_overflow_returns_input_home_without_replay(self):
        host_id, mini_id = protocol.id_text(b"H" * 16), protocol.id_text(b"M" * 16)
        own = owner.Owner(host_id, lambda: 1.0, headless_input_limit=1)
        own.link_up(mini_id, True)
        route = {"zone": {"peer": mini_id, "side": "right", "target_display": "virtual",
                           "target_side": "left"},
                 "return_zone": {"peer": host_id, "kind": "edge", "display": "virtual",
                                 "side": "left", "target_display": "panel", "target_side": "right",
                                 "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]}}
        visit = headless_visit.Visit(clock=lambda: 1.0)
        visit.start_owner(own, route, visit_id="e" * 32, output_id="f" * 32, mode={"w": 1920},
                          generation=5, lease={"output": "panel"}, edge_offset=0.5)
        class Media:
            def ready_for(self, visit_id, output_id, display_id, mode, generation, *, decoded_idr,
                          reciprocal_accepted, direction):
                return (visit_id == "e" * 32 and output_id == "f" * 32 and display_id == "virtual"
                        and direction == "receive" and mode == {"w": 1920}
                        and generation == 5 and decoded_idr is True and reciprocal_accepted is True)
        media = Media()
        self.assertTrue(visit.media_ready(media, **visit.media_binding,
                                          callback_token=visit.callback_token,
                                          decoded_idr=True, reciprocal_accepted=True))
        self.assertTrue(visit.enter())
        own.accept(mini_id, {"route": 1, "display_peer": True})
        own.input({"type": "mousemove", "data": {"x": 1, "y": 1}})
        actions = own.input({"type": "mousedown", "data": {"button": "left"}})
        self.assertIsNone(own.on)
        self.assertTrue(visit.observe_owner_actions())
        self.assertEqual(visit.invalidate('buffer_overflow'), {"output": "panel"})
        self.assertFalse(any(isinstance(action, owner.Send)
                             and action.message.get("type") in ("mousemove", "mousedown")
                             for action in actions))

    @staticmethod
    def media(visit_id="a" * 32, output_id="b" * 32, display_id="virtual"):
        class Media:
            def ready_for(self, visit_id, output_id, display_id, mode, generation, *, decoded_idr,
                          reciprocal_accepted, direction):
                return (visit_id == self.visit_id and output_id == self.output_id and display_id == self.display_id
                        and direction == "receive" and mode == {"w": 3024}
                        and generation == 4 and decoded_idr is True and reciprocal_accepted is True)
            def __init__(self):
                self.visit_id, self.output_id, self.display_id = visit_id, output_id, display_id
        return Media()


@made_up_time.each_test
class HeadlessReceiverTests(unittest.TestCase):
    def test_vm2_receiver_installs_single_virtual_output_return_then_invalidates_on_topology_change(self):
        host_id, mini_id = b"H" * 16, b"M" * 16
        machine = Machine([entry(host_id, "Host")])
        machine.desktop.display_map = lambda: {"mini-virtual-1": return_edge.Rect(0, 0, 3024, 1964)}
        responder = machine.responder
        link = mock.Mock(peer_id=host_id, own_id=mini_id, route=0, allow_drive=True, held={},
                         platform="macos", port=24820,
                         own_caps={"displays", protocol.DISPLAY_PEER_CAPABILITY},
                         caps={"displays", protocol.DISPLAY_PEER_CAPABILITY})
        link.closed.is_set.return_value = False
        link.category_held = {'keyboard': {}, 'mouse': {}}
        link.key_route_held = set()
        link.pointer_gesture = []
        reset_receiver_cursor(link)
        compiled = headless_routes.compile_route(
            displays={"panel": {"x": 0, "y": 0, "w": 1512, "h": 982}},
            machine_id=protocol.id_text(host_id), peer=protocol.id_text(mini_id),
            source_display="panel", output_display="mini-virtual-1", side="right",
            contact_span=(0.2, 0.8), target_span=(0.1, 0.7), live=True, authorised=True,
        )
        focus = protocol.focus_v6(1, mini_id, edge="right", offset=0.5,
                                  display="mini-virtual-1", side="left",
                                  display_peer=compiled["route"]["return_zone"])
        responder._on_focus(link, focus)
        self.assertEqual(responder.owner, host_id, link.post.call_args_list)
        self.assertEqual(responder._armed[0][1].display, "mini-virtual-1")
        machine.desktop.display_map = lambda: {"mini-virtual-1": return_edge.Rect(0, 0, 1920, 1080)}
        responder.rearm()
        self.assertIsNone(responder.owner)
        self.assertEqual(responder._armed, [])


if __name__ == "__main__":
    unittest.main()
