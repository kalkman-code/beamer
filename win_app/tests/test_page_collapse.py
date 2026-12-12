"""Every page reopens with its transient disclosures shut, using the offscreen window."""

from unittest import mock
import unittest

import feature_details
import test_settings_ledger as fixture


class PageCollapseTests(unittest.TestCase):
    setUpClass = classmethod(fixture.SettingsLedgerJourneys.setUpClass.__func__)
    tearDownClass = classmethod(fixture.SettingsLedgerJourneys.tearDownClass.__func__)
    setUp = fixture.SettingsLedgerJourneys.setUp
    tearDown = fixture.SettingsLedgerJourneys.tearDown
    settle = fixture.SettingsLedgerJourneys.settle

    def expand(self):
        w = self.window
        current = w.stack.widget(w._page_indexes[w._page])
        for disclosure in current.findChildren(feature_details._Details):
            disclosure.toggle.setChecked(True)
        for ledger in [w.features_page if w._page == "features" else w._page_ledgers.get(w._page)]:
            if ledger is None or not hasattr(ledger, "always_open"):
                continue
            if not ledger.always_open:
                for item, capability in ledger._records:
                    ledger.select(capability.key)
        crossing = w.crossing_page
        crossing.show_advanced_edges(True)
        for button in (crossing.other_ways_button, crossing.ways_help_button,
                       w.profile_archive_toggle):
            button.setChecked(True)
        for library in (w.glow_style_choice, w.switch_style_choice):
            library.list.expandAll()
        self.assertTrue(crossing.showing_advanced_edges)
        if current.isAncestorOf(w.machines) and w.machines.isAncestorOf(w.machines.groups):
            w.machines.groups.show()
        w.sheet.network_help.show()

    def assert_collapsed(self):
        w = self.window
        current = w.stack.widget(w._page_indexes[w._page])
        for disclosure in current.findChildren(feature_details._Details):
            self.assertFalse(disclosure.toggle.isChecked())
        for ledger in [w.features_page if w._page == "features" else w._page_ledgers.get(w._page)]:
            if ledger is None or not hasattr(ledger, "always_open"):
                continue
            if not ledger.always_open:
                self.assertFalse(ledger._sheet_open)
        crossing = w.crossing_page
        for button in (crossing.other_ways_button, crossing.ways_help_button,
                       w.profile_archive_toggle):
            self.assertFalse(button.isChecked())
        for library in (w.glow_style_choice, w.switch_style_choice):
            self.assertTrue(all(not group.isExpanded() for group in library._groups))
        self.assertFalse(crossing.showing_advanced_edges)
        if current.isAncestorOf(w.machines) and w.machines.isAncestorOf(w.machines.groups):
            self.assertTrue(w.machines.groups.isHidden())
        self.assertTrue(w.sheet.network_help.isHidden())

    def test_all_pages_collapse_on_return_and_window_reopen_without_saving(self):
        w = self.window
        before = self.path.read_bytes()
        w._opened_once = True
        for page in w._page_indexes:
            with self.subTest(page=page):
                w._select_page(page)
                self.expand()
                w._select_page("app" if page != "app" else "features")
                w._select_page(page)
                self.assert_collapsed()
                self.expand()
                with mock.patch.object(w, "showNormal"), mock.patch.object(w, "raise_"), \
                        mock.patch.object(w, "activateWindow"):
                    w.show_window()
                self.assertEqual(w._page, page)
                self.assert_collapsed()
                self.expand()
                w.hide()
                w.show()
                self.assert_collapsed()
        self.assertEqual(self.path.read_bytes(), before)

    def test_disclosures_stay_open_during_refresh_on_the_same_page(self):
        self.window._select_page("crossing")
        crossing = self.window.crossing_page
        crossing.other_ways_button.setChecked(True)
        crossing.refresh_states()
        self.assertTrue(crossing.other_ways_button.isChecked())
        self.assertFalse(self.window.crossing_ledger.isHidden())


if __name__ == "__main__":
    unittest.main()
