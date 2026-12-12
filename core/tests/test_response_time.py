import unittest
from types import SimpleNamespace

from core import protocol, receiver
from core.response_time import ResponseTime
from core.tests.responder_harness import Settings, entry, token


class ResponseTimeTests(unittest.TestCase):
    def test_jitter_is_the_change_between_consecutive_fresh_round_trips(self):
        now = [10.0]
        samples = ResponseTime(clock=lambda: now[0])
        self.assertIsNone(samples.jitter_ms)

        def echo(elapsed):
            probe = samples.new_probe()
            samples.sent(probe)
            now[0] += elapsed
            self.assertTrue(samples.echoed(probe))

        echo(.020)
        self.assertIsNone(samples.jitter_ms)
        echo(.035)
        self.assertEqual(samples.response_time_ms, 35)
        self.assertEqual(samples.jitter_ms, 15)
        self.assertFalse(samples.echoed(999))
        self.assertEqual(samples.jitter_ms, 15)
        echo(.010)
        self.assertEqual(samples.jitter_ms, 25)

        now[0] += 3.001
        self.assertIsNone(samples.jitter_ms)
        echo(.040)
        self.assertIsNone(samples.jitter_ms)
        echo(.040)
        self.assertEqual(samples.jitter_ms, 0)
        samples.reset()
        self.assertIsNone(samples.jitter_ms)
        echo(.010)
        self.assertIsNone(samples.jitter_ms)

    def test_responder_probe_is_not_starved_by_queued_traffic(self):
        sent = []
        own, peer = b"o" * 16, b"p" * 16
        settings = Settings([entry(peer, "Peer", token=token(1))], own=own)
        book = receiver.PeerBook(settings.load, settings.save)
        responder = receiver.LinkResponder(book, lambda: {}, status_callback=None)
        sock = SimpleNamespace(send=lambda frame: len(frame))
        def seal(message):
            sent.append(message)
            link.closed.set()
            return b"frame"
        link = receiver._Link(sock, SimpleNamespace(seal=seal), peer, protocol.key_id(token(1)), "localhost",
                              "Peer", ["ping_rtt"], own, ["ping_rtt"], True)
        link.next_response_probe = 0.0
        queued = protocol.clipboard_msg("queued traffic")
        link.outbox.append(queued)
        responder._writer(link)
        self.assertEqual(sent[0]["type"], protocol.MSG_PING)
        self.assertIn("probe", sent[0]["data"])
        self.assertEqual(list(link.outbox), [queued])

    def test_only_a_live_matching_echo_produces_a_fresh_sample(self):
        now = [10.0]
        samples = ResponseTime(clock=lambda: now[0])

        probe = samples.new_probe()
        now[0] = 10.010
        self.assertFalse(samples.echoed(probe))
        samples.sent(probe)
        now[0] = 11.210
        self.assertIsNone(samples.new_probe())
        self.assertFalse(samples.echoed(2))
        self.assertTrue(samples.echoed(probe))
        self.assertFalse(samples.echoed(probe))
        self.assertEqual(samples.response_time_ms, 1200)

        now[0] = 14.211
        self.assertIsNone(samples.response_time_ms)

    def test_late_echo_and_reset_do_not_restore_a_sample(self):
        now = [1.0]
        samples = ResponseTime(clock=lambda: now[0])
        probe = samples.new_probe()
        samples.sent(probe)
        now[0] = 5.0
        self.assertFalse(samples.echoed(probe))
        self.assertIsNone(samples.response_time_ms)

        next_probe = samples.new_probe()
        samples.sent(next_probe)
        samples.reset()
        now[0] = 5.01
        self.assertFalse(samples.echoed(next_probe))
        self.assertIsNone(samples.response_time_ms)

    def test_reported_round_trip_is_bounded_fresh_and_resettable(self):
        now = [10.0]
        samples = ResponseTime(clock=lambda: now[0])
        self.assertTrue(samples.report(24))
        self.assertEqual(samples.response_time_ms, 24)
        self.assertFalse(samples.report(3001))
        self.assertEqual(samples.response_time_ms, 24)
        now[0] += 3.001
        self.assertIsNone(samples.response_time_ms)
        self.assertTrue(samples.report(0))
        samples.reset()
        self.assertIsNone(samples.response_time_ms)


if __name__ == "__main__":
    unittest.main()
