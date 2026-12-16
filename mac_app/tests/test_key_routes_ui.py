"""Unopened synthetic controls without input capture or injection."""

import copy
import unittest

from mac_app.tests.design_offscreen import offscreen_control_window, settle
from core import key_routes, protocol
from core.tests.test_mobile_pairing_config import peer


class KeyRouteControls(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(cleanup=self.addCleanup)
        self.control.settings_store._cache["peers"] = [peer(3, "windows", 24820), peer(4, "mac", 24820)]
        self.control._refresh_key_routes()
        self.saved = []
        self.control._save_key_routes = lambda **values: self.saved.append(copy.deepcopy(values))

    def test_defaults_are_local_and_media_preset_selects_all_media_keys(self):
        control = self.control
        self.assertEqual(control.route_media_target.value, "local")
        self.assertFalse(control.media_receive.value)
        self.assertEqual([key for key, _ in control.route_media_target.choices],
                         ["local", "follow", *control._media_peers])
        self.assertFalse(control.route_media_allow.enabled)
        target = protocol.id_text(bytes([3]) * 16)
        control.route_media_target.value = target
        control._key_route_target_changed("media")
        self.assertEqual(self.saved[-1], {"routes": {key: target for key in key_routes.MEDIA_KEYS},
                                         "media_direction": "send", "media_policy": None})

    def test_explicit_source_grant_keeps_other_sources_and_can_be_revoked(self):
        control = self.control
        source, other = (protocol.id_text(bytes([number]) * 16) for number in (3, 4))
        control.controller.cfg.key_route_sources = {"f8": [other]}
        control.route_source.value = source
        control._refresh_key_routes()
        self.assertTrue(control.route_custom_allow.enabled)
        control.route_custom_allow.value = True
        control._key_route_source_changed("custom")
        self.assertEqual(self.saved[-1], {"sources": {"f8": [other, source]}, "media_direction": None})
        control.controller.cfg.key_route_sources = self.saved[-1]["sources"]
        control.route_custom_allow.value = False
        control._key_route_source_changed("custom")
        self.assertEqual(self.saved[-1], {"sources": {"f8": [other]}, "media_direction": None})

    def test_missing_destination_is_kept_and_controls_fit_supported_widths(self):
        control = self.control
        missing = protocol.id_text(bytes([9]) * 16)
        control.controller.cfg.key_routes = {"f8": missing}
        control._refresh_key_routes()
        self.assertEqual(control.route_custom_target.value, missing)
        control._select_page("features")
        control.feature_ledger.select("key-routes")
        for width in (640, 900, 1440):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            for menu in (control.route_media_target, control.route_key, control.route_custom_target,
                         control.route_source, control.route_receive_key):
                parent = menu.view.superview()
                rect = menu.view.convertRect_toView_(menu.view.bounds(), parent)
                self.assertGreaterEqual(rect.origin.x, -1)
                self.assertLessEqual(rect.origin.x + rect.size.width, parent.bounds().size.width + 1)
            self.assertFalse(control.window.isVisible())
