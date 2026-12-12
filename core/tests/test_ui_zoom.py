import unittest

from core import ui_zoom


class ZoomTest(unittest.TestCase):
    def test_window_grows_with_zoom_within_the_screen(self):
        self.assertEqual(ui_zoom.window_size(900, 640, 1.0, (640, 540), (1728, 1084)), (900, 640))
        self.assertEqual(ui_zoom.window_size(900, 640, 2.0, (640, 540), (1728, 1084)), (1280, 1080))
        self.assertEqual(ui_zoom.window_size(900, 640, 3.0, (640, 540), (1728, 1084)), (1728, 1084))

    def test_missing_or_bad_preferences_use_system_size(self):
        for value in (None, True, False, "1.25", {}, float("nan"), float("inf")):
            with self.subTest(value=value):
                self.assertEqual(ui_zoom.normalise(value), 1.0)

    def test_valid_fractional_zoom_and_bounds(self):
        self.assertEqual(ui_zoom.normalise(1.25), 1.25)
        self.assertEqual(ui_zoom.normalise(0.1), 0.75)
        self.assertEqual(ui_zoom.normalise(10), 3.0)
        self.assertEqual(ui_zoom.normalise(10 ** 1000), 3.0)

    def test_steps_are_reversible_and_stop_at_limits(self):
        for low, high in zip(ui_zoom.LEVELS, ui_zoom.LEVELS[1:]):
            self.assertEqual(ui_zoom.step(low, 1), high)
            self.assertEqual(ui_zoom.step(high, -1), low)
        self.assertEqual(ui_zoom.step(3, 1), 3)
        self.assertEqual(ui_zoom.step(.75, -1), .75)
        self.assertEqual(ui_zoom.step(1.2, 1), 1.25)
        self.assertEqual(ui_zoom.step(1.2, -1), 1.1)

    def test_viewport_uses_logical_units_independently_of_display_dpi(self):
        self.assertEqual(ui_zoom.content_size(900, 640, 1.25), (720, 512))
        self.assertEqual(ui_zoom.content_size(900, 640, 1), (900, 640))

    def test_window_zoom_is_excluded_from_shared_settings(self):
        from core import settings_sync
        from core.tests.test_settings_sync import mac_raw, pc_config

        raw = mac_raw()
        raw[ui_zoom.SETTING] = 1.5
        self.assertNotIn(ui_zoom.SETTING, settings_sync.mac_values(raw))
        self.assertNotIn(ui_zoom.SETTING, settings_sync.pc_values(pc_config(ui_zoom=1.5)))
        for keys in settings_sync.GROUP_KEYS.values():
            self.assertNotIn(ui_zoom.SETTING, keys)


if __name__ == "__main__":
    unittest.main()
