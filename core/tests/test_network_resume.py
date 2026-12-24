"""Issue #74: transient dropout resume grace window, early local escape, stale-link replacement,
fast redial, and multi-interface failover."""

import errno
import time
import unittest

from core import feature_flags, owner, protocol
from core.link import LinkEnded
from core.owner import Send
from core.tests import made_up_time
from core.tests.responder_harness import B, HERE, Machine, entry, wait_for
from core.tests.test_endpoint_failover import WelcomeSocket
from core.tests.test_link import Side
from core.tests.test_owner import MOVE, Clock, button, focuses, key, moved


@made_up_time.each_test
class NetworkResumeOwnerTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.o = owner.Owner("A", self.clock)
        self.o.link_up("B", True)
        self.o.go("B")
        self.o.accept("B", {"route": self.o.route})

    def test_transient_loss_classification_excludes_permanent_failures(self):
        for kind in ("stopped", "stalled", "timeout", "unreachable", "closed", "failed"):
            with self.subTest(transient=kind):
                self.assertTrue(owner.resumes_network(kind))
                self.assertEqual(owner.resume_mode_for("macos", kind, network_resume=True), "network")
                self.assertIsNone(owner.resume_mode_for("macos", kind, network_resume=False))
        for kind in ("off", "removed", "forgotten", "wrong_id", "unauthenticated",
                     "older", "newer", "different", "not_beamer", "unreadable", "blocked", None):
            with self.subTest(permanent=kind):
                self.assertFalse(owner.resumes_network(kind))
                self.assertIsNone(owner.resume_mode_for("macos", kind, network_resume=True))
        # Windows desktop switch stays classified as desktop even when network_resume is off.
        self.assertEqual(owner.resume_mode_for("windows", "closed", network_resume=False), "desktop")
        self.assertEqual(owner.resume_mode_for("windows", "closed", network_resume=True), "desktop")

    def test_transient_network_drop_holds_visit_across_redial_retries_and_resumes(self):
        route = self.o.route
        self.o.input(key("keydown", "shift"))
        self.assertEqual(self.o.link_down("B", resume="network"), [])
        self.assertEqual(self.o.on, "B")
        self.assertEqual(self.o.resuming, "B")
        self.assertEqual(self.o.resume_mode, "network")
        self.assertEqual(self.o.resume_deadline, self.clock.now + owner.NETWORK_RESUME_WAIT)

        # Transient redial failures inside the grace window do not snap home early.
        self.clock.now += 1.0
        self.assertEqual(self.o.resume_failed("B", transient=True), [])
        self.clock.now += 2.0
        self.assertEqual(self.o.resume_failed("B", transient=True), [])
        self.assertEqual(self.o.on, "B")
        self.assertEqual(self.o.input(MOVE), [])

        # Reconnect within 5s sends a resume focus (no edge) and restores control.
        actions = self.o.link_up("B", True)
        self.assertIsNone(moved(actions))
        take = focuses(actions, "B")
        self.assertEqual(len(take), 1)
        self.assertGreater(take[0]["route"], route)
        self.assertTrue(take[0].get("resume"))
        self.assertNotIn("edge", take[0])
        self.assertIsNone(self.o.resuming)
        self.assertIsNone(self.o.resume_mode)
        self.assertEqual(self.o.accept("B", {"route": self.o.route}), [])
        # Pre-drop held Shift release is swallowed cleanly, new moves flow normally.
        self.assertEqual(self.o.input(key("keyup", "shift")), [])
        self.assertEqual(self.o.input(MOVE), [Send("B", MOVE)])

    def test_network_resume_deadline_expires_cleanly_to_home(self):
        self.o.link_down("B", resume="network")
        self.clock.now += owner.NETWORK_RESUME_WAIT - 0.1
        self.assertEqual(self.o.tick(), [])
        self.clock.now += 0.1
        found = moved(self.o.tick())
        self.assertEqual((found.to, found.left, found.why), (None, "B", "link_lost"))
        self.assertIsNone(self.o.resuming)

    def test_permanent_failure_during_network_resume_comes_home_immediately(self):
        self.o.link_down("B", resume="network")
        found = moved(self.o.resume_failed("B", transient=False))
        self.assertEqual((found.to, found.left, found.why), (None, "B", "link_lost"))
        self.assertIsNone(self.o.resuming)

    def test_early_local_escape_pulls_input_home_during_network_hold(self):
        self.o.link_down("B", resume="network")
        actions = self.o.cancel_resume()
        found = moved(actions)
        self.assertEqual((found.to, found.left, found.why), (None, "B", "asked"))
        self.assertEqual([a for a in actions if isinstance(a, Send)], [])
        self.assertIsNone(self.o.resuming)
        # Re-connecting later must not steal focus back.
        self.assertEqual(moved(self.o.link_up("B", True)), None)
        self.assertIsNone(self.o.on)

    def test_repeated_drops_do_not_extend_deadline_past_original_window(self):
        self.o.link_down("B", resume="network")
        deadline = self.o.resume_deadline
        self.clock.now += 2.0
        self.assertEqual(self.o.link_down("B", resume="network"), [])
        self.assertEqual(self.o.resume_deadline, deadline)


