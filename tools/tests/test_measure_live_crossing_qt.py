"""Pure arithmetic of tools/measure_live_crossing_qt.py; any host, no Qt.

python -m unittest tools.tests.test_measure_live_crossing_qt
"""
import unittest

from tools.measure_live_crossing_qt import (cases_for, decode_presentmon_log, delivered_rate, dwm_delta,
                                            gpu_instance, gpu_totals, gpu_window, idle_gate, late_intervals,
                                            pair_work, parse_presentmon_csv, percentile, presentmon_window,
                                            summarise)


class Arithmetic(unittest.TestCase):
    def test_percentile_is_nearest_rank(self):
        self.assertEqual(percentile([], 0.95), 0.0)
        self.assertEqual(percentile([3, 1, 2], 0.5), 2)
        self.assertEqual(percentile(list(range(1, 21)), 0.95), 19)

    def test_delivered_rate_counts_intervals_between_completions(self):
        self.assertEqual(delivered_rate([]), 0.0)
        self.assertEqual(delivered_rate([1.0]), 0.0)
        self.assertAlmostEqual(delivered_rate([0.0, 0.5, 1.0]), 2.0)
        self.assertAlmostEqual(delivered_rate([i / 120 for i in range(121)]), 120.0)

    def test_late_intervals_use_one_and_a_half_periods(self):
        stamps = [0.0, 1 / 60, 2 / 60, 2 / 60 + 0.03, 2 / 60 + 0.031]
        self.assertEqual(late_intervals(stamps, 60), 1)
        self.assertEqual(late_intervals(stamps, 0), 0)

    def test_pair_work_takes_the_latest_producing_tick_before_each_paint(self):
        ticks = [(0.0, 0.002, True), (0.010, 0.013, False), (0.020, 0.021, True)]
        paints = [(0.003, 0.004), (0.014, 0.016), (0.022, 0.025)]
        work = pair_work(ticks, paints)
        self.assertAlmostEqual(work[0], 0.002 + 0.001)
        self.assertAlmostEqual(work[1], 0.002 + 0.002)  # the non-producing tick is skipped
        self.assertAlmostEqual(work[2], 0.001 + 0.003)
        self.assertEqual(pair_work([], [(0.0, 0.001)]), [0.001])

    def test_dwm_delta(self):
        before = {"cRefresh": 10, "cFrame": 5, "cFramesDropped": 0, "t": 1.0}
        after = {"cRefresh": 130, "cFrame": 65, "cFramesDropped": 2, "t": 2.0}
        self.assertEqual(dwm_delta(before, after), {"cRefresh": 120, "cFrame": 60, "cFramesDropped": 2})
        self.assertIsNone(dwm_delta(None, after))

    def test_gpu_instances_and_totals(self):
        self.assertEqual(gpu_instance("pid_42_luid_0x00000000_0x0000D1F1_phys_0_eng_0_engtype_3D"), (42, "3D"))
        self.assertIsNone(gpu_instance("_Total"))
        self.assertIsNone(gpu_instance("pid_x_luid"))
        items = [("pid_42_luid_0x0_0x1_phys_0_eng_0_engtype_3D", 2.5),
                 ("pid_42_luid_0x0_0x1_phys_0_eng_1_engtype_Copy", 1.0),
                 ("pid_7_luid_0x0_0x1_phys_0_eng_0_engtype_3D", 9.0),
                 ("pid_8_luid_0x0_0x1_phys_0_eng_0_engtype_3D", 50.0)]
        totals = gpu_totals(items, [42, 7, 99])
        self.assertEqual(totals[42], {"3d": 2.5, "all": 3.5, "instances": 2})
        self.assertEqual(totals[7]["3d"], 9.0)
        self.assertEqual(totals[99], {"3d": 0.0, "all": 0.0, "instances": 0})

    def test_gpu_window(self):
        samples = [{"t": 1.0, "dwm_3d": 2.0}, {"t": 2.0, "dwm_3d": 4.0}, {"t": 3.0, "dwm_3d": 9.0}]
        self.assertEqual(gpu_window(samples, 1.0, 2.0, "dwm_3d"), {"n": 2, "mean": 3.0, "max": 4.0})
        self.assertEqual(gpu_window(samples, 5.0, 6.0, "dwm_3d"), {"n": 0, "mean": None, "max": None})

    def test_idle_gate(self):
        self.assertEqual(idle_gate(700, 5, "Default", 600), (True, "idle"))
        self.assertFalse(idle_gate(30, 5, "Default", 600)[0])
        self.assertFalse(idle_gate(700, 3, "Default", 600)[0])
        self.assertFalse(idle_gate(700, 1, "Default", 600)[0])
        self.assertFalse(idle_gate(700, 5, "Winlogon", 600)[0])

    def test_summarise_uses_budget_work_when_recorded(self):
        rec = {"ticks": [(0.0, 0.001, True)], "generation": [0.001, 0.002],
               "paints": [(0.0, 0.004, True), (0.01, 0.012, True), (0.02, 0.021, False)],
               "flushes": [(0.0, 0.005, True), (0.01, 0.013, True), (0.02, 0.022, False)],
               "work": [0.005, 0.009], "rates": [120, 120, 60]}
        row = summarise(rec, 120)
        self.assertEqual(row["frames"], 2)
        self.assertEqual(row["work_over_8ms"], 1)
        self.assertEqual(row["work_p95_ms"], 9.0)
        self.assertEqual(row["budget_downgrades"], 1)
        self.assertEqual(row["budget_rate_last"], 60)
        self.assertAlmostEqual(row["delivered_hz"], 1 / 0.008, places=1)

    def test_cases_cover_styles_switches_glow_and_custom_palettes(self):
        rows = cases_for(["aperture"], ["edge", "corner", "arrival", "switch"])
        kinds = {(r["engine"], r["style"], r["palette"], r["kind"], r.get("choice")) for r in rows}
        self.assertIn(("effects", "aperture", "default", "switch", None), kinds)
        self.assertIn(("effects", "aperture", "default", "arrival", None), kinds)
        self.assertIn(("effects", "glow", "default", "switch", "locator"), kinds)
        self.assertIn(("edge_glow", "beam", "default", "corner", None), kinds)
        self.assertIn(("effects", "glow", "custom8", "edge", None), kinds)
        self.assertIn(("effects", "beam", "custom1", "arrival", None), kinds)
        self.assertNotIn(("edge_glow", "glow", "default", "switch", None), kinds)
        self.assertNotIn(("edge_glow", "glow", "default", "arrival", None), kinds)
        self.assertFalse(any(r.get("bounce") for r in rows))
        bounce = cases_for(["aperture"], ["bounce"], include_glow=False, include_custom=False)
        self.assertEqual(bounce, [{"engine": "effects", "style": "aperture", "palette": "default", "kind": "edge",
                                   "bounce": True}])

    def test_presentmon_csv_parsing_and_window_summary(self):
        import tempfile
        from pathlib import Path

        csv_text = (
            "Application,ProcessID,PresentMode,Dropped,CPUStartDateTime,MsBetweenPresents,MsUntilDisplayed\n"
            "dwm.exe,400,Composed: Flip,0,2026-12-17 15:00:01.000000000,8.33,8.50\n"
            "dwm.exe,400,Composed: Flip,1,2026-12-17 15:00:01.008330000,16.67,NA\n"
            "python.exe,500,Hardware: Legacy Flip,0,2026-12-17 15:00:05.000000000,8.00,9.00\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pm.csv"
            path.write_text(csv_text, encoding="utf-8")
            rows = parse_presentmon_csv(path)
        self.assertEqual(len(rows), 3)
        start = rows[0]["t"] - 0.1
        end = rows[1]["t"] + 0.1
        summary = presentmon_window(rows, start, end, {400})
        self.assertEqual(summary["frames"], 2)
        self.assertEqual(summary["dropped"], 1)
        self.assertEqual(summary["ms_between_p95"], 16.67)
        self.assertEqual(summary["ms_display_p95"], 8.5)
        self.assertEqual(summary["present_modes"], ["Composed: Flip"])
        utf16 = "error: failed to start trace session: access denied.".encode("utf-16")
        self.assertIn("access denied", decode_presentmon_log(utf16).lower())


if __name__ == "__main__":
    unittest.main()
