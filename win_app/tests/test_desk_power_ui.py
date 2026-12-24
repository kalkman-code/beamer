import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))
from PySide6.QtWidgets import QApplication
from core import desk_power, feature_flags, protocol
import app_config
import machines_win


class PowerGrantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        patch = mock.patch.multiple(feature_flags, LOCK_ALL_ENABLED=True, PEER_AWAKE_ENABLED=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "settings.json"
        app_config.save_config(self.path, app_config.default_config())
        settings = app_config.load_settings(self.path)
        self.peer = {"id": protocol.id_text(b"p" * 16), "token": protocol.id_text(b"s" * 32),
                     "platform": "macos", "port": 24820, "host": "192.0.2.20", "name": "Studio",
                     "send": True, "allow_drive": True, "label": "Desk"}
        settings["peers"] = [self.peer]
        app_config.write_settings(self.path, settings)

    def test_grants_survive_real_atomic_settings_reload(self):
        app_config.set_peer_desk_power(self.path, self.peer["token"], "allow_lock", True)
        app_config.set_peer_desk_power(self.path, self.peer["token"], "keep_awake", True)
        restored = app_config.load_settings(self.path)
        self.assertEqual(restored["peers"][0]["desk_power"], {"allow_lock": True, "lock_with_desk": False,
                            "allow_awake": False, "keep_awake": True})
        self.assertEqual(restored["peers"][0]["label"], "Desk")

    def test_failed_update_preserves_file(self):
        before = self.path.read_bytes()
        with self.assertRaises(app_config.ConfigError):
            app_config.set_peer_desk_power(self.path, self.peer["token"], "allow_lock", 1)
        self.assertEqual(self.path.read_bytes(), before)

    def row(self, peer=None):
        def save(token, key, value):
            app_config.set_peer_desk_power(self.path, token, key, value)
        noop = lambda *args: None
        row = machines_win.PeerRow(self.peer["token"], noop, noop, noop, noop, noop, on_desk_power=save)
        self.addCleanup(row.deleteLater)
        state = types.SimpleNamespace(tone="signal", word="Connected", detail="", led="signal", blink=False)
        row.refresh(peer or self.peer, "Studio", state, "")
        return row

    def test_a_pair_made_by_a_group_has_no_power_switches_to_turn_on(self):
        granted = dict(self.peer, desk_power={"allow_lock": True})
        for extra, usable in (({"group_id": "g"}, False), ({"group_id": "g", "group_existing": True}, True), ({}, True)):
            with self.subTest(extra=extra):
                row = self.row(dict(granted, **extra))
                for switch in row.power_switches.values():
                    self.assertEqual(usable, switch.isEnabled())
                self.assertEqual(usable, row.power_switches["allow_lock"].isChecked())
        row.refresh(granted, "Studio", types.SimpleNamespace(
            tone="signal", word="Connected", detail="", led="signal", blink=False), "")
        self.assertTrue(row.power_switches["allow_lock"].isEnabled())

    def test_real_qt_switch_callback_persists_grant(self):
        row = self.row()
        switch = row.power_switches["allow_lock"]
        self.assertFalse(switch.isChecked())
        switch.setChecked(True)
        self.assertTrue(app_config.load_settings(self.path)["peers"][0]["desk_power"]["allow_lock"])
        self.assertEqual(switch.accessibleName(), "Studio: Allow it to lock this computer")

    def test_phone_hides_controls_and_refresh_does_not_write(self):
        before = self.path.read_bytes()
        row = self.row({**self.peer, "platform": "android", "port": 0})
        self.assertTrue(row.power_group.isHidden())
        self.assertEqual(self.path.read_bytes(), before)

    def test_each_flag_hides_only_its_two_controls(self):
        with mock.patch.object(feature_flags, "LOCK_ALL_ENABLED", False):
            row = self.row()
        self.assertNotIn("allow_lock", row.power_switches)
        self.assertEqual(set(row.power_switches), {"allow_awake", "keep_awake"})

    def test_flags_off_do_not_create_power_controls(self):
        with mock.patch.multiple(feature_flags, LOCK_ALL_ENABLED=False, PEER_AWAKE_ENABLED=False):
            row = self.row()
        self.assertFalse(row.power_switches)
        self.assertTrue(row.power_group.isHidden())

    def test_rejected_callback_restores_saved_switch(self):
        row = self.row()
        row._on_desk_power = lambda *args: False
        row.power_switches["allow_lock"].setChecked(True)
        self.assertFalse(row.power_switches["allow_lock"].isChecked())


if __name__ == "__main__":
    unittest.main()
