"""Exercise Qt source menus without starting a receiver or hooks."""

import unittest
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication
import app_config
import kvm_bridge_win as app_module
from core import input_sources, protocol
from core.tests.app_methods import load_methods


class IndependentSourceControls(unittest.TestCase):
    def setUp(self):
        self.application = QApplication.instance() or QApplication([])
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
            ["_input_sources_module", "_refresh_input_sources", "_set_input_sources", "_hide_addresses",
             "_set_shared_pointer_mode"],
            {"Config": app_config.Config, "QWidget": app_module.QWidget,
             "QComboBox": app_module.QComboBox, "QSizePolicy": app_module.QSizePolicy,
             "widgets": app_module.widgets, "theme": app_module.theme, "input_sources": input_sources})
        self.app = cls()
        self.app._config = app_config.default_config()
        self.app._peer_entries = []
        self.app._persist = lambda: True
        self.app.server = SimpleNamespace(input_sources_changed=lambda: None)
        self.module = self.app._input_sources_module(self.app._config)
        self.addCleanup(self.module.deleteLater)

    def test_switch_enables_independent_native_menus_and_keeps_disabled_selections(self):
        app = self.app
        self.assertFalse(app.independent_sources_switch.isChecked())
        self.assertTrue(all(not menu.isEnabled() for menu in app.source_choices.values()))
        app.independent_sources_switch.click()
        self.assertTrue(app._config.independent_sources)
        app.source_choices["pointer"].setCurrentIndex(app.source_choices["pointer"].findData("local"))
        self.assertEqual(app._config.pointer_source, "local")
        app.independent_sources_switch.click()
        self.assertFalse(app._config.independent_sources)
        self.assertEqual(app.source_choices["pointer"].currentData(), "local")
        self.assertEqual(app._config.pointer_source, "local")

    def test_missing_saved_source_stays_selected_and_refresh_does_not_change_policy(self):
        missing = protocol.id_text(bytes(range(16)))
        self.app._config.keyboard_source = missing
        self.app._refresh_input_sources()
        self.assertEqual(self.app.source_choices["keyboard"].currentData(), missing)
        self.app._refresh_input_sources()
        self.assertEqual(self.app._config.keyboard_source, missing)

    def test_failed_save_restores_the_native_controls_as_well_as_the_config(self):
        self.app._persist = lambda: False
        self.app.independent_sources_switch.click()
        self.assertFalse(self.app._config.independent_sources)
        self.assertFalse(self.app.independent_sources_switch.isChecked())
        self.assertTrue(all(not menu.isEnabled() for menu in self.app.source_choices.values()))
