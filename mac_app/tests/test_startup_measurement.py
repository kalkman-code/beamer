"""Measure launch to the visible settings window under the AppKit guard."""

import json
import os
import statistics
import unittest

from tools.tests.test_native_performance_budgets import WeightBudgets


class VisibleStartupBudget(WeightBudgets):
    def test_visible_startup_budget(self):
        results = []
        for _ in range(3):
            before = os.getloadavg()[0]
            self.assertLess(before, 20, "Host load before the startup sample")
            result, = self.startup_runs(runs=1, mac_launch=True)
            after = os.getloadavg()[0]
            print("MAC_VISIBLE_STARTUP=" + json.dumps(dict(
                seconds=result["ready_seconds"], load_before=before, load_after=after)), flush=True)
            self.assertLess(after, 20, "Host load after the startup sample")
            self.assertTrue(result["window_visible"] and result["foreground_unchanged"])
            results.append(result["ready_seconds"])
        self.assertLessEqual(statistics.median(results), 2.5)


def load_tests(_loader, _tests, _pattern):
    return unittest.TestSuite([VisibleStartupBudget("test_visible_startup_budget")])
