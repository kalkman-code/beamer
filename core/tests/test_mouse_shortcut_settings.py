"""Local hardware choices survive saving and never join a shared-settings envelope."""

import copy
from pathlib import Path
import tempfile
import unittest

from core import settings_sync
from core.tests.settings_behaviour import mac_adapter, fixture, IDS


class MouseShortcutSettings(unittest.TestCase):
    def test_mac_defaults_round_trip_and_invalid_values_are_rejected(self):
        config, to_raw = mac_adapter()
        raw = {"host": "", "port": 24800, "auth_token": ""}
        self.assertFalse(config.parse_config(raw).mouse_back_home)
        self.assertFalse(config.parse_config(raw).mouse_forward_cycle)
        for back, forward in ((True, False), (False, True), (True, True)):
            cfg = config.parse_config(dict(raw, mouse_back_home=back, mouse_forward_cycle=forward))
            loaded = config.parse_config(to_raw(cfg))
            self.assertEqual((loaded.mouse_back_home, loaded.mouse_forward_cycle), (back, forward))
            self.assertNotIn("mouse_back_home", settings_sync.mac_values(to_raw(cfg)))
            self.assertNotIn("mouse_forward_cycle", settings_sync.mac_values(to_raw(cfg)))
        for key in ("mouse_back_home", "mouse_forward_cycle"):
            for value in (1, "false", None, []):
                with self.assertRaises(config.ConfigError):
                    config.parse_config(dict(raw, **{key: value}))

    def test_pc_save_reload_and_shared_updates_keep_local_choice(self):
        app = fixture("win", IDS[1])
        import app_config
        cfg = app.cfg()
        self.assertFalse(cfg.mouse_back_home)
        self.assertFalse(cfg.mouse_forward_cycle)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            cfg.mouse_back_home, cfg.mouse_forward_cycle = True, False
            app_config.save_config(path, cfg)
            loaded = app_config.load_config(path, unpaired_ok=True)
            self.assertEqual((loaded.mouse_back_home, loaded.mouse_forward_cycle), (True, False))
            self.assertNotIn("mouse_back_home", settings_sync.pc_values(loaded))
            self.assertNotIn("mouse_forward_cycle", settings_sync.pc_values(loaded))
            settings_sync.apply_pc(loaded, {"mouse_back_home": False, "mouse_forward_cycle": True,
                                           "shortcut_goes_to": "ticked"})
            app_config.save_config(path, loaded)
            loaded = app_config.load_config(path, unpaired_ok=True)
            self.assertEqual((loaded.mouse_back_home, loaded.mouse_forward_cycle), (True, False))
            for key in ("mouse_back_home", "mouse_forward_cycle"):
                broken = copy.deepcopy(loaded)
                setattr(broken, key, "false")
                with self.assertRaises(app_config.ConfigError):
                    app_config.save_config(path, broken)
                self.assertTrue(app_config.load_config(path, unpaired_ok=True).mouse_back_home)


if __name__ == "__main__":
    unittest.main()
