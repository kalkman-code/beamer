"""Trust reconciliation must guard each transport independently of UI consent."""

import unittest
import time
from types import SimpleNamespace

from core import protocol
from core.tests import made_up_time
from core.tests.test_link import Side
from core.tests.responder_harness import B, CAPS, HERE, Machine, entry, wait_for


@made_up_time.each_test
class GroupTransportTests(unittest.TestCase):
    def test_reconciled_group_input_is_acknowledged_and_hold_controls_round_trip(self):
        caps = list(dict.fromkeys([*CAPS, "group_intro_v1", protocol.CROSSING_HOLD_CAPABILITY]))
        machine = Machine([entry(B, "Peer", group_id="synthetic")], caps=caps)
        machine.book.group_runtime = SimpleNamespace(allowed=lambda peer: True)
        machine.start()
        self.addCleanup(machine.stop)
        side = Side(machine, group_id="synthetic")
        side.book.group_runtime = SimpleNamespace(allowed=lambda peer: True)
        identity = side.identity
        side.identity = lambda: identity(caps=caps)
        link = side.link()
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: bool(side.ups)))
        self.assertTrue(link.post(protocol.focus_v6(1, HERE, resistance_px=120, reach=[])))
        self.assertTrue(wait_for(lambda: any(m["type"] == protocol.MSG_ACCEPT for m in side.messages)))
        for kind in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP):
            self.assertTrue(link.send_input(protocol.key_msg(kind, "a")))
        self.assertTrue(wait_for(lambda: ("key", "a", False) in machine.injected()))
        self.assertTrue(wait_for(lambda: link._last_ack_seq == 2, timeout=1),
                        "Group input must not trip the acknowledgement-stall watchdog")
        self.assertEqual(machine.injected(), [("key", "a", True), ("key", "a", False)])
        for request, held in ((1, True), (2, False)):
            self.assertTrue(link.post(protocol.crossing_hold_msg(
                request_id=request, route=1, visit_route=1, held=held)))
            self.assertTrue(wait_for(lambda: any(m["type"] == protocol.MSG_CROSSING_HOLD_RESULT
                and m["data"]["request_id"] == request and m["data"]["accepted"] for m in side.messages)))
            self.assertEqual(machine.responder.crossing_held, held)

    def test_group_control_round_trips_on_authenticated_socket_with_input_off(self):
        machine = Machine([entry(B, "Peer", group_id="synthetic", allow_drive=False)],
                          caps=list(CAPS) + ["group_intro_v1"]).start()
        self.addCleanup(machine.stop)
        received = []
        machine.responder._callbacks["group"] = lambda peer, message: received.append((peer, message))
        side = Side(machine, group_id="synthetic")
        side.peer()["send"] = False
        identity = side.identity
        side.identity = lambda: identity(caps=list(CAPS) + ["group_intro_v1"])
        link = side.link()
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: bool(side.ups)))
        message = {"type": "group_identity", "data": {"phase": "challenge", "nonce": "synthetic"}}
        self.assertTrue(link.post(message))
        self.assertTrue(wait_for(lambda: bool(received)))
        self.assertEqual((B, message), received[0])
        self.assertIsNone(machine.responder.owner)
        self.assertTrue(machine.responder.send(B, message))
        self.assertTrue(wait_for(lambda: bool(side.messages)))
        self.assertEqual(message, side.messages[0])
        self.assertNotIn("seq", side.messages[0]["data"])

    def link(self, **fields):
        side = Side(None, **fields)
        link = side.link()
        link.peer_id = side.peer()["id"]
        link._live = True
        link._caps = link._own_caps = frozenset(("group_intro_v1", "clipboard", "settings"))
        return side, link

    def test_group_messages_require_both_capabilities_and_normal_endpoint(self):
        _, link = self.link()
        message = {"type": "group_ready", "data": {"echo": "nonce"}}
        link._caps = frozenset()
        self.assertFalse(link.post(message))
        link._caps = frozenset(("group_intro_v1",))
        link._secure_endpoint = True
        self.assertFalse(link.post(message))

    def test_introduced_pair_cannot_send_input_before_reconciliation(self):
        side, link = self.link(group_id="g", group_key="key")
        side.book.group_runtime = SimpleNamespace(allowed=lambda peer: False)
        self.assertFalse(link.send_input(protocol.mousemove_msg(1, 2)))
        self.assertEqual(0, len(link._outbox))

    def test_permission_advice_survives_arriving_before_local_reconciliation(self):
        from core.owner import Owner, Send

        side, link = self.link(group_id='g', group_key='key')
        runtime = SimpleNamespace(allowed=lambda peer: False)
        side.book.group_runtime = runtime
        owner = Owner(protocol.id_text(B), time.monotonic)
        peer = side.peer()['id']
        owner.link_up(peer, False)
        permission = protocol.parse_message(b'{"type":"accepts","data":{"accepts":true}}')
        link._deal(permission, 0)
        self.assertEqual([permission], side.messages)
        owner.accepts(peer, protocol.read_accepts(side.messages.pop())['accepts'])
        self.assertFalse(link.post(protocol.focus_v6(1, HERE, reach=[])))
        self.assertFalse(link.send_input(protocol.key_msg(protocol.MSG_KEYDOWN, 'a')))
        self.assertFalse(side.book.group_payload_allowed(peer, protocol.settings_msg({})))
        runtime.allowed = lambda peer: True
        actions = owner.go(peer)
        focus = next(action.message for action in actions
                     if isinstance(action, Send) and action.message['type'] == protocol.MSG_FOCUS)
        self.assertTrue(link.post(focus))
        denial = protocol.parse_message(b'{"type":"accepts","data":{"accepts":false}}')
        runtime.allowed = lambda peer: False
        link._deal(denial, 0)
        self.assertEqual([denial], side.messages)

    def test_introduced_pair_cannot_send_or_receive_auxiliary_payloads(self):
        side, link = self.link(group_id="g", group_key="key")
        side.book.group_runtime = SimpleNamespace(allowed=lambda peer: True)
        self.assertFalse(link.post({"type": "settings", "data": {}}))
        link._deal(protocol.Message({"type": "settings", "data": {}}), 0)
        self.assertEqual([], side.messages)

    def test_ordinary_pair_keeps_its_existing_payload_policy(self):
        side, link = self.link()
        self.assertTrue(link.post({"type": "settings", "data": {}}))
        self.assertEqual(1, len(link._outbox))


if __name__ == "__main__":
    unittest.main()
