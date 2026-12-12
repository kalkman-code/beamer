"""Frame timing degrades pacing, and live artwork is omitted only for the crossing that overran."""

import unittest

from core.design_policy import FrameBudget


class FrameBudgetTests(unittest.TestCase):
    def steps(self, budget, work, frames):
        """The rates `budget` steps to over `frames` frames of `work` seconds each."""
        out = []
        for _ in range(frames):
            if budget.observe(work):
                out.append(budget.rate)
        return out

    def test_overload_steps_to_60_then_30_then_omits_at_every_refresh(self):
        # Require two consecutive 24-frame windows over the 8 ms CPU p95 budget.
        for refresh, ladder in ((60, [30, 0]), (120, [60, 30, 0]), (144, [60, 30, 0]),
                                (240, [60, 30, 0]), (50, [30, 0])):
            with self.subTest(refresh=refresh):
                budget = FrameBudget()
                budget.bind(refresh, ('screen', 'rupture'))
                self.assertEqual(self.steps(budget, .009, 47), [])
                self.assertEqual(self.steps(budget, .009, 1), ladder[:1])
                self.assertEqual(self.steps(budget, .009, 48 * len(ladder)), ladder[1:])
                self.assertEqual(budget.rate, 0)
                self.assertTrue(budget.omitted)
                self.assertIsNone(budget.limit)
                self.assertEqual(self.steps(budget, .009, 96), [])

    def test_within_budget_work_keeps_the_display_rate(self):
        for refresh, work in ((60, .0079), (120, .0079), (144, .0079), (360, .002), (500, .001)):
            with self.subTest(refresh=refresh):
                budget = FrameBudget()
                budget.bind(refresh, ('screen', 'effect'))
                self.assertEqual(self.steps(budget, work, 480), [])
                self.assertEqual(budget.rate, refresh)
                self.assertIsNone(budget.limit)

    def test_one_bad_window_or_alternating_windows_never_step(self):
        budget = FrameBudget()
        budget.bind(120, ('screen', 'effect'))
        for _ in range(10):
            self.assertEqual(self.steps(budget, .012, 24), [])
            self.assertEqual(self.steps(budget, .004, 24), [])
        self.assertEqual(budget.rate, 120)

    def test_a_new_crossing_style_or_display_restores_an_omitted_effect(self):
        budget = FrameBudget()
        budget.bind(60, ('screen-a', 'depart-1'))
        self.steps(budget, .02, 96)
        self.assertTrue(budget.omitted)
        self.assertFalse(budget.bind(60, ('screen-a', 'depart-1')))
        self.assertTrue(budget.omitted)
        for context, refresh in ((('screen-a', 'depart-2'), 60), (('screen-b', 'depart-2'), 120)):
            self.assertTrue(budget.bind(refresh, context))
            self.assertFalse(budget.omitted)
            self.assertEqual(budget.rate, refresh)
            self.steps(budget, .02, 200)

    def test_360_hz_overload_halves_once_on_its_interval_then_follows_the_ladder(self):
        budget = FrameBudget()
        budget.bind(360, ('screen-a', 'jacquard'))
        self.assertEqual(self.steps(budget, .004, 48), [180])
        self.assertEqual(budget.limit, 180)
        # 4 ms is within 8 ms: 180 holds.
        self.assertEqual(self.steps(budget, .004, 240), [])
        self.assertEqual(self.steps(budget, .020, 144), [60, 30, 0])
        self.assertTrue(budget.bind(360, ('screen-a', 'bubble')))
        self.assertIsNone(budget.limit)
        self.assertEqual(self.steps(budget, .004, 48), [180])
        self.assertTrue(budget.bind(240, ('screen-b', 'bubble')))
        self.assertIsNone(budget.limit)

    def test_quantised_windows_never_silence_preview_or_overlay(self):
        # GetThreadTimes can report 4 ms work as three zeroes and one 15.625 ms tick.
        for preview in (True,):
            with self.subTest(preview=preview):
                budget = FrameBudget(preview=preview)
                for _ in range(8):
                    for seconds in (0.0, 0.0, 0.0, .015625) * 30:
                        budget.observe(seconds)
                    self.assertGreater(budget.rate, 0)
                self.assertEqual(budget.rate, 15)
                for _ in range(240):
                    self.assertFalse(budget.observe(.015625))

    def test_fine_sub_budget_work_keeps_initial_rate(self):
        for preview, rate in ((False, 60), (True, 30)):
            with self.subTest(preview=preview):
                budget = FrameBudget(preview=preview)
                for _ in range(480):
                    self.assertFalse(budget.observe(.004))
                self.assertEqual(budget.rate, rate)

    def test_replay_reset_discards_downgrade_and_partial_bad_windows(self):
        for preview, rate in ((True, 30),):
            with self.subTest(preview=preview):
                budget = FrameBudget(preview=preview)
                for _ in range(479):
                    budget.observe(.015625)
                budget.reset()
                self.assertEqual(budget.rate, rate)
                for _ in range(239):
                    self.assertFalse(budget.observe(.015625))
                self.assertEqual(budget.rate, rate)
                self.assertTrue(budget.observe(.015625))
                self.assertLess(budget.rate, rate)

    def test_an_unbound_live_budget_steps_from_60(self):
        budget = FrameBudget()
        self.assertEqual(self.steps(budget, .015625, 96), [30, 0])


if __name__ == "__main__":
    unittest.main()
