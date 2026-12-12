import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "win_app"))

from core.settings_catalogue import CONTROL_DEFAULTS, PAGE_TITLES
from mac_app import crossing as mac_crossing
from mac_app import pages as mac_pages
from win_app import pages_win
from phone_features_fixture import phone_features


class SettingsPageParityTests(unittest.TestCase):
    def test_desktop_page_order_and_titles_match(self):
        for enabled in (False, True):
            with self.subTest(phones=enabled), phone_features(enabled):
                expected = ("overview", "crossing", "features", "design",
                            *(("mobile",) if enabled else ()), "transfers",
                            "audio", "computers", "readiness", "app")
                titles = dict(PAGE_TITLES, computers="Computers")
                for renderer, pages in (("Qt", pages_win.PAGES), ("Mac", mac_pages.PAGES)):
                    with self.subTest(renderer=renderer):
                        self.assertEqual(tuple(key for key, *_ in pages), expected)
                        self.assertEqual(tuple(title for _, title, *_ in pages),
                                         tuple(titles[key] for key in expected))

    def test_settings_defaults_match_on_mac_and_windows(self):
        windows_config = (ROOT / "win_app" / "app_config.py").read_text(encoding="utf-8")
        self.assertEqual(mac_crossing.DEFAULT_CROSSING["resistance_px"],
                         CONTROL_DEFAULTS["resistance_px"])
        self.assertEqual(mac_crossing.DEFAULT_CROSSING["hold_full_screen"],
                         CONTROL_DEFAULTS["hold_full_screen"])
        for key in ("effect_length", "effect_size", "effect_pace", "effect_size_fraction"):
            with self.subTest(setting=key):
                self.assertEqual(mac_crossing.DEFAULT_CROSSING[key], CONTROL_DEFAULTS[key])
        for key in CONTROL_DEFAULTS:
            with self.subTest(windows_setting=key):
                self.assertIn(f'CONTROL_DEFAULTS["{key}"]', windows_config)


if __name__ == "__main__":
    unittest.main()
