"""Fixed Design choices through real Qt controls and synthetic settings."""

import random
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from core import crossing_designs, surprise
import app_config
import test_qtport_gallery as gallery_tests
import test_design_library as library_tests

FLAGS = ("surprise_style", "surprise_colour", "surprise_size", "surprise_length")


class FixedChoiceTests(unittest.TestCase):
    setUpClass = classmethod(gallery_tests.QtPortGalleryTests.setUpClass.__func__)
    setUp = gallery_tests.QtPortGalleryTests.setUp
    tearDown = gallery_tests.QtPortGalleryTests.tearDown
    settle = gallery_tests.QtPortGalleryTests.settle

    def click(self, button):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.settle()

    def assert_cache_matches_disk(self):
        cached = self.window._window_settings()
        saved = app_config.load_settings(self.window.config_path)
        for key in (*FLAGS, "glow_style", "shortcut_arrival_style", "shake_animation", "crossing_designs"):
            self.assertEqual(cached.get(key), saved.get(key), key)

    def shuffle_on(self):
        self.window._page_ledgers["design"].select("shuffle")
        if not self.window.shuffle_styles_toggle.isChecked():
            self.click(self.window.shuffle_styles_toggle)
        self.assertTrue(self.window.shuffle_styles_toggle.isChecked())
        for key in FLAGS:
            self.assertTrue(getattr(self.window._config, key), key)
        self.window._open_design_picker()

    def assert_saved_fixed(self, expected, target=None):
        self.assertFalse(self.window.shuffle_styles_toggle.isChecked())
        self.assert_cache_matches_disk()
        saved = app_config.load_config(self.window.config_path, unpaired_ok=True)
        for key in FLAGS:
            self.assertFalse(getattr(saved, key), key)
        selected = crossing_designs.resolve(vars(saved), saved.crossing_designs,
                                            *(target or (None, None)))
        self.assertEqual(selected["glow_style"], expected)
        for seed in range(20):
            self.assertEqual(surprise.roll(selected, ("#112233", "#abcdef"),
                                           rng=random.Random(seed)), {})
        self.window._select_page("app")
        self.window._select_page("design")
        self.window._reflect_config(saved)
        if target is not None:
            self.assertEqual(self.window.design_target_choice.value, target)
        self.assertFalse(self.window.shuffle_styles_toggle.isChecked())
        self.assertEqual(self.choice.value, expected)

    def test_catalogue_family_and_intensity_end_shuffle_and_survive_reload(self):
        self.assertTrue(self.choice.featured_scroll.isHidden())
        for family in ("Membrane", "Instrument"):
            with self.subTest(family=family):
                self.shuffle_on()
                self.click(self.choice._family_buttons[family])
                self.assert_saved_fixed(self.choice.value)
        self.shuffle_on()
        self.click(self.choice._tier_buttons["rangefinder"])
        self.assert_saved_fixed("rangefinder")

    def test_per_crossing_pick_leaves_default_and_other_moments_independent(self):
        window = self.window
        default = window._config.glow_style
        shortcut = window._config.shortcut_arrival_style
        shake = window._config.shake_animation
        peer = app_config.load_settings(window.config_path)["peers"][0]["id"]
        target = (peer, "edge:right")
        picker = window.design_target_choice
        if target not in picker._buttons:
            picker.set_choices(picker.choices + [(target, "Synthetic crossing")])
        self.shuffle_on()
        self.click(picker._buttons[target])
        self.click(self.choice._family_buttons["Membrane"])
        expected = self.choice.value
        self.assert_saved_fixed(expected, target)
        saved = app_config.load_config(window.config_path, unpaired_ok=True)
        self.assertEqual(saved.glow_style, default)
        self.assertEqual(saved.shortcut_arrival_style, shortcut)
        self.assertEqual(saved.shake_animation, shake)
        self.assertNotEqual(expected, default)

    def test_shortcut_and_shake_events_preserve_crossing_and_each_other(self):
        window = self.window
        self.click(self.choice._family_buttons["Membrane"])
        crossing = window._config.glow_style
        self.assert_cache_matches_disk()
        self.shuffle_on()
        self.click(window.design_moment_choice._buttons["switch"])
        switch = window.switch_style_choice
        family = next(key for key in switch._family_buttons if key != "Simple")
        self.click(switch._family_buttons[family])
        shortcut = switch.value
        self.assert_cache_matches_disk()
        self.click(window.design_moment_choice._buttons["shake"])
        self.click(window.shake_animation_choice._buttons["cloud-dust"])
        self.assert_cache_matches_disk()
        saved = app_config.load_config(window.config_path, unpaired_ok=True)
        self.assertEqual(saved.glow_style, crossing)
        self.assertEqual(saved.shortcut_arrival_style, shortcut)
        self.assertEqual(saved.shake_animation, "cloud-dust")
        for key in FLAGS:
            self.assertTrue(getattr(saved, key), key)
        window._select_page("app")
        window._select_page("design")
        window._reflect_config(saved)
        for moment in ("crossing", "switch", "shake"):
            self.click(window.design_moment_choice._buttons[moment])
            self.assertEqual(window.design_moment_choice.value, moment)
        self.assertEqual(window.glow_style_choice.value, crossing)
        self.assertEqual(window.switch_style_choice.value, shortcut)
        self.assertEqual(window.shake_animation_choice.value, "cloud-dust")
        self.click(window.design_moment_choice._buttons["crossing"])
        self.click(self.choice._family_buttons["Instrument"])
        self.assert_saved_fixed(self.choice.value)
        saved = app_config.load_config(window.config_path, unpaired_ok=True)
        self.assertEqual(saved.shortcut_arrival_style, shortcut)
        self.assertEqual(saved.shake_animation, "cloud-dust")


class SavedChoiceTests(unittest.TestCase):
    setUpClass = classmethod(library_tests.DesignLibraryTests.setUpClass.__func__)
    setUp = library_tests.DesignLibraryTests.setUp
    tearDown = library_tests.DesignLibraryTests.tearDown
    selected = library_tests.DesignLibraryTests.selected

    def test_saved_apply_and_undo_real_clicks_refresh_the_display(self):
        library_tests.DesignLibraryTests.test_apply_click_fixes_every_shuffle_dimension_and_undo_restores_them(self)
        QTest.mouseClick(self.dialog.buttons["Apply"], Qt.MouseButton.LeftButton)
        self.dialog.refresh(self.dialog.entry["id"])
        self.assertTrue(self.flow.is_active(self.dialog.entry["preset"]))
        self.assertTrue(self.dialog.buttons["Undo"].isEnabled())
        for key in FLAGS:
            self.assertFalse(self.values[key])


if __name__ == "__main__":
    unittest.main()
