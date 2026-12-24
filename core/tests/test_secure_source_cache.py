"""The secure desktop listener reads its source settings once per change, not on every check of
every input message (GitHub #65: typing at the sign-in screen lagged), and still fails closed."""

import unittest
from unittest import mock

from core import protocol, secure_desktop
from core.tests import made_up_time
from core.tests.responder_harness import B, FakeDesktop, FakeInjector, Initiator, wait_for
from core.tests.test_secure_desktop import payload, source


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


@made_up_time.each_test
class CachedSourceTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.reads = 0
        self.stamps = 0
        self.stamp = 1
        self.value = source()
        self.cached = secure_desktop.CachedSource(self.read, self.take_stamp, clock=self.clock)

    def read(self):
        self.reads += 1
        if isinstance(self.value, Exception):
            raise self.value
        return self.value

    def take_stamp(self):
        self.stamps += 1
        if isinstance(self.stamp, Exception):
            raise self.stamp
        return self.stamp

    def test_within_the_recheck_time_the_file_is_not_touched(self):
        for _ in range(50):
            self.assertIs(self.cached(), self.value)
        self.assertEqual((self.reads, self.stamps), (1, 1))

    def test_after_the_recheck_time_only_a_changed_stamp_reads_again(self):
        self.cached()
        self.clock.now += secure_desktop.SOURCE_RECHECK_SECONDS
        self.cached()
        self.assertEqual((self.reads, self.stamps), (1, 2))
        self.stamp = 2
        self.value = {"changed": True}
        self.clock.now += secure_desktop.SOURCE_RECHECK_SECONDS
        self.assertEqual(self.cached(), {"changed": True})
        self.assertEqual(self.reads, 2)

    def test_a_failure_is_raised_every_time_and_never_cached(self):
        self.cached()
        self.clock.now += secure_desktop.SOURCE_RECHECK_SECONDS
        self.stamp = PermissionError("synthetic reparse point")
        for _ in range(3):
            with self.assertRaises(PermissionError):
                self.cached()
        self.stamp = 1
        self.value = OSError("synthetic unreadable")
        with self.assertRaises(OSError):
            self.cached()
        self.value = source()
        self.assertEqual(self.cached(), source())

    def test_a_clock_that_goes_back_checks_again(self):
        self.cached()
        self.clock.now -= 1
        self.cached()
        self.assertEqual(self.stamps, 2)

    def test_a_revocation_reaches_the_policy_within_the_recheck_time(self):
        policy = secure_desktop.GrantPolicy(payload(), self.cached, app_version="1.6.0")
        self.assertEqual(len(policy.peers()), 1)
        self.value = dict(source(), peers=[])
        self.stamp = 2
        self.clock.now += secure_desktop.SOURCE_RECHECK_SECONDS
        self.assertEqual(policy.peers(), [])
        self.stamp = PermissionError("synthetic")
        self.clock.now += secure_desktop.SOURCE_RECHECK_SECONDS
        self.assertEqual(policy.peers(), [])


@made_up_time.each_test
class SecureInputReadsTests(unittest.TestCase):
    def test_a_pointer_stream_reads_the_source_once_not_per_message(self):
        self.enterContext(mock.patch.object(secure_desktop, "_remote_source", return_value=True))
        reads = []

        def read():
            reads.append(1)
            return source()

        policy = secure_desktop.GrantPolicy(payload(), secure_desktop.CachedSource(read, lambda: 1),
                                            app_version="1.6.0")
        injector = FakeInjector()
        responder = secure_desktop.create_receiver(
            policy, injector=injector, desktop=FakeDesktop(),
            available=lambda: True, status_callback=lambda state, detail: None)
        responder.start(0)
        self.addCleanup(responder.stop)
        self.assertTrue(wait_for(lambda: responder.listening_port is not None))

        class Machine:
            port = responder.listening_port

        link = Initiator(Machine, B)
        self.addCleanup(link.close)
        link.handshake(link.hello())
        route = link.take()
        self.assertEqual(link.answer(route), ("accept", {"route": route}))
        before = len(reads)
        for _ in range(200):
            seq = link.move(1, 0)
        self.assertIsNotNone(link.acked(seq))
        self.assertTrue(wait_for(lambda: sum(c[1] for c in injector.seen() if c[0] == "move") == 200))
        # The stamp never changes, so nothing is read again; the uncached listener read the file
        # about six times a message.
        self.assertLessEqual(len(reads) - before, 1)
        self.assertEqual(responder.owner, B)


if __name__ == "__main__":
    unittest.main()
