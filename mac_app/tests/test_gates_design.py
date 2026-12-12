"""Unshown AppKit Design actions; settings and controls are synthetic."""

import copy
import random
import unittest

from core import crossing_designs, surprise
from mac_app.tests.design_offscreen import AppKit, settle
from mac_app.tests import test_design_studio_interaction as studio_tests
from mac_app.tests import test_design_library as library_tests
from mac_app.tests.test_window_geometry import settings_store
import config

FLAGS = ("surprise_style", "surprise_colour", "surprise_size", "surprise_length")


class FixedChoiceTests(unittest.TestCase):
    click = studio_tests.DesignStudioInteractionTests.click
    wait = studio_tests.DesignStudioInteractionTests.wait
    tearDown = studio_tests.DesignStudioInteractionTests.tearDown

    def setUp(self):
        studio_tests.DesignStudioInteractionTests.setUp(self)
        control = self.control
        def save(raw):
            cfg = config.parse_config(raw)
            control.settings_store._cache = settings_store._merge_config(
                copy.deepcopy(control.settings_store._cache), cfg)
            return cfg
        control.settings_store.save.side_effect = save
        def save_settings(raw):
            control.settings_store._cache = copy.deepcopy(raw)
            return copy.deepcopy(raw)
        control.settings_store.save_settings.side_effect = save_settings
        del control._apply_settings

    def shuffle_on(self):
        if not self.control.shuffle_styles_switch.value:
            self.click(self.control.shuffle_styles_switch.view)
        self.control._flush()
        self.assertTrue(self.control.shuffle_styles_switch.value)
        for key in FLAGS:
            self.assertTrue(self.control.settings_store.current()["crossing"][key], key)

    def assert_saved_fixed(self, expected, target=None):
        control = self.control
        control._flush()
        raw = copy.deepcopy(control.settings_store.current())
        saved = raw["crossing"]
        for key in FLAGS:
            self.assertFalse(saved[key], key)
        selected = crossing_designs.resolve(saved, saved.get("crossing_designs", {}),
                                            *(target or (None, None)))
        self.assertEqual(selected["glow_style"], expected)
        for seed in range(20):
            self.assertEqual(surprise.roll(selected, ("#112233", "#abcdef"),
                                           rng=random.Random(seed)), {})
        self.click(control.sidebar.rows["app"][1])
        self.click(control.sidebar.rows["design"][1])
        reloaded = control.settings_store._config(raw)
        control._load_shared(settings_store.config_to_raw(reloaded))
        if target is not None:
            key = next(key for key, value in control._design_target_map.items() if value == target)
            self.assertEqual(control.design_target_select.value, key)
            self.assertEqual(control._design_target, target)
        self.assertFalse(control.shuffle_styles_switch.value)
        self.assertEqual(control.glow_style_select.value, expected)
        self.assertFalse(self.window.isVisible())

    def test_catalogue_choices_end_shuffle_and_survive_reload(self):
        library = self.control.glow_style_select
        for key in ("beam", "two_portals"):
            with self.subTest(style=key):
                self.shuffle_on()
                self.click(library.cells[key][0])
                self.assert_saved_fixed(library.value)

    def test_per_crossing_pick_preserves_default_and_other_moments(self):
        control = self.control
        baseline = copy.deepcopy(control.settings_store.current())
        selector = control.design_target_select
        key = next(key for key in selector.keys if key != "default")
        target = control._design_target_map[key]
        self.shuffle_on()
        self.click(selector.radio_cells[key])
        if not control.design_custom_switch.value:
            self.click(control.design_custom_switch.view)
        self.click(control.glow_style_select.cells["beam"][0])
        expected = control.glow_style_select.value
        self.assert_saved_fixed(expected, target)
        saved = control.settings_store.current()
        for name in ("glow_style", "shortcut_arrival_style"):
            self.assertEqual(saved["crossing"][name], baseline["crossing"][name])
        self.assertEqual(saved.get("shake_animation", "standard"),
                         baseline.get("shake_animation", "standard"))

    def test_shortcut_event_preserves_crossing_and_shake(self):
        control = self.control
        self.click(control.glow_style_select.cells["beam"][0])
        crossing = control.glow_style_select.value
        self.shuffle_on()
        self.click(control.style_for_select.radio_cells["switch"])
        self.click(control.switch_style_select.cells["two_portals"][0])
        shortcut = control.switch_style_select.value
        self.click(control.style_for_select.radio_cells["shake"])
        popup = control.shake_animation.popup
        index = next(index for index, pair in enumerate(control.shake_animation.choices)
                     if pair[0] == "cloud-dust")
        popup.selectItemAtIndex_(index)
        popup.sendAction_to_(popup.action(), popup.target())
        control._flush()
        saved = copy.deepcopy(control.settings_store.current())
        self.assertEqual(saved["crossing"]["glow_style"], crossing)
        self.assertEqual(saved["crossing"]["shortcut_arrival_style"], shortcut)
        self.assertEqual(saved["shake_animation"], "cloud-dust")
        for key in FLAGS:
            self.assertTrue(saved["crossing"][key], key)
        self.click(control.sidebar.rows["app"][1])
        self.click(control.sidebar.rows["design"][1])
        reloaded = control.settings_store._config(saved)
        control._load_shared(settings_store.config_to_raw(reloaded))
        for moment in ("crossing", "switch", "shake"):
            self.click(control.style_for_select.radio_cells[moment])
            self.assertEqual(control.style_for_select.value, moment)
        self.assertEqual(control.glow_style_select.value, crossing)
        self.assertEqual(control.switch_style_select.value, shortcut)
        self.assertEqual(control.shake_animation.value, "cloud-dust")
        self.click(control.style_for_select.radio_cells["crossing"])
        self.click(control.glow_style_select.cells["two_portals"][0])
        self.assert_saved_fixed(control.glow_style_select.value)
        saved = control.settings_store.current()
        self.assertEqual(saved["crossing"]["shortcut_arrival_style"], shortcut)
        self.assertEqual(saved["shake_animation"], "cloud-dust")
        settle(self.window)


class SavedChoiceTests(unittest.TestCase):
    setUpClass = classmethod(library_tests.DesignLibraryTests.setUpClass.__func__)
    setUp = library_tests.DesignLibraryTests.setUp
    tearDown = library_tests.DesignLibraryTests.tearDown
    selected = library_tests.DesignLibraryTests.selected

    def test_saved_apply_and_undo_real_clicks_refresh_the_display(self):
        library_tests.DesignLibraryTests.test_apply_click_fixes_every_shuffle_dimension_and_undo_restores_them(self)
        self.sheet.buttons["Apply"].view.performClick_(None)
        self.sheet.refresh(self.sheet.entry["id"])
        self.assertTrue(self.flow.is_active(self.sheet.entry["preset"]))
        self.assertTrue(self.sheet.buttons["Undo"].view.isEnabled())
        for key in FLAGS:
            self.assertFalse(self.values[key])
        self.assertFalse(self.sheet.window.isVisible())


if __name__ == "__main__":
    unittest.main()
