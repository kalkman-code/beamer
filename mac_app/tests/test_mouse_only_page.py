"""The Keyboard page's mouse-only input choice, without showing the window."""

import unittest
from unittest import mock

from mac_app.tests.test_crossing_page_machines import Page, kvm_bridge_app
from mac_app.settings_store import config_to_raw


class MouseOnlyPageTests(Page):
    def test_load_and_apply_round_trip_through_the_existing_settings_path(self):
        window = self.build([])
        self.addCleanup(window.window.close)
        self.assertEqual(window.input_mode_select.value, "both")
        raw = config_to_raw(window.controller.cfg)
        raw.pop("input_mode")
        raw["mouse_only"] = True
        window._load(raw)
        self.assertEqual(window.input_mode_select.value, "mouse")
        with mock.patch.object(window.controller, "apply_settings"):
            kvm_bridge_app.ControlWindow._apply_settings(window)
        self.assertTrue(window.settings_store.load().mouse_only)
        self.assertEqual(window.settings_store.load().input_mode, "mouse")
        self.assertFalse(window.window.isVisible())


if __name__ == "__main__":
    unittest.main()
