"""Choosing a style by hand ends Shuffle styles, so the pick is the design that plays."""
import unittest

from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window
from core.tests.phone_features import phone_features
from mac_app.tests import test_row_interaction


class StylePickEndsShuffleTests(unittest.TestCase):
    click = test_row_interaction.RowInteractionTests.click
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        kvm_bridge_app.theme.init_fonts()
        cls.features = phone_features()
        cls.features.__enter__()
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)
        cls.window = cls.control.window

    @classmethod
    def tearDownClass(cls):
        cls.control.previews.stop()
        cls.control.appearance_watch.stop()
        cls.control.window.close()
        cls.features.__exit__(None, None, None)

    def test_a_picked_style_turns_shuffle_off_and_is_saved_that_way(self):
        control = self.control
        section = next(section for section in control.design_sections if section.key == "preview")
        self.click(section.row.view)
        self.assertTrue(section.is_open)
        control._shuffle_favourites(None)
        self.assertTrue(control.shuffle_styles_switch.value)
        self.click(control.glow_style_select.cells["beam"][0])
        self.assertFalse(control.shuffle_styles_switch.value)
        del control._apply_settings
        control._flush()
        saved = control.settings_store.save.call_args[0][0]["crossing"]
        for key in ("surprise_style", "surprise_colour", "surprise_size", "surprise_length"):
            self.assertFalse(saved[key], key)
        self.assertEqual(saved["glow_style"], "beam")
        self.assertEqual(control.glow_style_select.value, "beam")


if __name__ == "__main__":
    unittest.main()
