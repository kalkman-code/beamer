"""Offscreen Qt controls without a receiver or hooks."""

import copy
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtWidgets import QApplication
import app_config
import kvm_bridge_win as app_module
from core import key_routes, media_key_policy, peerlist, protocol
from core.tests.app_methods import load_methods
from core.tests.test_mobile_pairing_config import peer


class KeyRouteControls(unittest.TestCase):
    def setUp(self):
        self.application = QApplication.instance() or QApplication([])
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
            ["_key_routes_module", "_key_route_sources_module", "_refresh_key_routes", "_save_key_routes",
             "_key_route_target_changed", "_key_route_source_changed", "_refresh_key_route_status",
             "_hide_addresses"],
            {"QWidget": app_module.QWidget, "QComboBox": app_module.QComboBox,
             "QSizePolicy": app_module.QSizePolicy, "widgets": app_module.widgets,
             "theme": app_module.theme, "key_routes": key_routes,
             "media_key_policy": app_module.media_key_policy, "peerlist": peerlist,
             "protocol": protocol, "copy": copy, "sys": sys,
             "platform_parts": app_module.platform_parts})
        self.app = cls()
        self.app._config = app_config.default_config()
        self.app.media_policy_choice = app_module.widgets.Choice(
            [(value, value) for value in media_key_policy.POLICIES], 2, self.app._config.media_policy)
        self.addCleanup(self.app.media_policy_choice.view.deleteLater)
        self.app._peer_entries = [peer(3, "windows", 24820), peer(4, "mac", 24820)]
        self.app._shown = lambda title: title
        self.app._persist = lambda: True
        self.changed = []
        self.app.server = SimpleNamespace(key_routes_changed=lambda: self.changed.append("receiver"),
                                          key_route_status=lambda: {})
        self.app.sender = SimpleNamespace(update_config=lambda _cfg: self.changed.append("sender"))
        for module in (self.app._key_routes_module(), self.app._key_route_sources_module()):
            self.addCleanup(module.deleteLater)

    def test_media_preset_and_advanced_destination_save_then_refresh_runtime(self):
        app = self.app
        target = protocol.id_text(bytes([3]) * 16)
        self.assertEqual(app.route_media_target.currentData(), "")
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(app_module.platform_parts, "WAYLAND", False):
            app.route_media_target.setCurrentIndex(app.route_media_target.findData(target))
            self.assertEqual(app._config.key_routes, {key: target for key in key_routes.MEDIA_KEYS})
            self.assertEqual(app._config.media_policy, "send")
            self.assertEqual(app.media_policy_choice.value, "send")
            app.route_custom_target.setCurrentIndex(app.route_custom_target.findData(target))
        self.assertEqual(app._config.key_routes["f8"], target)
        self.assertEqual(self.changed, ["sender", "receiver", "sender", "receiver"])

    def built_on_linux(self, wayland):
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(app_module.platform_parts, "WAYLAND", wayland):
            module = self.app._key_routes_module()
            self.addCleanup(module.deleteLater)
            self.app._refresh_key_routes()
            notes = [label.text() for label in module.findChildren(app_module.QLabel)]
            target = protocol.id_text(bytes([3]) * 16)
            self.app.route_custom_target.setCurrentIndex(self.app.route_custom_target.findData(target))
        return notes, target

    def test_x11_sender_chooses_and_saves_routes(self):
        notes, target = self.built_on_linux(wayland=False)
        self.assertTrue(self.app.route_custom_target.isEnabled())
        self.assertFalse(any("Wayland" in note or "Linux" in note for note in notes), notes)
        self.assertEqual(self.app._config.key_routes.get("f8"), target)

    def test_wayland_sender_keeps_routes_off_and_says_why(self):
        notes, _target = self.built_on_linux(wayland=True)
        self.assertFalse(self.app.route_custom_target.isEnabled())
        self.assertIn("Always sending chosen keys is not available on Wayland. You can allow routed keys"
                      " from another computer below.", notes)
        self.assertNotIn("f8", self.app._config.key_routes)

    def test_receiver_grant_is_explicit_and_preserves_another_source(self):
        app = self.app
        source, other = (protocol.id_text(bytes([number]) * 16) for number in (3, 4))
        self.assertFalse(app.route_media_allow.isEnabled())
        app._config.key_route_sources = {"f8": [other]}
        app.route_source.setCurrentIndex(app.route_source.findData(source))
        app.route_custom_allow.click()
        self.assertEqual(app._config.key_route_sources, {"f8": [other, source]})
        app.route_custom_allow.click()
        self.assertEqual(app._config.key_route_sources, {"f8": [other]})

    def test_failed_save_restores_controls_and_existing_policy(self):
        app = self.app
        source = protocol.id_text(bytes([3]) * 16)
        app.route_source.setCurrentIndex(app.route_source.findData(source))
        app._persist = lambda: False
        app.route_media_allow.click()
        self.assertEqual(app._config.key_route_sources, {})
        self.assertEqual(app._config.media_policy, "local")
        self.assertEqual(app.media_policy_choice.value, "local")
        self.assertFalse(app.route_media_allow.isChecked())
        self.assertEqual(self.changed, [])

    def test_offline_destination_remains_selected_without_writing(self):
        app = self.app
        missing = protocol.id_text(bytes([9]) * 16)
        app._config.key_routes = {"f8": missing}
        app._refresh_key_routes()
        self.assertEqual(app.route_custom_target.currentData(), missing)
        self.assertEqual(self.changed, [])
