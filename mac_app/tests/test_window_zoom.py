import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit

from core import ui_zoom
from settings_store import SettingsStore
from test_window_geometry import offscreen_control_window


class WindowZoomTest(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(self.control.appearance_watch.stop)
        render_store = self.control.settings_store
        self.control.settings_store = SettingsStore(render_store.path)
        self.control.settings_store.save_settings(render_store.current())

    def test_picker_accepts_and_persists_three_hundred_percent(self):
        control = self.control
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.assertIn((3.0, '300%'), control.zoom_select.choices)
        control.zoom_select.value = 3.0
        control.zoom_select._changed(control.zoom_select.popup)
        self.assertEqual(control._ui_zoom, 3.0)
        self.assertEqual(control.settings_store.current()[ui_zoom.SETTING], 3.0)
        content = control.window.contentView()
        self.assertAlmostEqual(content.logical_size().width, content.frame().size.width / 3)
        control._change_zoom(1)
        self.assertEqual(control._ui_zoom, 3.0)
        self.assertFalse(control.window.isVisible())

    def test_zoom_changes_content_coordinates_and_survives_resize(self):
        content = self.control.window.contentView()
        original_frame = self.control.window.frame()
        self.control._change_zoom(1)
        self.assertEqual(self.control._ui_zoom, 1.1)
        self.assertEqual(self.control.settings_store.current()[ui_zoom.SETTING], 1.1)
        self.assertEqual(self.control.window.frame(), original_frame)
        self.assertAlmostEqual(content.logical_size().width, content.frame().size.width / 1.1)
        self.control.window.setContentSize_((1100, 700))
        self.assertAlmostEqual(content.logical_size().width, 1000)
        self.control._change_zoom(0)
        self.assertEqual(content.logical_size().width, content.frame().size.width)
        self.assertEqual(self.control.settings_store.current()[ui_zoom.SETTING], 1)

    def test_command_shortcuts_intercept_before_text_editing(self):
        window = self.control.window
        for key, flags, expected in (
            ("=", AppKit.NSEventModifierFlagCommand, 1.1),
            ("+", AppKit.NSEventModifierFlagCommand | AppKit.NSEventModifierFlagShift, 1.25),
            ("-", AppKit.NSEventModifierFlagCommand, 1.1),
            ("0", AppKit.NSEventModifierFlagCommand, 1),
            ("=", AppKit.NSEventModifierFlagCommand | AppKit.NSEventModifierFlagCapsLock, 1.1),
        ):
            event = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                AppKit.NSEventTypeKeyDown, (0, 0), flags, 0, window.windowNumber(), None,
                key, key, False, 0)
            self.assertTrue(window.performKeyEquivalent_(event))
            self.assertEqual(self.control._ui_zoom, expected)
