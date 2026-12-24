
import time
import unittest
from unittest import mock

from core import link_timing, link_trace
from core.tests import made_up_time
from core.tests.responder_harness import wait_for
from core.tests.test_link import Side, machine_with_peer


IDLE_SECONDS = 35.0
MAX_CALLS_A_SECOND = 50


class NoTrace:
    def __init__(self, *_args, **_kwargs):
        pass

    def bind(self, *_args):
        pass

    def enable_socket(self, *_args):
        pass

    def event(self, *_args, **_kwargs):
        pass

    def received(self, *_args, **_kwargs):
        pass

    def queue_depth(self, *_args):
        pass

    def close(self):
        pass

    def prepare(self, message):
        return message

    def recv(self, sock, size):
        return sock.recv(size)


def counting(calls):
    class CountingTrace(link_trace.LinkTrace):
        pass

    def counted(name):
        original = getattr(link_trace.LinkTrace, name)

        def call(self, *args, **kwargs):
            calls.append(name)
            return original(self, *args, **kwargs)
        return call

    for name in vars(NoTrace):
        if not name.startswith("_"):
            setattr(CountingTrace, name, counted(name))
    return CountingTrace


@made_up_time.each_test
class IdleCostTests(unittest.TestCase):
    def measure(self, factory, calls):
        with mock.patch.object(link_timing, "LinkTrace", factory):
            machine = machine_with_peer()
            outbound = Side(machine).link(reconnect_seconds=30)
            try:
                outbound.start()
                self.assertTrue(wait_for(lambda: outbound.live(), 5.0))
                self.assertTrue(wait_for(lambda: outbound._quiet.quiet(time.monotonic()), 15.0))
                moves, before = self.made_up_clock.moves, len(calls)
                time.sleep(IDLE_SECONDS)
                self.assertTrue(outbound.live())
                self.assertEqual(machine.injected(), [])
                return self.made_up_clock.moves - moves, len(calls) - before
            finally:
                outbound.stop()
                machine.stop()

    def test_the_recorder_adds_no_idle_wakes_and_little_idle_work(self):
        calls = []
        baseline, _none = self.measure(NoTrace, calls)
        recorded, made = self.measure(counting(calls), calls)
        self.assertGreater(made, 0)
        self.assertLessEqual(made / IDLE_SECONDS, MAX_CALLS_A_SECOND)
        self.assertLessEqual(abs(recorded - baseline), baseline * 0.05, (baseline, recorded))


if __name__ == "__main__":
    unittest.main()
