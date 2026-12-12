"""Profile choices in the real Qt tray; run offscreen, without capture or receivers."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app_config
from core import crossing_state, profiles
from core.tests.phone_features import phone_features
from win_app.tests import test_tray_icon as fixture


@unittest.skipIf(fixture.kvm_bridge_win is None, "needs PySide6")
class ProfilesTrayQtTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(phone_features())
        fixture.TrayWindowTest.setUp(self)

    tearDown = fixture.TrayWindowTest.tearDown

    def test_full_menu_order_survives_computer_and_profile_churn(self):
        from core import feature_flags, protocol
        from core.tests import responder_harness as harness

        window = self.window
        settings = app_config.load_settings(self.config)
        settings = crossing_state.set_same_ways(settings, True, platform="pc", now=100)["settings"]
        settings = crossing_state.new_profile(settings, "Sofa", platform="pc", now=101)["settings"]
        for count in (0, 1, 2, 1, 0):
            for shared in (True, False, True):
                with self.subTest(remote_computers=count, same_ways=shared):
                    entries = [harness.entry(peer, name) for peer, name in
                               ((harness.B, "Bee"), (harness.C, "Sea"))][:count]
                    window._peer_entries = entries
                    window._tray_input_live = lambda _ident: True
                    window._refresh_tray_machines()
                    current = crossing_state.set_same_ways(settings, shared, platform="pc", now=102)["settings"]
                    window._refresh_tray_profiles(current)
                    actions = [action for action in window.tray_menu.actions() if action.isVisible()]
                    expected = [window.connection_action, window.status_action, window.audio_status_action, None]
                    expected += [next(a for a in actions if a.text().startswith(label)) for label in
                                 ("Hear the computer you control",)]
                    expected += [None]
                    if count == 1:
                        expected += [window.redirect_action]
                    elif count == 2:
                        expected += [window.send_input_menu.menuAction()]
                    expected += [window.pause_action]
                    if feature_flags.LOCK_ALL_ENABLED:
                        expected += [next(a for a in actions if a.text() == "Lock all computers")]
                    if feature_flags.PRESENTER_LENS_ENABLED:
                        expected += [window.lens_action]
                    expected += [window.profile_menu.menuAction()]
                    expected += [window.input_menu.menuAction(), None, window.open_action,
                                 next(a for a in actions if a.text() == "Open Crossing Map"),
                                 window.computers_menu.menuAction(),
                                 next(a for a in actions if a.text() == "Open Mobile"),
                                 next(a for a in actions if a.text() == "Support"), None, actions[-1]]
                    self.assertEqual([None if a.isSeparator() else a for a in actions], expected)
                    self.assertEqual(actions[-1].text(), "Quit Beamer")
                    self.assertEqual(window.input_menu.actions(), [window.send_action, window.drive_action])
                    support = next(a.menu() for a in actions if a.text() == "Support")
                    self.assertEqual([a.text() for a in support.actions()],
                                     ["Open log folder", "Reload settings from disk", "About Beamer"])
                    self.assertFalse(window.status_action.isEnabled())
                    self.assertTrue(all(protocol.read_id(ident) for ident in window.machine_actions))

    def test_submenu_stays_hidden_when_settings_cannot_be_read(self):
        with patch.object(app_config, "load_settings", side_effect=app_config.SettingsFileError("unreadable")):
            self.window._refresh_tray_profiles()
        self.assertFalse(self.window.profile_menu.menuAction().isVisible())
        self.assertEqual(self.window.profile_menu.actions(), [])
        with patch.object(self.window, "_config", None), patch.object(app_config, "load_settings") as load:
            self.window._refresh_tray_profiles()
        load.assert_not_called()
        self.assertFalse(self.window.profile_menu.menuAction().isVisible())

    def test_submenu_requires_two_profiles_and_switches_with_same_ways_off(self):
        menu = self.window.profile_menu
        self.assertFalse(menu.menuAction().isVisible())
        settings = app_config.load_settings(self.config)
        settings = crossing_state.set_same_ways(settings, False, platform="pc", now=100)["settings"]
        app_config.write_settings(self.config, settings)
        self.window._refresh_tray_profiles(settings)
        self.assertFalse(menu.menuAction().isVisible())
        settings = crossing_state.new_profile(settings, "Sofa", platform="pc", now=101)["settings"]
        app_config.write_settings(self.config, settings)
        self.window._refresh_tray_profiles(settings)
        self.assertTrue(menu.menuAction().isVisible())
        actions = {action.text(): action for action in menu.actions()}
        self.assertEqual(set(actions), {"Desk", "Sofa"})
        self.assertEqual(sum(action.isChecked() for action in actions.values()), 1)
        target = next(item["id"] for item in profiles.profile_list(settings) if item["name"] == "Sofa")
        if settings["crossing_desk"]["active"]["value"] == target:
            target = profiles.DESK_ID
            actions["Desk"].trigger()
        else:
            actions["Sofa"].trigger()
        saved = app_config.load_settings(self.config)
        self.assertEqual(saved["crossing_desk"]["active"]["value"], target)
        self.assertEqual(sum(action.isChecked() for action in menu.actions()), 1)
        saved = crossing_state.set_same_ways(saved, True, platform="pc", now=102)["settings"]
        self.window._refresh_tray_profiles(saved)
        self.assertTrue(menu.menuAction().isVisible())


if __name__ == "__main__":
    unittest.main()
