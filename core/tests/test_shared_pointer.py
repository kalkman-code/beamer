"""Issue #37: One shared pointer (`shared_pointer_v1`) protocol negotiation, collaborative
multi-machine input, lifted exclusivity, desk-wide shared focus sync, and origin-ID loop prevention."""

import unittest

from core import owner, protocol
from core.owner import LOCAL, Moved, Send
from core.tests import made_up_time
from core.tests.responder_harness import B, C, CAPS, D, HERE, Initiator, Machine, entry, wait_for
from core.tests.test_owner import Clock, focuses, key, moved

SHARED_CAPS = [*CAPS, protocol.SHARED_POINTER_CAPABILITY]


@made_up_time.each_test
class SharedPointerProtocolTests(unittest.TestCase):
    def test_shared_pointer_v1_uses_caps_extra_and_is_desktop_only(self):
        offered = (*CAPS, protocol.SHARED_POINTER_CAPABILITY)
        legacy = protocol.caps_for_peer(offered, "windows", extended=False)
        extended = protocol.caps_for_peer(offered, "windows", extended=True)
        mobile = protocol.caps_for_peer(offered, "ios", extended=True)

        self.assertNotIn(protocol.SHARED_POINTER_CAPABILITY, legacy)
        self.assertIn(protocol.SHARED_POINTER_CAPABILITY, extended)
        self.assertNotIn(protocol.SHARED_POINTER_CAPABILITY, mobile)

        hello = protocol.hello_v6(HERE, "Desk", "macos", "1.6.0", extended, 24820)
        self.assertNotIn(protocol.SHARED_POINTER_CAPABILITY, hello["data"]["caps"])
        self.assertIn(protocol.SHARED_POINTER_CAPABILITY, hello["data"]["caps_extra"])
        self.assertIn(protocol.SHARED_POINTER_CAPABILITY, protocol.read_hello(hello)["caps"])
        self.assertNotIn(protocol.SHARED_POINTER_CAPABILITY, protocol.caps_seen_by_peer(extended, {}))

    def test_shared_focus_and_origin_validation(self):
        msg = protocol.shared_focus_msg(C, B, 7)
        parsed = protocol.read_shared_focus(msg)
        self.assertEqual(parsed, {"target": C, "origin": B, "seq": 7})

        self.assertIsNone(protocol.read_shared_focus({"type": protocol.MSG_SHARED_FOCUS, "data": {"target": "bad", "origin": protocol.id_text(B), "seq": 1}}))
        self.assertIsNone(protocol.read_shared_focus({"type": protocol.MSG_SHARED_FOCUS, "data": {"target": protocol.id_text(C), "origin": protocol.id_text(B), "seq": 0}}))

        fmsg = protocol.focus_v6(1, HERE, shared_pointer=True, origin=B)
        f = protocol.read_focus(fmsg, HERE)
        self.assertFalse(f["malformed"])
        self.assertTrue(f.get("shared_pointer"))
        self.assertEqual(f.get("origin"), B)

        key_in = protocol.key_msg("keydown", "a", us="a", seq=1)
        key_in["data"]["origin"] = protocol.id_text(B)
        read = protocol.read_input(key_in)
        self.assertEqual(read["origin"], B)

        key_bad = protocol.key_msg("keydown", "a", us="a", seq=1)
        key_bad["data"]["origin"] = "not-an-id"
        self.assertIsNone(protocol.read_input(key_bad))


