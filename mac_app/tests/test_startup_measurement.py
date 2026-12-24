
import unittest

from tools.tests.test_native_performance_budgets import WeightBudgets


class VisibleStartupBudget(WeightBudgets):
    def test_visible_startup_budget(self):
        self.assert_startup_work()


def load_tests(_loader, _tests, _pattern):
    return unittest.TestSuite([VisibleStartupBudget("test_visible_startup_budget")])