@made_up_time.each_test
class ProtocolResumeFocusTests(unittest.TestCase):
    def test_focus_resume_roundtrip_and_validation(self):
        msg = protocol.focus_v6(3, HERE, resume=True)
        parsed = protocol.read_focus(msg, HERE)
        self.assertFalse(parsed["malformed"])
        self.assertTrue(parsed.get("resume"))

        bad_type = protocol.focus_v6(3, HERE)
        bad_type["data"]["resume"] = False
        self.assertTrue(protocol.read_focus(bad_type, HERE)["malformed"])

        bad_with_edge = protocol.focus_v6(3, HERE, edge="left", offset=0.5)
        bad_with_edge["data"]["resume"] = True
        self.assertTrue(protocol.read_focus(bad_with_edge, HERE)["malformed"])

        bad_with_stay = protocol.focus_v6(3, HERE, stay=True)
        bad_with_stay["data"]["resume"] = True
        self.assertTrue(protocol.read_focus(bad_with_stay, HERE)["malformed"])


@made_up_time.each_test
class StaleSessionAndFastRedialTests(unittest.TestCase):
    def test_stale_session_replacement_releases_keys_and_accepts_resume_without_moving_pointer(self):
        arrivals = []
        machine = Machine([entry(B, "Peer")]).start()
        machine.responder._callbacks["arrival"] = lambda *args: arrivals.append(args)
        self.addCleanup(machine.stop)
        machine.desktop.cursor = (420, 310)

        # First link takes ownership and holds a key down when the network drops.
        first = machine.responder
        from core.tests.responder_harness import Initiator
        link1 = Initiator(machine, B)
        self.addCleanup(link1.close)
        link1.handshake()
        route1 = link1.take()
        self.assertEqual(link1.answer(route1)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: first.owner == B))
        self.assertIsNotNone(link1.acked(link1.input(protocol.key_msg("keydown", "a", us="a"))))
        arrivals.clear()

        # Peer reconnects before link1 times out on the receiver.
        link2 = Initiator(machine, B)
        self.addCleanup(link2.close)
        link2.handshake()
        self.assertTrue(wait_for(lambda: ("key", "a", False) in machine.injected()))

        # link2 sends a resume focus: accepted immediately, pointer untouched, no shortcut arrival flash.
        link2.send(protocol.focus_v6(2, HERE, resume=True))
        self.assertEqual(link2.answer(2)[0], protocol.MSG_ACCEPT)
        self.assertEqual(first.owner, B)
        self.assertEqual(machine.desktop.cursor, (420, 310))

        # Closing stale link1 afterwards must not disturb link2's live ownership.
        link1.close()
        self.assertIsNotNone(link2.acked(link2.input(protocol.key_msg("keydown", "b", us="b"))))
        self.assertEqual(first.owner, B)
        self.assertIn(("key", "b", True), machine.injected())
        self.assertEqual(arrivals, [])

    def test_redial_now_reconnects_within_fast_cadence_instead_of_full_reconnect_wait(self):
        machine = Machine([entry(B, "Peer")]).start()
        self.addCleanup(machine.stop)
        side = Side(machine)
        outbound = side.link(reconnect_seconds=5.0)
        self.addCleanup(outbound.stop)
        outbound.start()
        self.assertTrue(wait_for(outbound.live))

        # Drop the link from the responder side and request fast redial.
        with machine.responder._lock:
            machine.responder._links[B].close()
        self.assertTrue(wait_for(lambda: not outbound.live()))
        started = time.monotonic()
        outbound.redial_now(duration=3.0, interval=0.05)
        self.assertTrue(wait_for(outbound.live, timeout=2.0))
        self.assertLess(time.monotonic() - started, 2.0)


@made_up_time.each_test
class MultiInterfaceFailoverDefaultTests(unittest.TestCase):
    def test_multi_interface_failover_is_enabled_and_recovers_from_stalled_primary(self):
        self.assertIs(feature_flags.MULTI_INTERFACE_FAILOVER_ENABLED, True)
        now = [100.0]
        side = Side(host_pinned=False)
        side.peer()["host"] = "192.0.2.1"
        routes = {
            ("192.0.2.1", 24820): {"peer": HERE, "platform": "macos"},
            ("192.0.2.2", 24820): {"peer": HERE, "platform": "macos"},
        }
        attempts = []
        served = []

        def dial(target, timeout):
            attempts.append(target)
            route = routes.get(target)
            if route is None:
                raise ConnectionRefusedError(errno.ECONNREFUSED, "refused")
            return WelcomeSocket(outbound.token, **route)

        def serve(sock, fields):
            served.append((outbound._dialled_to, outbound._dialled_port))
            outbound._report(True, "connected", "connected")
            sock.close()

        outbound = side.link(socket_factory=dial, clock=lambda: now[0])
        outbound._serve = serve
        self.addCleanup(outbound.stop)

        # Learn both interfaces via authenticated handshakes.
        outbound._connect_endpoints(side.peer(), "192.0.2.1", 24820, direct=True)
        now[0] += 1.0
        outbound._connect_endpoints(side.peer(), "192.0.2.2", 24820, direct=True)
        now[0] += 1.0

        # Primary stalls on live read: failover immediately tries alternate authenticated endpoint.
        def stall_then_serve(sock, fields):
            if outbound._dialled_to == "192.0.2.2":
                outbound._report(False, "stalled", "stalled")
                sock.close()
                raise LinkEnded("stalled", "stalled")
            serve(sock, fields)

        outbound._serve = stall_then_serve
        attempts.clear()
        outbound._connect_endpoints(side.peer(), "192.0.2.2", 24820, direct=False)
        self.assertEqual(attempts, [("192.0.2.2", 24820), ("192.0.2.1", 24820)])
        self.assertEqual(served[-1], ("192.0.2.1", 24820))


if __name__ == "__main__":
    unittest.main()
