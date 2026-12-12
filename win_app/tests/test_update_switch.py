"""The update check honours the switch even when settings could not be read."""

import unittest
from dataclasses import replace

import app_config
import kvm_bridge_win as kvm


class UpdateSwitchTests(unittest.TestCase):
    def test_unreadable_settings_do_not_turn_the_check_on(self):
        self.assertFalse(kvm.update_checks_enabled(None))

    def test_the_saved_switch_decides(self):
        config = app_config.Config(host="", port=0, auth_token="")
        self.assertTrue(kvm.update_checks_enabled(replace(config, check_updates=True)))
        self.assertFalse(kvm.update_checks_enabled(replace(config, check_updates=False)))


if __name__ == "__main__":
    unittest.main()
