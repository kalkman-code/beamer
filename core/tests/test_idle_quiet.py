"""Quiet idle links (WIRE.md section 9): slower liveness between peers that both announce
`idle_quiet_v1`, the full rate everywhere else, and no slower crossing or loss detection while
a link carries input. Real loopback links, one initiator and one responder in this process."""

import threading
import time
import types
import unittest
from unittest import mock

from core import idle_quiet, link as link_module, protocol, receiver
from core.tests import made_up_time
from core.tests.responder_harness import B, wait_for
from core.tests.test_link import Side, machine_with_peer


class Recorder:
    """(time, type) of what each end received."""

    def __init__(self, test, link):
        self.initiator, self.responder = [], []
        deal = link._deal

        def recording_deal(message, began):
            self.initiator.append((time.monotonic(), message.get("type")))
            return deal(message, began)

        link._deal = recording_deal
        receive = receiver._Link.receive
        responder = self.responder

        def recording_receive(self_link, message, size):
            responder.append((time.monotonic(), message.get("type") if isinstance(message, dict) else None))
            return receive(self_link, message, size)

        patcher = mock.patch.object(receiver._Link, "receive", recording_receive)
        patcher.start()
        test.addCleanup(patcher.stop)

    @staticmethod
    def count(rows, kind, since):
        return sum(1 for at, got in rows if got == kind and at >= since)


def old(module):
    """`module.idle_quiet` as a release before the field sees it: it never announces it."""
    names = {name: getattr(idle_quiet, name) for name in dir(idle_quiet) if not name.startswith("__")}
    names["supported"] = lambda _platform: False
    return types.SimpleNamespace(**names)


class QuietDeadlineTests(unittest.TestCase):
    def test_full_limit_only_while_the_peer_cannot_have_turned_quiet(self):
        quiet = idle_quiet.Quiet(True, 100.0)
        self.assertEqual(quiet.silence_deadline(100.0, 2.0, 4.0), 102.0)
        self.assertEqual(quiet.silence_deadline(107.0, 2.0, 4.0), 109.0)
        self.assertEqual(quiet.silence_deadline(107.5, 2.0, 4.0), 111.5)
        self.assertEqual(quiet.silence_deadline(120.0, 2.0, 4.0), 124.0)

    def test_a_real_message_during_a_quiet_silence_restarts_the_full_limit_from_it(self):
        quiet = idle_quiet.Quiet(True, 0.0)
        quiet.touch(50.0)
        self.assertEqual(quiet.silence_deadline(48.5, 2.0, 4.0), 52.0)

    def test_the_last_real_message_never_moves_backwards(self):
        """A large frame is timed from its first byte, which can be older than a real message
        sent while it arrived."""
        quiet = idle_quiet.Quiet(True, 0.0)
        quiet.touch(11.0)
        quiet.touch(0.5)
        self.assertEqual(quiet.last_real, 11.0)
        self.assertFalse(quiet.quiet(12.0))

    def test_disabled_links_keep_the_old_limit_and_rate(self):
        quiet = idle_quiet.Quiet(False, 0.0)
        self.assertEqual(quiet.silence_deadline(500.0, 2.5, 5.0), 502.5)
        self.assertFalse(quiet.quiet(10_000.0))
        self.assertEqual(quiet.interval(10_000.0, 1.0, 3.0), 1.0)

    def test_liveness_is_ping_and_ack_only(self):
        self.assertFalse(idle_quiet.real(protocol.ping_msg(probe=1)))
        self.assertFalse(idle_quiet.real({"type": "ack", "data": {}}))
        self.assertTrue(idle_quiet.real(protocol.mousemove_msg(1, 0)))
        self.assertTrue(idle_quiet.real({"type": "clipboard", "data": {}}))

    def test_phones_never_negotiate(self):
        self.assertFalse(idle_quiet.supported("ios"))
        self.assertFalse(idle_quiet.supported("android"))
        self.assertTrue(all(idle_quiet.supported(p) for p in ("macos", "windows", "linux")))


