import unittest

from core.settings_catalogue import CONTROL_DEFAULTS, CONTROL_INVENTORY
from core.settings_sync import STAMPED_KEYS


class SettingsCatalogueTests(unittest.TestCase):
    def test_sidebar_groups_preserve_feature_order_by_default(self):
        from core.settings_catalogue import sidebar_groups
        keys = ("overview", "crossing", "app", "computers")
        self.assertIs(CONTROL_DEFAULTS["sidebar_by_task"], False)
        self.assertEqual(sidebar_groups(keys, False), ((None, keys),))

    def test_task_groups_filter_optional_pages_and_keep_new_pages_reachable(self):
        from core.settings_catalogue import sidebar_groups
        keys = ("overview", "crossing", "features", "design", "mobile", "transfers",
                "audio", "app-beam", "computers", "readiness", "app")
        self.assertEqual(sidebar_groups(keys, True), (
            ("Set up", ("computers", "mobile", "readiness", "overview")),
            ("Move between computers", ("crossing", "features")),
            ("Share", ("transfers", "audio", "app-beam")),
            ("Look and feel", ("design", "app")),
        ))
        self.assertEqual(sidebar_groups(("audio", "computers", "future"), True), (
            ("Set up", ("computers",)), ("Share", ("audio",)), (None, ("future",))))
        self.assertNotIn("sidebar_by_task", STAMPED_KEYS)

    def test_tray_response_control_has_complete_cross_platform_record(self):
        entry = CONTROL_INVENTORY["tray_response_time"]
        self.assertEqual(entry["page"], {"mac": "app", "windows": "app"})
        self.assertEqual(entry["name"], {
            "mac": "Show response time in menu bar",
            "windows": "Show response time in tray",
        })
        self.assertIs(entry["default"], False)
        self.assertIs(CONTROL_DEFAULTS["tray_response_time"], entry["default"])
        self.assertEqual(entry["persistence"], {
            "mac": "tray_response_time",
            "windows": "tray_response_time",
        })
        self.assertIsNone(entry["same_group"])
        self.assertEqual(entry["supported_difference"],
                         "Native status area: macOS menu bar; Windows system tray.")
        self.assertNotIn("tray_response_time", STAMPED_KEYS)

    def test_inventory_names_are_the_rendered_control_labels(self):
        entry = CONTROL_INVENTORY["tray_response_time"]
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        mac = (root / "mac_app" / "kvm_bridge_app.py").read_text(encoding="utf-8")
        windows = (root / "win_app" / "kvm_bridge_win.py").read_text(encoding="utf-8")
        self.assertIn(f'N_("{entry["name"]["mac"]}")', mac)
        self.assertIn(f'tr("{entry["name"]["windows"]}")', windows)


if __name__ == "__main__":
    unittest.main()
