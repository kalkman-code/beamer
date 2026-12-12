"""Shared landing geometry, without a platform desktop or GUI imports."""

import unittest

from core.return_edge import Rect, landing_monitor


class LandingMonitorTests(unittest.TestCase):
    def test_the_final_pixel_of_a_monitor_still_belongs_to_its_edge(self):
        cases = (
            ("left", Rect(0, 0, 100, 200), Rect(-100, 0, 100, 100)),
            ("right", Rect(0, 0, 100, 200), Rect(100, 0, 100, 100)),
            ("top", Rect(0, 0, 200, 100), Rect(0, -100, 100, 100)),
            ("bottom", Rect(0, 0, 200, 100), Rect(0, 100, 100, 100)),
        )
        for edge, tall, short in cases:
            with self.subTest(edge=edge):
                self.assertEqual(landing_monitor([tall, short], edge, 99), short)
                self.assertEqual(landing_monitor([tall, short], edge, 100), tall)
