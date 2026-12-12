"""The Crossing page keeps the Emergency return shortcut visible through clicks, recording,
cancellation and return to the page."""

import unittest

import AppKit

import config

from tools.onerow_mac_inventory import offscreen_control_window, settle
from mac_app.tests.test_uibuild import click


def descendants(view):
    yield view
    for child in view.subviews():
        yield from descendants(child)


class EmergencyReturnRowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)
        cls.window = cls.control.window
        store = cls.control.settings_store

        def save(raw):
            # The fixture's store is a mock; keep what was written so a page return reads it back.
            store._cache["crossing"] = dict(store._cache.get("crossing", {}), **raw["crossing"])
            return config.parse_config(raw)
        store.save.side_effect = save
        # The geometry fixture stubs the write; this test needs the real one.
        cls.control._apply_settings = lambda: type(cls.control)._apply_settings(cls.control)

    @classmethod
    def tearDownClass(cls):
        cls.control.home_chord.cancel()
        cls.control.previews.stop()
        cls.control.tile_hover.stop()
        cls.control.appearance_watch.stop()
        cls.window.close()

    def open_crossing(self):
        control = self.control
        control._select_page("crossing")
        control.crossing_page.show_extras(False)
        settle(self.window)

    def assert_shown(self):
        control = self.control
        recorder = control.home_chord.view
        module = control.home_shortcut_module.view
        self.assertTrue(recorder.isDescendantOf_(control.crossing_page.sections["back"].view))
        self.assertFalse(module.isHiddenOrHasHiddenAncestor())
        self.assertFalse(recorder.isHiddenOrHasHiddenAncestor())
        self.assertGreater(recorder.bounds().size.width, 20)
        self.assertGreater(recorder.bounds().size.height, 20)
        heading = next(view for view in descendants(module)
                       if isinstance(view, AppKit.NSTextField)
                       and view.stringValue() == "Emergency return shortcut")
        self.assertFalse(heading.isHiddenOrHasHiddenAncestor())
        # Attached to this window and actually drawn, not clipped away by a collapsed ancestor.
        for view in (recorder, heading):
            self.assertIs(view.window(), self.window)
            view.scrollRectToVisible_(view.bounds())
            settle(self.window)
            visible = view.visibleRect()
            self.assertGreater(visible.size.width, 10)
            self.assertGreater(visible.size.height, 10)

    def key_down(self, characters, key_code, flags):
        return AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
            AppKit.NSEventTypeKeyDown, (0, 0), flags, 0, self.window.windowNumber(), None,
            characters, characters, False, key_code)

    def test_click_record_cancel_and_return_keep_the_setting_on_screen(self):
        control = self.control
        recorder = control.home_chord
        self.open_crossing()
        self.assert_shown()
        start = recorder.value

        click(self.window, recorder.view)
        self.assertIsNotNone(recorder.monitor)
        self.assertTrue(control.controller.jump_recording)
        self.assert_shown()
        self.assertEqual(recorder.key.view.stringValue(), recorder.recording_title)

        click(self.window, recorder.view)
        self.assertIsNone(recorder.monitor)
        self.assertEqual(recorder.value, start)
        self.assert_shown()

        click(self.window, recorder.view)
        flags = (AppKit.NSEventModifierFlagControl | AppKit.NSEventModifierFlagOption
                 | AppKit.NSEventModifierFlagShift)
        self.assertIsNone(recorder._recorded(self.key_down("j", 38, flags)))
        self.assertIsNone(recorder.monitor)
        self.assertEqual(recorder.value, "ctrl+alt+shift+j")
        self.assertEqual(control.controller.cfg.crossing["home_chord"], "ctrl+alt+shift+j")
        control._flush()
        settle(self.window)
        self.assertEqual(control.settings_store.current()["crossing"]["home_chord"], "ctrl+alt+shift+j")
        self.assert_shown()

        for leave in ("features", "app", "crossing"):
            with self.subTest(left_for=leave):
                control._select_page(leave)
                self.open_crossing()
                control._reflect()
                settle(self.window)
                self.assert_shown()
                self.assertEqual(recorder.value, "ctrl+alt+shift+j")

        control.crossing_page.show_extras(True)
        settle(self.window)
        control.crossing_page.show_extras(False)
        settle(self.window)
        self.assert_shown()

        click(self.window, recorder.view)
        control._select_page("features")
        self.assertIsNone(recorder.monitor, "leaving the page disarms the recorder")
        self.open_crossing()
        self.assert_shown()
        self.assertEqual(recorder.value, "ctrl+alt+shift+j")


if __name__ == "__main__":
    unittest.main()
