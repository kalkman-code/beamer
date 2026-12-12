"""Deterministic arrival replay; no sockets, native helpers or capture."""

import unittest

from trace_replay import run


class TraceReplayTests(unittest.TestCase):
    def test_short_trace_reports_latency_without_inventing_a_trend(self):
        result = run([(seq, seq * .01, seq * .01) for seq in range(3)])
        self.assertEqual(result['played'], 3)
        self.assertEqual(result['residence_p95'], 40.)
        self.assertIsNone(result['residence_slope_ms_per_min'])

    def test_burst_replay_recovers_and_keeps_clock_origins_separate(self):
        rows = [(seq, 1000 + seq * .01,
                 2000 + seq * .01 + (.1 if 10 <= seq < 20 else 0))
                for seq in range(2000)]
        result = run(rows)
        self.assertEqual(result['frames'], 2000)
        self.assertEqual(result['resets'], 0)
        self.assertLessEqual(result['delay_ms'], 60.)
        self.assertTrue(any(row[1] == 'spare buffer' for row in result['transitions']))
        self.assertLess(result['residence_p95'], 200.)


if __name__ == '__main__':
    unittest.main()