@made_up_time.each_test
class SharedPointerOwnerTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.a = owner.Owner("A", self.clock, shared_pointer_mode=True)
        self.b = owner.Owner("B", self.clock, shared_pointer_mode=True)
        self.c = owner.Owner("C", self.clock, shared_pointer_mode=True)
        for node, peers in ((self.a, ("B", "C")), (self.b, ("A", "C")), (self.c, ("A", "B"))):
            for peer in peers:
                node.link_up(peer, True, shared_pointer=True)

    def test_three_machines_converge_on_shared_target_without_broadcast_loops(self):
        # A crosses to C; A broadcasts shared_focus(target=C) to B and C.
        actions_a = self.a.go("C", edge="left", offset=0.5)
        self.assertEqual(self.a.on, "C")
        self.assertEqual(self.a.shared_target, "C")
        a_focus = focuses(actions_a, "C")[0]
        self.assertTrue(a_focus.get("shared_pointer"))
        self.assertEqual(a_focus.get("origin"), "A")

        sf_to_b = [a.message["data"] for a in actions_a
                   if isinstance(a, Send) and a.peer == "B" and a.message["type"] == "shared_focus"]
        self.assertEqual(len(sf_to_b), 1)
        self.assertEqual(sf_to_b[0]["target"], "C")

        # B applies shared_focus: B joins C collaboratively with no edge warp.
        actions_b = self.b.shared_focus("A", sf_to_b[0])
        self.assertEqual(self.b.on, "C")
        self.assertEqual(self.b.shared_target, "C")
        b_focus = focuses(actions_b, "C")[0]
        self.assertTrue(b_focus.get("shared_pointer"))
        self.assertNotIn("edge", b_focus)
        self.assertEqual(moved(actions_b).why, "shared_focus")

        # Duplicate or echoed shared_focus from relay is ignored (loop prevention).
        self.assertEqual(self.b.shared_focus("C", sf_to_b[0]), [])
        self.assertEqual(self.a.shared_focus("B", sf_to_b[0]), [])

        # C receives shared_focus(target=C): stays local (C holds the shared pointer).
        sf_to_c = [a.message["data"] for a in actions_a
                   if isinstance(a, Send) and a.peer == "C" and a.message["type"] == "shared_focus"]
        self.c.shared_focus("A", sf_to_c[0])
        self.assertIsNone(self.c.on)
        self.assertEqual(self.c.shared_target, "C")

        # Now B pulls pointer onto B (go(None)): A and C follow onto B!
        actions_b_home = self.b.go(None)
        self.assertIsNone(self.b.on)
        self.assertEqual(self.b.shared_target, "B")
        sf_b = [a.message["data"] for a in actions_b_home
                if isinstance(a, Send) and a.peer == "A" and a.message["type"] == "shared_focus"][0]
        self.a.shared_focus("B", sf_b)
        self.c.shared_focus("B", sf_b)
        self.assertEqual(self.a.on, "B")
        self.assertEqual(self.c.on, "B")

    def test_origin_id_input_loop_prevention(self):
        self.a.go("C")
        self.a.accept("C", {"route": self.a.route})

        # Local physical input is stamped with origin="A".
        sent = self.a.input(key("keydown", "x"))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].message["data"]["origin"], "A")

        # Remotely originated input is dropped and never re-forwarded.
        self.assertEqual(self.a.input(key("keydown", "y"), origin="B"), [])
        embedded = {"type": "keydown", "data": {"key": "z", "origin": "B"}}
        self.assertEqual(self.a.input(embedded), [])

    def test_simultaneous_shared_focus_converges_deterministically(self):
        # A and B both move the shared pointer concurrently at seq=1.
        a_out = self.a.go("C")
        b_out = self.b.go("A")
        sf_a = [a.message["data"] for a in a_out if isinstance(a, Send) and a.message["type"] == "shared_focus"][0]
        sf_b = [a.message["data"] for a in b_out if isinstance(a, Send) and a.message["type"] == "shared_focus"][0]
        self.assertEqual(sf_a["seq"], sf_b["seq"])
        # Exchange broadcasts: deterministic (seq, origin) tie-break makes "B" win on both A and B.
        self.a.shared_focus("B", sf_b)
        self.b.shared_focus("A", sf_a)
        self.assertEqual(self.a.shared_target, self.b.shared_target)


