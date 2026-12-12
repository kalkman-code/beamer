"""The crossing harness must observe quiet, not merely equal message totals."""

from types import SimpleNamespace
import unittest
from unittest import mock

from core.tests.crossing_harness import Net


class CrossingQuiescence(unittest.TestCase):
    def net_with_traffic(self, stop_at):
        clock = SimpleNamespace(now=1.0)
        shell = SimpleNamespace(sent_count=0, handled_count=0, busy=lambda: False)

        def pump():
            if clock.now < stop_at:
                shell.sent_count += 1
                shell.handled_count += 1

        net = Net(self, {})
        net.desks["desk"] = SimpleNamespace(shell=shell, hand=SimpleNamespace(pump=pump))
        return net, clock, shell

    def settle(self, net, clock, timeout):
        def sleep(seconds):
            clock.now += seconds

        with mock.patch("core.tests.crossing_harness.time.monotonic", side_effect=lambda: clock.now), \
                mock.patch("core.tests.crossing_harness.time.sleep", side_effect=sleep):
            return net.settle(timeout)

    def test_equal_totals_that_keep_advancing_are_not_quiet(self):
        net, clock, shell = self.net_with_traffic(stop_at=1.09)
        self.assertFalse(self.settle(net, clock, 0.12),
                         "balanced traffic did not leave the required 50 ms quiet interval")
        self.assertGreater(shell.sent_count, 20)

    def test_quiet_interval_starts_after_the_last_balanced_message(self):
        net, clock, shell = self.net_with_traffic(stop_at=1.03)
        self.assertTrue(self.settle(net, clock, 0.12))
        self.assertGreaterEqual(clock.now, 1.077,
                                "settling returned within 50 ms of the last balanced message")

    def test_unhandled_message_still_times_out(self):
        net, clock, shell = self.net_with_traffic(stop_at=0)
        shell.sent_count = 1
        self.assertFalse(self.settle(net, clock, 0.12))

    def test_a_scheduling_pause_does_not_turn_proven_quiet_into_a_timeout(self):
        net, clock, shell = self.net_with_traffic(stop_at=0)

        def resume_after_deadline(seconds):
            clock.now += 1.1

        with mock.patch("core.tests.crossing_harness.time.monotonic", side_effect=lambda: clock.now), \
                mock.patch("core.tests.crossing_harness.time.sleep", side_effect=resume_after_deadline):
            self.assertTrue(net.settle(1.0),
                            "the message frontier stayed quiet throughout the original deadline")

    def test_work_finishing_after_the_deadline_does_not_create_timely_quiet(self):
        net, clock, shell = self.net_with_traffic(stop_at=0)
        shell.sent_count = 1

        def finish_after_deadline(seconds):
            clock.now += 1.1
            shell.handled_count = 1

        with mock.patch("core.tests.crossing_harness.time.monotonic", side_effect=lambda: clock.now), \
                mock.patch("core.tests.crossing_harness.time.sleep", side_effect=finish_after_deadline):
            self.assertFalse(net.settle(1.0))

    def test_less_than_50_ms_quiet_before_deadline_still_fails_after_a_pause(self):
        net, clock, shell = self.net_with_traffic(stop_at=0)
        shell.sent_count = 1

        def pump():
            if clock.now >= 1.96:
                shell.handled_count = 1

        def sleep(seconds):
            clock.now += 0.1 if clock.now >= 1.97 else seconds

        net.desks["desk"].hand.pump = pump
        with mock.patch("core.tests.crossing_harness.time.monotonic", side_effect=lambda: clock.now), \
                mock.patch("core.tests.crossing_harness.time.sleep", side_effect=sleep):
            self.assertFalse(net.settle(1.0),
                             "quiet after the deadline cannot complete the required interval")


if __name__ == "__main__":
    unittest.main()
