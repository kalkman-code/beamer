"""PROFILE160: the live Mac crossing probe's arithmetic, on any host (no AppKit import)."""
import unittest

from tools import measure_live_crossing_mac as probe


def frames(totals, margins=None):
    margins = margins or [1.0] * len(totals)
    return [{"gen_ms": t / 2, "total_ms": t, "margin_ms": m} for t, m in zip(totals, margins)]


class SummaryTests(unittest.TestCase):
    def test_a_clean_case_passes(self):
        row = probe.summarise(frames([2.0] * 120), 130, 120, 0, 1.0)
        self.assertEqual(row["frames"], 120)
        self.assertEqual(row["delivered_fps"], 120.0)
        self.assertEqual(row["delivered_fraction_of_refresh"], 1.0)
        self.assertEqual(row["late_frames"], 0)
        self.assertTrue(row["within_8ms"])
        self.assertTrue(row["idle_stops"])
        self.assertEqual(probe.verdict(row), [])

    def test_p95_uses_the_nearest_rank(self):
        row = probe.summarise(frames([1.0] * 114 + [9.0] * 6), 120, 120, 0, 1.0)
        self.assertEqual(row["total_p95_ms"], 1.0)
        row = probe.summarise(frames([1.0] * 113 + [9.0] * 7), 120, 120, 0, 1.0)
        self.assertEqual(row["total_p95_ms"], 9.0)
        self.assertIn("p95 9.0 ms > 8.0", probe.verdict(row))

    def test_late_commits_are_counted_from_the_display_link_target(self):
        row = probe.summarise(frames([2.0] * 4, [3.0, -0.5, 1.0, -2.0]), 4, 120, 0, .1)
        self.assertEqual(row["late_frames"], 2)
        self.assertEqual(row["late_fraction"], .5)
        self.assertEqual(row["deadline_margin_p5_ms"], -2.0)

    def test_thread_cpu_is_reported_beside_elapsed(self):
        rows = frames([20.0] * 20)
        for index, frame in enumerate(rows):
            frame["cpu_ms"] = 3.0 if index < 19 else 12.0
        row = probe.summarise(rows, 20, 120, 0, .2)
        self.assertEqual(row["thread_cpu_p95_ms"], 3.0)
        self.assertEqual(row["total_p95_ms"], 20.0)
        self.assertIsNone(probe.summarise(frames([1.0]), 1, 120, 0, .1)["thread_cpu_p95_ms"])

    def test_missing_targets_are_not_counted_late(self):
        row = probe.summarise(frames([2.0] * 3, [None, None, None]), 3, 60, 0, .05)
        self.assertIsNone(row["late_fraction"])
        self.assertEqual(row["late_frames"], 0)

    def test_each_failure_is_named(self):
        row = probe.summarise(frames([2.0] * 10), 10, 120, 3, .1)
        row.update(peak_backing_mib=40.0, disabled=True)
        failures = probe.verdict(row)
        self.assertEqual(len(failures), 4, failures)
        self.assertTrue(any("frames 10" in f for f in failures))
        self.assertTrue(any("backing 40.0" in f for f in failures))
        self.assertTrue(any("3 ticks after" in f for f in failures))
        self.assertTrue(any("disabled" in f for f in failures))

    def test_no_frames_is_a_failure_not_a_pass(self):
        row = probe.summarise([], 0, 120, 0, 0.0)
        self.assertFalse(row["within_8ms"])
        self.assertEqual(row["delivered_fps"], 0.0)
        self.assertTrue(probe.verdict(row))


class ParserTests(unittest.TestCase):
    def test_gpu_utilisation_is_read_from_ioreg(self):
        text = '"PerformanceStatistics" = {"In use system memory"=1,"Device Utilization %"=37,"Tiler Utilization %"=5}'
        self.assertEqual(probe.parse_gpu_utilisation(text), 37)
        self.assertIsNone(probe.parse_gpu_utilisation("nothing here"))

    def test_ps_time_forms(self):
        self.assertAlmostEqual(probe.parse_ps_time("0:01.25"), 1.25)
        self.assertAlmostEqual(probe.parse_ps_time("12:03.50"), 723.5)
        self.assertAlmostEqual(probe.parse_ps_time("1:02:03.00"), 3723.0)
        self.assertAlmostEqual(probe.parse_ps_time("2-01:00:00.00"), 2 * 86400 + 3600)


if __name__ == "__main__":
    unittest.main()
