"""The responder's listener sleeps until a connection or stop(), instead of polling accept()
ten times a second, and stop() still ends it at once."""

import socket
import time
import unittest
from unittest import mock

from core import receiver
from core.tests import made_up_time
from core.tests.responder_harness import B, Machine, entry, wait_for


class CountingSelector:
    calls = 0

    def __init__(self):
        self._inner = CountingSelector.default()

    def register(self, *args, **kwargs):
        return self._inner.register(*args, **kwargs)

    def select(self, timeout=None):
        CountingSelector.calls += 1
        return self._inner.select(timeout)

    def close(self):
        self._inner.close()


@made_up_time.each_test
class ListenerIdleTests(unittest.TestCase):
    def test_an_idle_listener_does_not_wake_and_stops_at_once(self):
        CountingSelector.calls = 0
        CountingSelector.default = receiver.selectors.DefaultSelector
        with mock.patch.object(receiver.selectors, "DefaultSelector", CountingSelector):
            machine = Machine([entry(B, "Bee")]).start()
            self.addCleanup(machine.stop)
            self.assertTrue(wait_for(lambda: machine.responder.listening_port is not None, 3.0))
            time.sleep(1.5)
            self.assertGreaterEqual(CountingSelector.calls, 1, "the listener waits on a selector")
            self.assertLessEqual(CountingSelector.calls, 2, "it used to wake 15 times in 1.5 s")
            probe = socket.create_connection(("127.0.0.1", machine.responder.listening_port), timeout=2)
            probe.close()
            self.assertTrue(wait_for(lambda: CountingSelector.calls >= 2, 1.0), "a connection wakes it")
            began = time.monotonic()
            machine.responder.stop()
            self.assertLess(time.monotonic() - began, 0.5)


if __name__ == "__main__":
    unittest.main()
