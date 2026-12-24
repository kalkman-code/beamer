"""An idle outbound writer sleeps until useful work or shutdown, on real loopback links."""

import threading
import time
import unittest
from unittest import mock

from core import idle_quiet, link as link_module, protocol
from core.tests import made_up_time
from core.tests.responder_harness import B, HERE, wait_for
from core.tests.test_link import Side, machine_with_peer


def observed_condition(lock):
    class ObservedCondition(threading.Condition):
        writer = None
        returns = 0
        waiting = threading.Event()

        def wait(self, timeout=None):
            if threading.current_thread().name != "Beamer-link-writer":
                return super().wait(timeout)
            self.writer = threading.current_thread()
            self.waiting.set()
            try:
                return super().wait(timeout)
            finally:
                self.waiting.clear()
                self.returns += 1

    return ObservedCondition(lock)


@made_up_time.each_test
class IdleWriterTests(unittest.TestCase):
    def connect(self):
        machine = machine_with_peer()
        self.addCleanup(machine.stop)
        side = Side(machine)
        link = side.link()
        condition = observed_condition(link._lock)
        link._cond = condition
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: link.live() and B in machine.responder.links()))
        self.assertTrue(condition.waiting.wait(1))
        return machine, side, link, condition

    def take_input(self, machine, link):
        self.assertTrue(link.post(protocol.focus_v6(1, HERE, resistance_px=120, reach=[])))
        self.assertTrue(wait_for(lambda: machine.responder.owner == B))

    def test_repeated_idle_acks_and_elapsed_time_do_not_wake_the_writer(self):
        # Keep periodic outgoing probes outside this short observation; incoming heartbeat ACKs
        # still cross the real socket at the negotiated quiet rate.
        with mock.patch.object(idle_quiet, "QUIET_AFTER_SECONDS", 0), \
                mock.patch.object(idle_quiet, "QUIET_PING_SECONDS", 60):
            _machine, _side, link, condition = self.connect()
            self.assertTrue(wait_for(lambda: link._last_ack_seq == 0))
            time.sleep(0.05)
            self.assertTrue(condition.waiting.wait(1))
            before_ack = link.last_ack_at
            with link._lock:
                before_returns = condition.returns
            self.assertTrue(wait_for(lambda: link.last_ack_at != before_ack, 2.5))
            time.sleep(0.05)
            with link._lock:
                self.assertEqual(condition.returns, before_returns,
                                 "idle elapsed time and repeated ACKs must not resume the writer")
            self.assertTrue(link.live())

    def test_queued_input_wakes_the_writer_and_stop_ends_it_promptly(self):
        machine, _side, link, condition = self.connect()
        self.take_input(machine, link)
        self.assertTrue(condition.waiting.wait(1))
        self.assertTrue(link.send_input(protocol.key_msg("keydown", "a")))
        self.assertTrue(wait_for(lambda: ("key", "a", True) in machine.injected(), 0.3))
        self.assertTrue(condition.waiting.wait(1))
        stopped_at = time.monotonic()
        link.stop(wait=False)
        condition.writer.join(timeout=0.3)
        self.assertFalse(condition.writer.is_alive())
        self.assertLess(time.monotonic() - stopped_at, 0.5)
        # The reader's existing socket timeout can take a second to observe close on macOS.
        link.stop()
        self.assertLess(time.monotonic() - stopped_at, 1.3)
        self.assertFalse(link.running)

    def test_an_advancing_ack_releases_a_full_input_window(self):
        machine, _side, link, _condition = self.connect()
        self.take_input(machine, link)
        deferred = []
        original_ack = link._ack
        with mock.patch.object(link, "_ack", side_effect=lambda ack: deferred.append(ack)):
            for _ in range(link_module.INPUT_WINDOW + 1):
                self.assertTrue(link.send_input(protocol.key_msg("keydown", "a")))
            self.assertTrue(wait_for(lambda: link._written_seq == link_module.INPUT_WINDOW))
            self.assertTrue(wait_for(lambda: any(ack["seq"] == link_module.INPUT_WINDOW for ack in deferred)))
            time.sleep(0.05)
            self.assertEqual(link._written_seq, link_module.INPUT_WINDOW)
            original_ack(max(deferred, key=lambda ack: ack["seq"]))
            self.assertTrue(wait_for(lambda: link._written_seq == link_module.INPUT_WINDOW + 1, 0.3))
            self.assertTrue(wait_for(lambda: len(machine.injected()) == link_module.INPUT_WINDOW + 1, 0.3))
        self.assertTrue(link.live())

    def test_clearing_the_test_stall_without_notification_keeps_its_safety_net(self):
        machine, _side, link, _condition = self.connect()
        self.take_input(machine, link)
        link._stall.set()
        self.addCleanup(link._stall.clear)
        self.assertTrue(link.send_input(protocol.key_msg("keydown", "a")))
        time.sleep(0.05)
        self.assertEqual(machine.injected(), [])
        link._stall.clear()
        self.assertTrue(wait_for(lambda: ("key", "a", True) in machine.injected(),
                                 link_module.WRITER_WAIT_SECONDS + 0.3))


if __name__ == "__main__":
    unittest.main()
