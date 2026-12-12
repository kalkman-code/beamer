"""Quiet-exit heartbeat lateness must not be confused with input acknowledgement age."""

import unittest
from unittest import mock

from core import idle_quiet, owner, protocol, receiver
from core.link import LinkEnded
from core.tests.test_link import Side
from core.tests.responder_harness import B, HERE


class QuietAckDeadlineTests(unittest.TestCase):
    def test_retrospective_heartbeat_lag_does_not_trip_either_safety_deadline(self):
        now = [100.0]
        outbound = Side(None).link(clock=lambda: now[0])
        outbound._live = True
        outbound._quiet = idle_quiet.Quiet(True, now[0] - 20)
        outbound._checked_at = now[0]
        routing = owner.Owner("A", lambda: now[0])
        routing.link_up("B", True)
        routing.go("B")

        last_heartbeat = now[0] - 1.95
        self.assertTrue(outbound._quiet.quiet(now[0]))
        outbound._real_message(now[0])
        due = receiver.ack_due(last_heartbeat, None, receiver.ACK_IDLE_SECONDS)
        self.assertAlmostEqual(now[0] - due, 1.55)
        self.assertGreater(now[0] - due, 1.5)
        outbound._written_seq = 1
        outbound._sent_at.append((1, now[0]))
        outbound._tick(now[0])
        self.assertEqual(routing.tick(), [])

        # Neither an idle heartbeat nor a ping is progress for unacknowledged input.
        now[0] += 1.501
        with self.assertRaisesRegex(LinkEnded, "stopped acknowledging input"):
            outbound._tick(now[0])
        self.assertTrue(any(isinstance(action, owner.Moved) and action.why == "no_answer"
                            for action in routing.tick()))

    def test_input_pending_deadline_does_not_use_the_heartbeat_interval(self):
        for heartbeat in (receiver.ACK_IDLE_SECONDS, idle_quiet.QUIET_ACK_SECONDS):
            self.assertEqual(receiver.ack_due(100.0, 101.95, heartbeat), 101.95)
            self.assertEqual(receiver.ack_due(100.0, 100.001, heartbeat),
                             100.0 + receiver.ACK_COALESCE_SECONDS)

    def test_actual_writer_sends_the_advanced_heartbeat_immediately_after_quiet_exit(self):
        from core.tests.responder_harness import Settings, entry
        settings = Settings([entry(B, "Peer")])
        book = receiver.PeerBook(settings.load, settings.save)
        responder = receiver.LinkResponder(book, lambda: {}, status_callback=lambda *_: None)
        session = mock.Mock(spec=["seal", "revoke_media"])
        session.seal.return_value = b"frame"
        sock = mock.Mock(spec=["send", "shutdown", "getsockopt"])
        link = receiver._Link(sock, session, B, None, "127.0.0.1", "Peer", [], HERE, [], True,
                              idle_quiet_enabled=True)
        self.addCleanup(link.close)
        with mock.patch.object(receiver.time, "monotonic", return_value=100.0):
            link.quiet.last_real = 0.0
            link.last_ack_at = 98.05
            link.real_message()
            def send(frame):
                link.close()
                return len(frame)
            sock.send.side_effect = send
            responder._writer(link)
        message = session.seal.call_args.args[0]
        self.assertEqual(message, protocol.ack_v6(0, 0))
        self.assertEqual(link.last_ack_at, 100.0)


if __name__ == "__main__":
    unittest.main()