@made_up_time.each_test
class QuietLinkTests(unittest.TestCase):
    def connect(self):
        machine = machine_with_peer()
        self.addCleanup(machine.stop)
        side = Side(machine)
        link = side.link()
        self.addCleanup(link.stop)
        recorder = Recorder(self, link)
        link.start()
        self.assertTrue(wait_for(lambda: link.live() and B in machine.responder.links(), 5.0))
        responder_link = machine.responder._links[B]
        return machine, side, link, responder_link, recorder

    # Negotiation and compatibility

    def test_both_new_ends_negotiate(self):
        _machine, _side, link, responder_link, _recorder = self.connect()
        self.assertTrue(link._quiet.enabled)
        self.assertTrue(responder_link.quiet.enabled)

    def test_an_old_initiator_keeps_the_full_rate_both_ways(self):
        with mock.patch.object(link_module, "idle_quiet", old(link_module)):
            _machine, _side, link, responder_link, recorder = self.connect()
            self.assertFalse(link._quiet.enabled)
            self.assertFalse(responder_link.quiet.enabled)
            self.assert_full_rate(link, recorder, with_quiet_after=0.5)

    def test_an_old_responder_keeps_the_full_rate_both_ways(self):
        with mock.patch.object(receiver, "idle_quiet", old(receiver)):
            _machine, _side, link, responder_link, recorder = self.connect()
            self.assertFalse(link._quiet.enabled)
            self.assertFalse(responder_link.quiet.enabled)
            self.assert_full_rate(link, recorder, with_quiet_after=0.5)

    def test_the_hello_field_is_optional_and_old_readers_ignore_it(self):
        hello = protocol.hello_v6(B, "Near", "macos", "1.6.0", [], 24820, ping_rtt=True, idle_quiet_v1=True)
        self.assertIs(hello["data"][idle_quiet.FIELD], True)
        bare = protocol.hello_v6(B, "Near", "macos", "1.6.0", [], 24820, ping_rtt=True)
        self.assertNotIn(idle_quiet.FIELD, bare["data"])
        stripped = {key: value for key, value in hello["data"].items() if key != idle_quiet.FIELD}
        self.assertEqual(stripped, bare["data"])

    def assert_full_rate(self, link, recorder, with_quiet_after):
        with mock.patch.object(idle_quiet, "QUIET_AFTER_SECONDS", with_quiet_after):
            time.sleep(1.0)
            start = time.monotonic()
            time.sleep(4.0)
        acks = Recorder.count(recorder.initiator, "ack", start)
        pings_in = Recorder.count(recorder.responder, "ping", start)
        self.assertGreaterEqual(acks, 8, "a responder heartbeat goes every 0.4 s")
        self.assertGreaterEqual(pings_in, 6, "an initiator probes and echoes about once a second each")
        self.assertTrue(link.live())

    # Quiet rate

    def test_a_quiet_link_sends_a_fraction_and_stays_up(self):
        with mock.patch.object(idle_quiet, "QUIET_AFTER_SECONDS", 1.0):
            _machine, side, link, responder_link, recorder = self.connect()
            self.assertTrue(wait_for(lambda: link._quiet.quiet(link._clock()), 13.0))
            time.sleep(0.5)
            start = time.monotonic()
            time.sleep(12.0)
        acks = Recorder.count(recorder.initiator, "ack", start)
        pings_out = Recorder.count(recorder.initiator, "ping", start)
        pings_in = Recorder.count(recorder.responder, "ping", start)
        # Full rate over 12 s would be about 30 acks, 24 pings each way.
        self.assertLessEqual(acks, 7)
        self.assertGreaterEqual(acks, 5)
        self.assertLessEqual(pings_out, 9)
        self.assertLessEqual(pings_in, 9)
        self.assertTrue(link.live())
        self.assertIn(B, _machine.responder.links())
        self.assertFalse([text for up, text in side.states if not up], side.states)

    def test_the_first_real_message_restores_the_full_rate_and_crosses_as_fast(self):
        baseline = self.ack_after_input(quiet_after=1000.0)
        quiet = self.ack_after_input(quiet_after=3.0)
        self.assertLess(quiet["ack_seconds"], 0.1)
        self.assertLessEqual(quiet["ack_seconds"], baseline["ack_seconds"] + 0.02, (baseline, quiet))
        self.assertGreaterEqual(quiet["acks_after"], 4, "back to the 0.4 s heartbeat within 2 s")

    def ack_after_input(self, quiet_after):
        with mock.patch.object(idle_quiet, "QUIET_AFTER_SECONDS", quiet_after):
            machine, _side, link, responder_link, recorder = self.connect()
            if quiet_after < 100:
                self.assertTrue(wait_for(lambda: responder_link.quiet.quiet(time.monotonic()), 13.0))
            time.sleep(2.2)
            sent_at = time.monotonic()
            self.assertTrue(link.send_input(protocol.mousemove_msg(1, 0)))
            seq = link.last_sent_seq
            self.assertTrue(wait_for(lambda: link._last_ack_seq >= seq, 2.0))
            acked = time.monotonic() - sent_at
            time.sleep(2.0)
            acks_after = Recorder.count(recorder.initiator, "ack", sent_at + 0.2)
            link.stop()
            machine.stop()
            return dict(ack_seconds=acked, acks_after=acks_after)

    # Loss detection

    def hang_responder(self, responder_link):
        """The peer app hangs: its writer and reader wait on the link's lock, nothing is sent."""
        responder_link.cond.acquire()
        self.addCleanup(responder_link.cond.release)
        return time.monotonic()

    def ended(self, side):
        return any(not up for up, _text in side.states)

    def detect_while_carrying_input(self, quiet_after):
        with mock.patch.object(idle_quiet, "QUIET_AFTER_SECONDS", quiet_after):
            _machine, side, link, responder_link, _recorder = self.connect()
            if quiet_after < 100:
                self.assertTrue(wait_for(lambda: link._quiet.quiet(link._clock()), 13.0))
            hung = self.hang_responder(responder_link)
            self.assertTrue(link.send_input(protocol.mousemove_msg(1, 0)))
            self.assertTrue(wait_for(lambda: self.ended(side), 5.0), side.states)
            return time.monotonic() - hung

    def test_loss_while_carrying_input_is_detected_as_fast(self):
        baseline = self.detect_while_carrying_input(quiet_after=1000.0)
        quiet = self.detect_while_carrying_input(quiet_after=1.0)
        self.assertLess(baseline, 1.8)
        self.assertLessEqual(quiet, baseline + 0.15, (baseline, quiet))

    def test_a_responder_detects_a_hung_initiator_as_fast_after_input(self):
        """Keys held down on the responder are released when the link ends: that must not wait
        for the quiet limit in the seconds after real input."""
        _machine, _side, link, responder_link, _recorder = self.connect()
        self.assertTrue(link.send_input(protocol.mousemove_msg(1, 0)))
        time.sleep(0.3)
        link._cond.acquire()
        hung = time.monotonic()
        try:
            self.assertTrue(wait_for(lambda: B not in _machine.responder.links(), 4.0))
            self.assertLess(time.monotonic() - hung, 2.5 + 0.3)
        finally:
            link._cond.release()

    def test_a_real_message_from_the_responder_tightens_its_own_wait(self):
        """Quiet, the responder waits up to 5 s for a byte. If it sends something real meanwhile
        and the initiator has hung, the link must end 2.5 s after that message, as before. (A
        quiet period of 4 s still leaves the full limit room before it, as 10 s does.)"""
        with mock.patch.object(idle_quiet, "QUIET_AFTER_SECONDS", 4.0):
            machine, _side, link, responder_link, _recorder = self.connect()
            self.assertTrue(wait_for(lambda: responder_link.quiet.quiet(time.monotonic()), 13.0))
            time.sleep(0.6)
            # The initiator's writer, and any echo its reader would queue, wait on this lock.
            link._cond.acquire()
            try:
                responder_link.post(protocol.paired_msg([]))
                sent = time.monotonic()
                self.assertTrue(wait_for(lambda: B not in machine.responder.links(), 6.0))
                self.assertLess(time.monotonic() - sent, receiver.LINK_READ_TIMEOUT_SECONDS + 0.4)
            finally:
                link._cond.release()

    def test_idle_loss_on_a_quiet_link_is_detected_within_the_quiet_limit(self):
        with mock.patch.object(idle_quiet, "QUIET_AFTER_SECONDS", 1.0):
            _machine, side, link, responder_link, _recorder = self.connect()
            self.assertTrue(wait_for(lambda: link._quiet.quiet(link._clock())
                                     and responder_link.quiet.quiet(time.monotonic()), 13.0))
            time.sleep(0.5)
            hung = self.hang_responder(responder_link)
            self.assertTrue(wait_for(lambda: self.ended(side), 6.0), side.states)
            self.assertLess(time.monotonic() - hung, idle_quiet.QUIET_INITIATOR_SILENCE_SECONDS + 0.3)


if __name__ == "__main__":
    unittest.main()
