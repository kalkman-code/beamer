"""The text size preference: its choices, its pixel sizes and where it may travel."""

import unittest
from unittest import mock

from core import feature_flags, ui_text_size


class UiTextSizeTests(unittest.TestCase):
    def test_choices_start_at_standard_and_grow(self):
        self.assertEqual(ui_text_size.CHOICES[0], ui_text_size.DEFAULT)
        self.assertGreaterEqual(len(ui_text_size.CHOICES), 3)
        scales = [ui_text_size.SCALES[choice] for choice in ui_text_size.CHOICES]
        self.assertEqual(scales, sorted(set(scales)))
        self.assertEqual(scales[0], 1.0)

    def test_unknown_values_read_as_standard(self):
        for bad in (None, 2, "", "huge", True, ["large"]):
            with self.subTest(value=bad):
                self.assertEqual(ui_text_size.normalise(bad), ui_text_size.DEFAULT)
        self.assertEqual(ui_text_size.normalise(" LARGE "), "large")

    def test_standard_keeps_every_size_beamer_already_draws(self):
        for size in (9.5, 10.5, 11.5, 12, 12.5, 13, 15, 24, 92):
            self.assertEqual(ui_text_size.pixels(size), round(size))

    def test_each_size_grows_and_large_type_is_capped(self):
        for small, large in zip(ui_text_size.CHOICES, ui_text_size.CHOICES[1:]):
            for size in (10, 12, 13, 15, 24):
                self.assertGreater(ui_text_size.pixels(size, large), ui_text_size.pixels(size, small))
        self.assertEqual(ui_text_size.pixels(13, "larger"), 17)
        self.assertEqual(ui_text_size.pixels(92, "larger"), 92 + ui_text_size.GROWTH_LIMIT)

    def test_a_drawn_size_gives_back_the_size_it_came_from(self):
        # A live switch reads the pixels on show; a rounding step lost here would stay lost.
        for choice in ui_text_size.CHOICES:
            for size in range(1, 200):
                self.assertEqual(ui_text_size.logical(ui_text_size.pixels(size, choice), choice), size)

    def test_switching_the_feature_off_draws_standard_and_keeps_the_choice(self):
        self.assertEqual(ui_text_size.active("larger"), "larger")
        with mock.patch.object(feature_flags, "UI_TEXT_SIZE_ENABLED", False):
            self.assertEqual(ui_text_size.active("larger"), "standard")
            self.assertEqual(ui_text_size.normalise("larger"), "larger")

    def test_text_size_is_excluded_from_shared_settings(self):
        from core import settings_sync

        for keys in settings_sync.GROUP_KEYS.values():
            self.assertNotIn(ui_text_size.SETTING, keys)


if __name__ == "__main__":
    unittest.main()
