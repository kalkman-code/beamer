"""Top-level Design page routing regressions."""

import unittest
from pathlib import Path

import pages
from core.tests.phone_features import phone_features


class DesignPageRoutingTests(unittest.TestCase):
    def test_design_stays_after_features_with_or_without_mobile(self):
        for enabled in (False, True):
            with self.subTest(phones=enabled), phone_features(enabled):
                self.assertEqual(pages.KEYS[pages.KEYS.index("features") + 1], "design")
                self.assertEqual(pages.KEYS[pages.KEYS.index("design") + 1],
                                 "mobile" if enabled else "transfers")

    def test_mac_production_code_has_no_legacy_chooser_or_outline_catalogue(self):
        source_root = Path(__file__).resolve().parents[1]
        legacy_name = "Effect" + "Chooser"
        outline_name = "NS" + "OutlineView"
        text = "\n".join(path.read_text() for path in source_root.glob("*.py"))
        self.assertNotIn(legacy_name, text)
        self.assertNotIn(outline_name, text)
