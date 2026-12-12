"""Full-screen input ownership survives retired inline markers and page returns."""
import unittest
from unittest.mock import Mock, patch

import shiboken6

from core import feature_flags
import app_config
import platform_parts
import test_qtport_pages as fixture


class ProtectionTransfers(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    dispose = fixture.QtPortPages.dispose

    def journey(self, enabled):
        self.enterContext(patch.object(feature_flags, 'MODIFIER_CROSSING_ENABLED', enabled))
        fixture.QtPortPages.setUp(self)
        window = self.window
        switch, note = window.hold_switch, window.fullscreen_hold_note
        modifier = window.crossing_modifier_choice
        # Wayland gives no global modifier state or full-screen detection, so the app builds no modifier
        # choice and marks full-screen hold unavailable there; ownership must hold either way.
        self.assertEqual(modifier is not None, enabled and not platform_parts.WAYLAND)
        retained = modifier.view if modifier is not None else None
        for page in ('crossing', 'features', 'app', 'crossing', 'features'):
            window._select_page(page)
            fixture.settle(self.app)  # Includes DeferredDelete before each ownership assertion.
            window.crossing_page.refresh_states()
            for row in window.crossing_page.module_rows:
                self.assertTrue(shiboken6.isValid(row))
                self.assertTrue(row.content_only is None or shiboken6.isValid(row.content_only))
            self.assertIs(window.hold_switch, switch)
            self.assertIs(window.fullscreen_hold_note, note)
            self.assertTrue(window.crossing_page.sections['guard'][0].isAncestorOf(switch))
            self.assertTrue(window.features_page.fullscreen_row.isAncestorOf(note))
            self.assertTrue(window.crossing_page.isAncestorOf(switch))
            self.assertFalse(any(cap.key == 'fullscreen-hold' for _root, cap in window.features_page._records))
            if modifier is not None:
                self.assertIs(modifier.view, retained)
                self.assertTrue(window.crossing_page.isAncestorOf(retained))
                self.assertTrue(window.crossing_page.isAncestorOf(window.crossing_modifier_label))
                self.assertTrue(window.crossing_page.isAncestorOf(window.crossing_modifier_note))
        window._select_page('crossing')
        fixture.settle(self.app)
        self.assertEqual(switch.isVisibleTo(window), not platform_parts.WAYLAND)
        self.assertEqual(note.isVisibleTo(window), not platform_parts.WAYLAND)
        if modifier is not None:
            window._select_page('crossing')
            fixture.settle(self.app)
            if window.sender is None:
                window.sender = Mock()
            # Native action dispatch checks the original callback, without pointer events.
            modifier._buttons['shift'].click()
            fixture.settle(self.app)
            self.assertEqual(modifier.value, 'shift')
            self.assertEqual(window._config.crossing_modifier, 'shift')
            self.assertEqual(app_config.load_config(window.config_path).crossing_modifier, 'shift')
            window._select_page('features')
            window._select_page('crossing')
            fixture.settle(self.app)
            self.assertEqual(modifier.value, 'shift')

    def test_default_disabled_modifier_never_retains_a_deleted_legacy_marker(self):
        self.journey(False)

    def test_enabled_modifier_keeps_its_original_controls_value_and_callback(self):
        self.journey(True)


if __name__ == '__main__':
    unittest.main()
