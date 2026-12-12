"""The link timing line: every 30 s while input flows, every 5 minutes while the link only pings."""

import unittest
from unittest.mock import patch

from core import link_timing


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TimingLineCadenceTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.timing = link_timing.LinkTiming("inbound", clock=self.clock)

    def lines(self, advance, stages):
        for stage in stages:
            self.timing.add(stage, 0.001)
        self.clock.now += advance
        with patch.object(link_timing.LOGGER, "info") as info:
            self.timing.flush(ping_ms=1.2, peer_ping_ms=2.4)
        return [call.args for call in info.call_args_list]

    def test_an_idle_link_logs_every_five_minutes(self):
        self.assertEqual(self.lines(31.0, ["write", "decode", "dispatch"]), [])
        self.assertEqual(self.lines(31.0, ["write"]), [])
        logged = self.lines(link_timing.IDLE_LOG_SECONDS, ["write"])
        self.assertEqual(len(logged), 1)
        self.assertIn("write_ms(count/mean/max)=3/", logged[0][5])
        self.assertEqual(logged[0][3], 1.2)
        self.assertEqual(logged[0][4], 2.4)

    def test_a_link_carrying_input_logs_every_thirty_seconds(self):
        for stage in ("input_lock", "inject", "input_queue"):
            with self.subTest(stage=stage):
                self.assertEqual(self.lines(10.0, ["write", stage]), [])
                self.assertEqual(len(self.lines(21.0, ["write"])), 1)

    def test_input_after_a_quiet_spell_logs_at_the_next_flush(self):
        self.assertEqual(self.lines(200.0, ["write"]), [])
        self.assertEqual(len(self.lines(0.5, ["inject"]), ), 1)

    def test_force_logs_whatever_the_cadence(self):
        self.timing.add("write", 0.001)
        with patch.object(link_timing.LOGGER, "info") as info:
            self.timing.flush(force=True)
        self.assertEqual(info.call_count, 1)


if __name__ == "__main__":
    unittest.main()
