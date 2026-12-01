"""The keyboard toggle on a machine's row (this patch): it points `share_keyboard` at one
machine at a time, saves it, and hands the sender the new config."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication

APP = QApplication.instance() or QApplication([])

from app_config import load_config, migrate
from core import protocol
from core.tests import responder_harness as harness


class ToggleCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "settings.json"
        self.a = protocol.id_text(harness.B)
        self.b = protocol.id_text(harness.C)
        settings = migrate(None, machine_id=protocol.id_text(harness.HERE))
        settings["peers"] = [harness.entry(harness.B, "Desk", platform="windows"),
                             harness.entry(harness.C, "Other", platform="windows")]
        settings["zones"] = []
        from app_config import write_settings
        write_settings(self.path, settings)
        from win_app import kvm_bridge_win
        with mock.patch.object(kvm_bridge_win.WindowsApplication, "_build_tray",
                              lambda window: setattr(window, "tray", mock.Mock())), \
                mock.patch.object(kvm_bridge_win.WindowsApplication, "_refresh_window"):
            self.app = kvm_bridge_win.WindowsApplication(self.path)
        self.app.full_screen_timer.stop()
        self.addCleanup(self.app.server.stop)
        self.sender = mock.Mock()
        self.sender.peers_up.return_value = []
        self.sender.links.caps.return_value = frozenset()
        self.app.sender = self.sender

    def test_on_points_the_keyboard_at_one_machine(self):
        self.app._set_peer_keyboard(self.a, True)
        self.assertEqual(self.app._config.share_keyboard, self.a)
        self.assertEqual(self.sender.update_config.call_args[0][0].share_keyboard, self.a)

    def test_turning_another_on_moves_the_keyboard(self):
        self.app._set_peer_keyboard(self.a, True)
        self.app._set_peer_keyboard(self.b, True)
        self.assertEqual(self.app._config.share_keyboard, self.b)

    def test_off_clears_only_its_own_machine(self):
        self.app._set_peer_keyboard(self.a, True)
        self.app._set_peer_keyboard(self.b, True)
        self.app._set_peer_keyboard(self.a, False)   # a was not the target; b keeps it
        self.assertEqual(self.app._config.share_keyboard, self.b)
        self.app._set_peer_keyboard(self.b, False)
        self.assertEqual(self.app._config.share_keyboard, "")

    def test_the_setting_survives_the_save(self):
        self.app._set_peer_keyboard(self.a, True)
        self.assertEqual(load_config(self.path).share_keyboard, self.a)

    def test_the_pin_is_saved_and_shown(self):
        self.app._set_peer_keyboard_pin(self.a, True)
        self.assertTrue(self.app._config.share_keyboard_pin)
        self.assertEqual(load_config(self.path).share_keyboard_pin, True)
        items = self.app._peer_items(self.app._peer_entries)
        by_id = {entry["id"]: entry for entry, *_ in items}
        self.assertTrue(by_id[self.a].get("keys_pin"))
        self.app._set_peer_keyboard_pin(self.a, False)
        self.assertFalse(self.app._config.share_keyboard_pin)

    def test_the_row_shows_whether_it_is_the_target(self):
        self.app._set_peer_keyboard(self.a, True)
        items = self.app._peer_items(self.app._peer_entries)
        by_id = {entry["id"]: entry for entry, *_ in items}
        self.assertTrue(by_id[self.a].get("keys_lane"))
        self.assertFalse(by_id[self.b].get("keys_lane"))


if __name__ == "__main__":
    unittest.main()
