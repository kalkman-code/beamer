import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import app_config
from core import clipboard, settings_sync


class ClipboardPrivacySettingsTests(unittest.TestCase):
    def test_defaults_are_private_local_choices_and_round_trip(self):
        first = app_config.default_config()
        second = app_config.default_config()
        self.assertTrue(first.clipboard_send_enabled)
        self.assertTrue(first.clipboard_receive_enabled)
        self.assertEqual(first.clipboard_excluded_apps, list(clipboard.DEFAULT_EXCLUSIONS))
        first.clipboard_excluded_apps.clear()
        self.assertTrue(second.clipboard_excluded_apps)
        chosen = replace(second, clipboard_send_enabled=False, clipboard_receive_enabled=False,
                         clipboard_excluded_apps=["Private App"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            app_config.save_config(path, chosen)
            loaded = app_config.load_config(path, unpaired_ok=True)
            self.assertFalse(loaded.clipboard_send_enabled)
            self.assertFalse(loaded.clipboard_receive_enabled)
            self.assertEqual(loaded.clipboard_excluded_apps, ["Private App"])

    def test_invalid_privacy_is_refused_before_writing(self):
        for changes in ({"clipboard_send_enabled": "yes"}, {"clipboard_receive_enabled": 0},
                        {"clipboard_excluded_apps": "secret.exe"}, {"clipboard_excluded_apps": ["bad\x00app"]},
                        {"clipboard_excluded_apps": [""]}):
            with self.subTest(changes=changes), self.assertRaises(app_config.ConfigError):
                app_config.validate_config(replace(app_config.default_config(), **changes))

    def test_same_on_all_machines_never_copies_privacy(self):
        cfg = app_config.default_config()
        shared = settings_sync.pc_values(cfg)
        self.assertFalse(any("clipboard" in key for key in shared))
        settings_sync.apply_pc(cfg, shared)
        self.assertTrue(cfg.clipboard_send_enabled)
        self.assertTrue(cfg.clipboard_receive_enabled)
        self.assertEqual(cfg.clipboard_excluded_apps, list(clipboard.DEFAULT_EXCLUSIONS))


if __name__ == "__main__":
    unittest.main()
