"""Native consumers of the older-macOS paths; no windows are shown."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import AppKit
import objc
import kvm_bridge_app
import login_item
import notch_island
import pages
import widgets


class CatalinaFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def test_service_class_missing_at_import_does_not_stop_startup(self):
        spec = importlib.util.spec_from_file_location("login_item_catalina", Path(login_item.__file__))
        module = importlib.util.module_from_spec(spec)
        with patch.object(objc, "lookUpClass", side_effect=objc.nosuchclass_error("SMAppService")):
            spec.loader.exec_module(module)
        self.assertEqual(module.status(), module.UNAVAILABLE)

    def test_sidebar_without_symbols_preserves_navigation_labels(self):
        with patch.object(widgets.macos_compat, "system_symbol", return_value=None), \
                patch.object(widgets.macos_compat, "configure_symbol"):
            sidebar = widgets.Sidebar(pages.PAGES, lambda _key: None,
                                      footer_text="beamerapp.co.uk", on_footer=lambda: None)
        sidebar.set_collapsed(True)
        self.assertFalse(sidebar.collapsed)
        self.assertFalse(sidebar.link_words.isHidden())
        self.assertFalse(sidebar.footer_words.view.isHidden())
        for _name, _row, icon, words, _bar, _dot in sidebar.rows.values():
            self.assertFalse(words.view.isHidden())
            self.assertTrue(icon.isHidden())

    def test_login_setting_explains_unavailable_and_disables_toggle(self):
        window = SimpleNamespace(login_switch=Mock(), login_bundle_path="/Applications/Beamer.app",
                                 login_note=Mock(), login_approval_button=SimpleNamespace(view=Mock()))
        with patch.object(login_item, "SMAppService", None):
            kvm_bridge_app.ControlWindow._show_login_state(window)
        window.login_switch.set_enabled.assert_called_once_with(False)
        window.login_note.set.assert_called_once_with("Start at login is not available on this macOS.")
        window.login_approval_button.view.setHidden_.assert_called_once_with(True)

    def test_old_screen_without_safe_area_is_an_ordinary_screen(self):
        screen = SimpleNamespace(frame=lambda: AppKit.NSMakeRect(0, 0, 1440, 900))
        with patch.object(AppKit, "NSScreen", SimpleNamespace(screens=lambda: [screen])):
            self.assertIsNone(kvm_bridge_app.notch_x_range())
            self.assertEqual(kvm_bridge_app.notch_depth(), 0)
            self.assertIsNone(notch_island.notch_geometry())


if __name__ == "__main__":
    unittest.main()
