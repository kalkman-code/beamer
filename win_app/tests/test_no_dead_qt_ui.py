"""Unreachable hidden legacy Qt controls must not remain in the settings window."""

import unittest

from PySide6.QtWidgets import QAbstractButton, QComboBox

import feature_ledger
import test_idle_refresh as fixture


class NoDeadQtUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture.IdleRefreshTest.setUpClass()

    def setUp(self):
        self.fixture = fixture.IdleRefreshTest("test_hidden_window_does_not_poll_or_refresh_widgets")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.addCleanup(self.fixture.tearDown)
        self.window = self.fixture.window

    def test_window_contains_no_unreachable_legacy_controls(self):
        window = self.window
        self.assertFalse(hasattr(window, "page_choice"))
        self.assertFalse(hasattr(window, "_input_legacy"))
        self.assertFalse(hasattr(window.crossing_page, "precision_button"))
        self.assertFalse(hasattr(window._page_ledgers["design"], "legacy_ledger"))
        self.assertEqual(window.findChildren(feature_ledger.CapabilityRegister), [])
        self.assertEqual(window.findChildren(feature_ledger.CapabilityLedgerPage), [])

        precision_buttons = [
            button for button in window.findChildren(QAbstractButton)
            if button.text() == "Precision tools" or button.accessibleName() == "Precision tools"
        ]
        self.assertEqual(precision_buttons, [])

        page_pickers = [
            combo for combo in window.findChildren(QComboBox)
            if combo.accessibleName() == "Settings page"
        ]
        self.assertEqual(page_pickers, [])

    def test_search_and_page_collapse_work_without_deleted_legacy_controls(self):
        window = self.window
        window._select_page("crossing")
        window._collapse_page_sections()
        window._select_page("overview")
        window.settings_filter.set_query("language")
        self.assertTrue(window.settings_filter.matches)
        self.assertIn("\nApp", window.settings_filter.list.item(0).text())
        window.settings_filter.set_query("")


if __name__ == "__main__":
    unittest.main()
