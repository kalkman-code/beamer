"""The optional return stretch belongs only to the visit that left through the notch."""

import unittest
from unittest import mock

from core import owner, profiles, protocol, return_edge
from core.tests import made_up_time
from core.tests.responder_harness import B, HERE, FakeDesktop, Initiator, Machine, entry, wait_for, reset_receiver_cursor
from mac_app import crossing as mac_crossing


@made_up_time.each_test
class NotchReturnOption(unittest.TestCase):
    def take(self, enabled=True, *, offset=0.5, desktop=None, independent=False):
        machine = Machine([entry(B, "Mac", side="left")], [], desktop=desktop)
        machine.responder._independent_mode = independent
        link = mock.Mock(peer_id=B, own_id=HERE, route=1, name="Mac", held={}, key_route_held=set(),
                         pointer_gesture=[], category_held={"keyboard": {}, "mouse": {}})
        reset_receiver_cursor(link)
        fields = {"edge": "bottom", "offset": offset}
        if enabled:
            fields["notch_return"] = [0.45, 0.55]
        focus = protocol.read_focus(protocol.focus_v6(1, HERE, **fields), HERE)
        machine.responder._own_locked(link, focus, machine.settings.data["peers"], [])
        return machine, link

    def push(self, machine, link, point, delta):
        machine.desktop.cursor = point
        link.post.reset_mock()
        with mock.patch.object(return_edge, "ARRIVAL_GRACE_SECONDS", 0):
            machine.responder._zones_locked(link, {"dx": delta[0], "dy": delta[1]}, [])
        return link.post.call_args.args[0] if link.post.called else None

    def test_same_stretch_returns_at_the_notch_and_neighbouring_edge_stays_a_wall(self):
        machine, link = self.take()
        self.assertIsNone(self.push(machine, link, (100, 1079), (0, 200)))
        message = self.push(machine, link, (960, 1079), (0, 200))
        self.assertIsNotNone(message)
        self.assertTrue(protocol.read_switch(message)["notch_return"])
        self.assertEqual(message["data"]["next"], protocol.id_text(B))

    def test_layout_return_works_with_option_on_and_off_without_notch_marker(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                machine, link = self.take(enabled)
                message = self.push(machine, link, (0, 540), (-200, 0))
                self.assertIsNotNone(message)
                self.assertNotIn("notch_return", message["data"])

    def test_off_does_not_arm_the_arrival_stretch(self):
        machine, link = self.take(False)
        self.assertIsNone(self.push(machine, link, (960, 1079), (0, 200)))

    def test_rearm_keeps_the_visit_stretch(self):
        machine, link = self.take()
        machine.responder.rearm()
        self.assertIsNotNone(self.push(machine, link, (960, 1079), (0, 200)))

    def test_later_shortcut_visit_does_not_reuse_the_notch_stretch(self):
        for independent in (False, True):
            with self.subTest(independent=independent):
                machine, link = self.take(independent=independent)
                machine.responder._end_locked(link)
                focus = protocol.read_focus(protocol.focus_v6(2, HERE), HERE)
                machine.responder._own_locked(link, focus, machine.settings.data["peers"], [])
                self.assertIsNone(self.push(machine, link, (960, 1079), (0, 200)))
                self.assertIsNotNone(self.push(machine, link, (0, 540), (-200, 0)))

    def test_gap_landing_binds_the_stretch_to_the_actual_monitor(self):
        desktop = FakeDesktop(monitors=[return_edge.Rect(0, 0, 100, 100),
                                         return_edge.Rect(300, 200, 100, 100)])
        machine, link = self.take(desktop=desktop)
        self.assertIsNone(self.push(machine, link, (50, 99), (0, 200)))
        message = self.push(machine, link, (310, 299), (0, 200))
        self.assertIsNotNone(message)
        self.assertTrue(message["data"]["notch_return"])

    def test_encrypted_loopback_carries_the_return_stretch_and_scoped_switch(self):
        machine = Machine([entry(B, "Mac", side="left")], []).start()
        self.addCleanup(machine.stop)
        link = Initiator(machine, B)
        self.addCleanup(link.close)
        link.handshake()
        with mock.patch.object(return_edge, "ARRIVAL_GRACE_SECONDS", 0):
            route = link.take(edge="bottom", offset=0.5, notch_return=[0.45, 0.55])
            self.assertEqual(link.answer(route), (protocol.MSG_ACCEPT,
                                                  {"route": route, "crossing_local_held": False}))
            self.assertTrue(wait_for(lambda: bool(machine.arrivals)))
            machine.desktop.cursor = (960, 1079)
            self.assertIsNotNone(link.acked(link.move(0, 200)))
            message = link.expect(protocol.MSG_SWITCH)
        self.assertEqual(message["next"], protocol.id_text(B))
        self.assertTrue(message["notch_return"])

    def test_default_on_and_explicit_off_survive_profile_canonicalisation(self):
        settings = {"peers": [entry(B, "PC", side="right")]}
        row = profiles.row_entry(settings, protocol.id_text(B))
        self.assertTrue(row["notch_return"])
        row["notch_return"] = False
        self.assertFalse(profiles.canonical_row({protocol.id_text(B): row})[protocol.id_text(B)]["notch_return"])

    def test_only_notch_entry_with_option_on_sends_a_span(self):
        for via, enabled, expected in (("notch", True, [0.45, 0.55]),
                                        ("notch", False, None), ("edge", True, None),
                                        ("corner", True, None), ("shortcut", True, None)):
            with self.subTest(via=via, enabled=enabled):
                self.assertEqual(mac_crossing.notch_return_span(mac_crossing.Step(via=via), (450, 550),
                                                                 (0, 0, 1000, 800), enabled=enabled), expected)

    def test_owner_carries_the_visit_span_and_scoped_return_marker(self):
        hand = owner.Owner(HERE, lambda: 10.0)
        hand.link_up(B, True)
        effects = hand.go(B, "bottom", 0.5, notch_return=[0.45, 0.55])
        focus = next(effect.message for effect in effects if isinstance(effect, owner.Send)
                     and effect.message["type"] == protocol.MSG_FOCUS)
        self.assertEqual(focus["data"]["notch_return"], [0.45, 0.55])
        message = protocol.switch_v6(hand.route, HERE, "top", 0.5, notch_return=True)
        moved = next(effect for effect in hand.switch(B, protocol.read_switch(message))
                     if isinstance(effect, owner.Moved))
        self.assertTrue(moved.notch_return)

    def test_focus_rejects_malformed_or_unscoped_notch_spans(self):
        for span in ([0.5, 0.5], [-0.1, 0.2], [0.2, 1.1], [True, 0.8], [float("nan"), 0.5], "yes"):
            with self.subTest(span=span):
                message = protocol.focus_v6(1, HERE, "bottom", 0.5)
                message["data"]["notch_return"] = span
                self.assertTrue(protocol.read_focus(message, HERE)["malformed"])
        message = protocol.focus_v6(1, HERE)
        message["data"]["notch_return"] = [0.45, 0.55]
        self.assertTrue(protocol.read_focus(message, HERE)["malformed"])
        for fields in ({"inputs": "keyboard"}, {"stay": True}, {"edge": "left"},
                       {"display": "0", "side": "left"}):
            with self.subTest(fields=fields):
                message = protocol.focus_v6(1, HERE, "bottom", 0.5, notch_return=[0.45, 0.55])
                message["data"].update(fields)
                self.assertTrue(protocol.read_focus(message, HERE)["malformed"])

    def test_peer_cannot_request_notch_landing_for_an_edge_or_shortcut_visit(self):
        for fields in ({}, {"edge": "left", "offset": 0.5}):
            with self.subTest(fields=fields):
                hand = owner.Owner(HERE, lambda: 10.0)
                hand.link_up(B, True)
                hand.go(B, **fields)
                message = protocol.switch_v6(hand.route, HERE, "top", 0.5, notch_return=True)
                moved = next(effect for effect in hand.switch(B, protocol.read_switch(message))
                             if isinstance(effect, owner.Moved))
                self.assertFalse(moved.notch_return)


if __name__ == "__main__":
    unittest.main()
