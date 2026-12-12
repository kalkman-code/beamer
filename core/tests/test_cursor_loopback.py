"""Latency observations respect positions held between receiver placements."""

import unittest

from tools.cursor_loopback import first_reach


class LatencyObservationTests(unittest.TestCase):
    def test_prediction_already_at_the_hand_has_zero_extra_wait(self):
        self.assertEqual(first_reach([(0, 0), (10, 24), (30, 12), (50, 48)], 20, 20), 20)

    def test_a_repaid_prediction_is_not_credited_after_it_moved_back(self):
        self.assertEqual(first_reach([(0, 0), (10, 24), (30, 12), (50, 48)], 35, 20), 50)

    def test_a_position_never_reached_is_not_reported_as_delivered(self):
        self.assertIsNone(first_reach([(0, 0), (10, 8)], 15, 16))


if __name__ == '__main__':
    unittest.main()