@made_up_time.each_test
class SharedPointerReceiverTests(unittest.TestCase):
    def test_two_collaborative_drivers_inject_into_same_target_and_release_independently(self):
        machine = Machine([entry(B, "Bee"), entry(C, "Sea")], caps=SHARED_CAPS).start()
        machine.responder.shared_pointer_mode = True
        self.addCleanup(machine.stop)
        machine.desktop.cursor = (500, 400)

        b = Initiator(machine, B)
        self.addCleanup(b.close)
        b.handshake(b.hello(caps=SHARED_CAPS))
        c = Initiator(machine, C)
        self.addCleanup(c.close)
        c.handshake(c.hello(caps=SHARED_CAPS))

        # B takes C-target (HERE) collaboratively.
        b.send(protocol.focus_v6(1, HERE, edge="left", offset=0.5, shared_pointer=True, origin=B))
        self.assertEqual(b.answer(1)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: machine.responder.owner == B))
        self.assertFalse(machine.responder.exclusive_driven)

        # C joins collaboratively without kicking B off and without warping the cursor.
        machine.desktop.cursor = (610, 420)
        c.send(protocol.focus_v6(1, HERE, shared_pointer=True, origin=C))
        self.assertEqual(c.answer(1)[0], protocol.MSG_ACCEPT)
        self.assertEqual(machine.responder.shared_drivers, frozenset({B, C}))
        self.assertEqual(machine.desktop.cursor, (610, 420))

        # Both B and C hold Shift; B also holds 'a' and C sends mouse motion.
        self.assertIsNotNone(b.acked(b.input(protocol.key_msg("keydown", "shift"))))
        self.assertIsNotNone(c.acked(c.input(protocol.key_msg("keydown", "shift"))))
        self.assertIsNotNone(b.acked(b.input(protocol.key_msg("keydown", "a"))))
        self.assertIsNotNone(c.acked(c.input(protocol.mousemove_msg(15, -5))))

        # When B lets go, 'a' is released, Shift stays held for C, and C becomes primary owner.
        b.send(protocol.focus_v6(2, B))
        self.assertTrue(wait_for(lambda: machine.responder.owner == C))
        injected = machine.injected()
        self.assertIn(("key", "a", False), injected)
        self.assertNotIn(("key", "shift", False), injected)
        self.assertIn(("move", 15, -5), injected)

        # When C lets go, Shift is finally released and ownership ends.
        c.send(protocol.focus_v6(2, C))
        self.assertTrue(wait_for(lambda: machine.responder.owner is None))
        self.assertIn(("key", "shift", False), machine.injected())

    def test_driven_machine_with_away_true_accepts_shared_pointer_take_without_busy_refusal(self):
        machine = Machine([entry(B, "Bee")], caps=SHARED_CAPS, away=True).start()
        machine.responder.shared_pointer_mode = True
        self.addCleanup(machine.stop)

        b = Initiator(machine, B)
        self.addCleanup(b.close)
        b.handshake(b.hello(caps=SHARED_CAPS))

        # Normal take while away=True is still refused with 'busy'.
        b.send(protocol.focus_v6(1, HERE))
        self.assertEqual(b.answer(1), (protocol.MSG_REFUSE, {"route": 1, "why": "busy"}))

        # Shared-pointer take lifts exclusivity and is accepted.
        b.send(protocol.focus_v6(2, HERE, shared_pointer=True, origin=B))
        self.assertEqual(b.answer(2)[0], protocol.MSG_ACCEPT)
        self.assertEqual(machine.responder.owner, B)

    def test_receiver_drops_input_whose_origin_is_itself_for_loop_safety(self):
        machine = Machine([entry(B, "Bee")], caps=SHARED_CAPS).start()
        machine.responder.shared_pointer_mode = True
        self.addCleanup(machine.stop)

        b = Initiator(machine, B)
        self.addCleanup(b.close)
        b.handshake(b.hello(caps=SHARED_CAPS))
        b.send(protocol.focus_v6(1, HERE, shared_pointer=True, origin=B))
        self.assertEqual(b.answer(1)[0], protocol.MSG_ACCEPT)

        echoed = protocol.key_msg("keydown", "q")
        echoed["data"]["origin"] = protocol.id_text(HERE)
        self.assertIsNotNone(b.acked(b.input(echoed)))
        self.assertEqual(machine.injected(), [])

        genuine = protocol.key_msg("keydown", "w")
        genuine["data"]["origin"] = protocol.id_text(B)
        self.assertIsNotNone(b.acked(b.input(genuine)))
        self.assertEqual(machine.injected(), [("key", "w", True)])

    def test_default_off_shared_pointer_preserves_standard_exclusivity(self):
        machine = Machine([entry(B, "Bee"), entry(C, "Sea")], caps=SHARED_CAPS, away=True).start()
        self.addCleanup(machine.stop)
        b = Initiator(machine, B)
        self.addCleanup(b.close)
        b.handshake(b.hello(caps=SHARED_CAPS))
        b.send(protocol.focus_v6(1, HERE, shared_pointer=True, origin=B))
        self.assertEqual(b.answer(1), (protocol.MSG_REFUSE, {"route": 1, "why": "busy"}))

    def test_shared_focus_message_dispatches_to_callback_only_when_negotiated_and_enabled(self):
        seen = []
        machine = Machine([entry(B, "Bee")], caps=SHARED_CAPS).start()
        machine.responder.shared_pointer_mode = True
        machine.responder._callbacks["shared_focus"] = lambda peer, data: seen.append((peer, data))
        self.addCleanup(machine.stop)

        b = Initiator(machine, B)
        self.addCleanup(b.close)
        b.handshake(b.hello(caps=SHARED_CAPS))
        b.send(protocol.shared_focus_msg(C, B, 3))
        self.assertTrue(wait_for(lambda: len(seen) == 1))
        self.assertEqual(seen[0], (B, {"target": C, "origin": B, "seq": 3}))


if __name__ == "__main__":
    unittest.main()
