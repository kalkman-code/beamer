from types import SimpleNamespace
import unittest
from unittest import mock

from PySide6.QtWidgets import QApplication
import app_config
import kvm_bridge_win
from core import feature_flags


class ModifierCrossingControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def host(self):
        config = app_config.default_config()
        host = SimpleNamespace(_config=config, _set_hold_full_screen=lambda *_: None,
                               _set_hide_idle_pointer=lambda *_: None,
                               _set_crossing_modifier=mock.Mock())
        return host

    def test_hidden_by_default_and_unavailable_on_wayland(self):
        for flag, wayland in ((False, False), (True, True)):
            with self.subTest(flag=flag, wayland=wayland), \
                    mock.patch.object(feature_flags, "MODIFIER_CROSSING_ENABLED", flag), \
                    mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", wayland):
                host = self.host()
                kvm_bridge_win.WindowsApplication._pointer_feature_modules(host, host._config)
                self.assertIsNone(host.crossing_modifier_choice)

    def test_selection_callback_and_refresh_are_distinct(self):
        with mock.patch.object(feature_flags, "MODIFIER_CROSSING_ENABLED", True), \
                mock.patch.object(kvm_bridge_win.platform_parts, "WAYLAND", False):
            host = self.host()
            kvm_bridge_win.WindowsApplication._pointer_feature_modules(host, host._config)
        choice = host.crossing_modifier_choice
        choice._buttons["shift"].click()
        host._set_crossing_modifier.assert_called_once_with("shift")
        choice.set_value("alt")
        host._set_crossing_modifier.assert_called_once()
        self.assertFalse(choice.view.isVisible())

    def test_setting_updates_sender_and_persists(self):
        host = SimpleNamespace(_config=app_config.default_config(), _persist=mock.Mock(), sender=mock.Mock())
        kvm_bridge_win.WindowsApplication._set_crossing_modifier(host, "shift")
        self.assertEqual(host._config.crossing_modifier, "shift")
        host._persist.assert_called_once_with()
        host.sender.update_config.assert_called_once_with(host._config)
