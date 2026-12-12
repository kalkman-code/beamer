"""Native source controls in an unopened synthetic settings window."""

import unittest

from mac_app.tests.design_offscreen import offscreen_control_window, settle
from core import protocol


class IndependentSourceControls(unittest.TestCase):
    def test_defaults_are_off_and_loaded_source_survives_unavailable_peer(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        self.assertFalse(window.independent_sources_switch.value)
        self.assertTrue(all(not menu.popup.isEnabled() for menu in window.source_choices.values()))
        missing = protocol.id_text(bytes(range(16)))
        raw = dict(independent_sources=True, keyboard_source=missing, pointer_source="local")
        window.independent_sources_switch.value = True
        window._refresh_input_sources(raw)
        self.assertEqual(window.source_choices["keyboard"].value, missing)
        self.assertEqual(window.source_choices["pointer"].value, "local")
        self.assertTrue(all(menu.popup.isEnabled() for menu in window.source_choices.values()))
        window.independent_sources_switch.value = False
        window._input_sources_changed()
        self.assertEqual(window.source_choices["keyboard"].value, missing)
        self.assertTrue(all(not menu.popup.isEnabled() for menu in window.source_choices.values()))

    def test_keyboard_source_menus_fit_narrow_and_wide_settings_columns(self):
        control = offscreen_control_window(cleanup=self.addCleanup)
        control._select_page("features")
        control.capability_ledgers["features"].select("input-sources")
        for width in (640, 900, 1440):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            for menu in control.source_choices.values():
                parent = menu.view.superview()
                rect = menu.view.convertRect_toView_(menu.view.bounds(), parent)
                self.assertGreaterEqual(rect.origin.x, -1)
                self.assertLessEqual(rect.origin.x + rect.size.width, parent.bounds().size.width + 1)
                self.assertFalse(menu.popup.isHiddenOrHasHiddenAncestor())
                self.assertGreater(menu.popup.bounds().size.height, 0)
            self.assertFalse(control.window.isVisible())
