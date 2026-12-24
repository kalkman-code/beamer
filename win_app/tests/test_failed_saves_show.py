
import json
import unittest
from unittest import mock

import app_config
import test_same_on_both as same
from test_unpaired_status import UnpairedStatusTests as Window
from core import pairing
from core.tests.responder_harness import B, entry


class ComputerSwitchTests(unittest.TestCase):
    setUp = Window.setUp

    def test_a_computer_s_switches_return_to_the_saved_choice(self):
        window = self.window
        alerts = []
        window._on_alert = lambda _title, message: alerts.append(message)
        settings = app_config.load_settings(window.config_path)
        settings["peers"] = [entry(B, "Bee", host_pinned=True, in_use=True)]
        app_config.write_settings(window.config_path, settings)
        window.sender.start = window.hooks.start = lambda *_args: None
        window._after_peers_edit()
        window._refresh_peers()
        row = next(iter(window.machines.rows.values()))
        with mock.patch.object(app_config, "write_settings", side_effect=OSError(28, "No space left on device")):
            for name in ("in_use", "pin_address"):
                switch = getattr(row, name)
                self.assertTrue(switch.isChecked(), name)
                switch.click()
                self.assertTrue(switch.isChecked(), name)
        self.assertEqual(len(alerts), 2)

    def test_a_new_name_for_this_computer_reaches_the_pairing_announcement(self):
        window = self.window
        settings = app_config.load_settings(window.config_path)
        settings["peers"] = [entry(B, "Bee")]
        app_config.write_settings(window.config_path, settings)
        window.sender.start = window.hooks.start = lambda *_args: None
        window._after_peers_edit()
        window._save_own_rename("Study PC")
        self.assertEqual(window._identity()["name"], "Study PC")
        self.assertEqual(pairing.decode(window.pairing._beacon())["name"], "Study PC")


class SettingSwitchTests(same.SameOnBothTest):
    def test_a_setting_that_was_not_saved_is_reported(self):
        window = self.window
        with mock.patch.object(app_config, "write_settings", side_effect=OSError(28, "No space left on device")):
            window.same_checks["design"].click()
            self.app.processEvents()
        self.assertIsNone(json.loads(self.path.read_text()).get("same_on_both") or None)
        self.assertEqual(window.footer_note.text(), "The setting could not be saved. Try again.")


def load_tests(loader, _tests, _pattern):
    return unittest.TestSuite((
        loader.loadTestsFromTestCase(ComputerSwitchTests),
        SettingSwitchTests("test_a_setting_that_was_not_saved_is_reported"),
    ))


if __name__ == "__main__":
    unittest.main()
