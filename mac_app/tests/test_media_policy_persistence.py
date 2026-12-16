"""Real offscreen controls and disk settings; no hooks, windows or user settings."""

import tempfile
import unittest
from pathlib import Path

from mac_app.tests.test_window_geometry import offscreen_control_window
from settings_store import SettingsStore, config_to_raw


class MediaPolicyPersistenceTests(unittest.TestCase):
    def assert_shown(self, window, target, receiving):
        for control in (window.route_media_target, window.media_receive):
            self.assertIs(control.view.window(), window.window)
            self.assertTrue(control.view.isDescendantOf_(window.page_bodies["features"]))
            self.assertFalse(control.view.isHiddenOrHasHiddenAncestor())
        menu = window.route_media_target
        self.assertEqual(menu.value, target)
        self.assertEqual(menu.popup.accessibilityValue(), dict(menu.choices)[target])
        self.assertEqual(window.media_receive.view.accessibilityValue(), int(receiving))

    def test_every_media_choice_survives_page_reopen_and_fresh_store(self):
        window = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(window.window.close)
        del window._apply_settings
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = SettingsStore(path)
            window.settings_store = store
            window.controller.cfg = store.save(config_to_raw(window.controller.cfg))
            window._load(config_to_raw(window.controller.cfg))
            from design_offscreen import AppKit, settle
            for target, receiving, policy in (("local", False, "local"), ("follow", False, "send"),
                                               ("follow", True, "follow"), ("local", True, "receive"),
                                               ("local", False, "local")):
                with self.subTest(policy=policy):
                    window._select_page("features")
                    window.feature_ledger.select("media-keys")
                    settle(window.window)
                    menu = window.route_media_target
                    menu.value = target
                    self.assertTrue(AppKit.NSApp.sendAction_to_from_(menu.popup.action(), menu.popup.target(), menu.popup))
                    if window.media_receive.value != receiving:
                        switch = window.media_receive.view
                        mid = switch.convertPoint_toView_((20, 15), switch.superview())
                        self.assertIs(switch.hitTest_(mid), switch)
                        self.assertTrue(switch.accessibilityPerformPress())
                    self.assertEqual(window.controller.cfg.crossing["media_policy"], policy)
                    self.assert_shown(window, target, receiving)
                    fresh = SettingsStore(path)
                    self.assertEqual(fresh.current()["crossing"]["media_policy"], policy)
                    window._select_page("computers")
                    window._load(config_to_raw(fresh.load()))
                    window._select_page("features")
                    window.feature_ledger.select("media-keys")
                    self.assert_shown(window, target, receiving)
                    self.assertFalse(window.window.isVisible())


if __name__ == "__main__":
    unittest.main()
