"""Idle transport failures retain evidence without an input owner or native desktop."""

import errno
import threading
import unittest
from unittest import mock

from core import link_trace, protocol
from core.tests.responder_harness import wait_for
from core.tests.test_link import Side, machine_with_peer
from core.tests import made_up_time, waiting


@made_up_time.each_test
class IdleFailureTraceTests(unittest.TestCase):
    def serving_finished(self, outbound):
        finished = threading.Event()
        serve = outbound._serve

        def served(*args):
            try:
                return serve(*args)
            finally:
                finished.set()

        outbound._serve = served
        return finished

    def test_idle_socket_failures_dump_after_the_down_callback(self):
        failures = (OSError(errno.EIO, "socket failure"),
                    ConnectionAbortedError(errno.ECONNABORTED, "aborted"),
                    ConnectionResetError(errno.ECONNRESET, "reset"),
                    protocol.ConnectionClosed("closed"))
        for error in failures:
            with self.subTest(error=type(error).__name__):
                machine = machine_with_peer()
                side = Side(machine)
                outbound = side.link(reconnect_seconds=30)
                recv = link_trace.LinkTrace.recv
                observed = []
                finished = self.serving_finished(outbound)

                def fail(trace, sock, size):
                    if trace.direction == "outbound":
                        raise error
                    return recv(trace, sock, size)

                def dumped(peer, reason):
                    observed.append((peer, reason, list(side.states), outbound.live()))

                try:
                    with mock.patch.object(link_trace.LinkTrace, "recv", fail), \
                            mock.patch.object(link_trace, "dump_peer", side_effect=dumped):
                        outbound.start()
                        self.assertTrue(wait_for(lambda: side.ups), side.states)
                        self.assertTrue(waiting.happened(finished), side.states)
                        outbound.stop()
                    self.assertEqual(outbound.last_sent_seq, 0)
                    self.assertEqual(len(observed), 1, "idle socket failure lost its recorder")
                    peer, reason, states, live = observed[0]
                    self.assertEqual((peer, reason), (outbound.peer_id, "link_lost"))
                    self.assertFalse(live)
                    self.assertFalse(states[-1][0], "release callback must precede the dump")
                finally:
                    outbound.stop()
                    machine.stop()

    def test_local_drop_does_not_dump_a_transport_fault(self):
        machine = machine_with_peer()
        side = Side(machine)
        outbound = side.link(reconnect_seconds=30)
        finished = self.serving_finished(outbound)
        try:
            with mock.patch.object(link_trace, "dump_peer") as dump:
                outbound.start()
                self.assertTrue(wait_for(outbound.live), side.states)
                outbound.drop("Portal screen-sharing preference changed")
                self.assertTrue(waiting.happened(finished), side.states)
                dump.assert_not_called()
        finally:
            outbound.stop()
            machine.stop()

    def test_local_stop_does_not_dump_a_transport_fault(self):
        for wait in (True, False):
            with self.subTest(wait=wait):
                machine = machine_with_peer()
                side = Side(machine)
                outbound = side.link(reconnect_seconds=30)
                finished = self.serving_finished(outbound)
                try:
                    with mock.patch.object(link_trace, "dump_peer") as dump:
                        outbound.start()
                        self.assertTrue(wait_for(outbound.live), side.states)
                        outbound.stop(wait=wait)
                        self.assertTrue(waiting.happened(finished), side.states)
                        dump.assert_not_called()
                finally:
                    outbound.stop()
                    machine.stop()

    def test_disabling_or_removing_the_pair_does_not_dump_a_transport_fault(self):
        for removed in (False, True):
            with self.subTest(removed=removed):
                machine = machine_with_peer()
                side = Side(machine)
                outbound = side.link(reconnect_seconds=30)
                finished = self.serving_finished(outbound)
                try:
                    with mock.patch.object(link_trace, "dump_peer") as dump:
                        outbound.start()
                        self.assertTrue(wait_for(outbound.live), side.states)
                        if removed:
                            side.settings.data["peers"].clear()
                        else:
                            side.peer()["send"] = False
                        outbound._checked_at = 0
                        self.assertTrue(waiting.happened(finished), side.states)
                        dump.assert_not_called()
                finally:
                    outbound.stop()
                    machine.stop()


if __name__ == "__main__":
    unittest.main()
