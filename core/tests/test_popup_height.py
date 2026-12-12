"""Popup bounds in logical pixels/points; no desktop or GUI imports."""

import unittest

from core.popup import popup_height


class PopupHeightTests(unittest.TestCase):
    def test_more_than_ten_items_fit_without_a_row_cap(self):
        height = popup_height([24] * 18, 900, 12)
        self.assertEqual(height, 444)
        self.assertEqual((height - 12) // 24, 18)

    def test_exact_fit_does_not_scroll(self):
        self.assertEqual(popup_height([30] * 20, 620, 20), 620)

    def test_overflow_uses_all_available_room(self):
        height = popup_height([30] * 40, 620, 20)
        self.assertEqual(height, 620)
        self.assertEqual((height - 20) // 30, 20)

    def test_dpi_is_applied_once_when_converting_physical_work_area(self):
        for scale, visible in ((1, 30), (1.5, 23), (2, 17)):
            with self.subTest(scale=scale):
                height = popup_height([30] * 30, 1080 / scale, 20)
                self.assertEqual((height - 20) // 30, visible)

    def test_current_monitor_work_area_controls_height(self):
        self.assertEqual(popup_height([40] * 20, 1040, 24), 824)
        self.assertEqual(popup_height([40] * 20, 680, 24), 680)

    def test_variable_wrapped_rows_and_chrome_count_towards_height(self):
        self.assertEqual(popup_height([20, 55, 34, 60], 300, 76), 245)
        self.assertEqual(popup_height([20, 55, 34, 60], 200, 76), 200)

    def test_fractional_geometry_does_not_clip_a_row_or_exceed_the_screen(self):
        self.assertEqual(popup_height([24.25] * 4, 200.5, 10.25), 108)
        self.assertEqual(popup_height([24.25] * 8, 200.5, 10.25), 200)

    def test_empty_list_and_unavailable_work_area(self):
        self.assertEqual(popup_height([], 900, 70), 70)
        self.assertEqual(popup_height([24], 0, 70), 0)
        self.assertEqual(popup_height([24], -1, 70), 0)

    def test_phone_recipients_have_no_six_row_or_390_point_cap(self):
        self.assertEqual(popup_height([48] * 12, 900, 70), 646)
        self.assertEqual(popup_height([48] * 30, 700, 70), 700)
