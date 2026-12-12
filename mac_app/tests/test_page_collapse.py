"""Page returns and menu/Dock reopens close transient disclosures without ordering a window."""

import copy
import unittest
from unittest import mock

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
import feature_details


def descendants(view):
    yield view
    for child in view.subviews():
        yield from descendants(child)


class PageCollapseTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(cleanup=self.addCleanup)
        w = self.control
        w._select_page = lambda key: type(w)._select_page(w, key)
        self.real_window = w.window

        class Unshown:
            def __getattr__(_self, name):
                return getattr(self.real_window, name)

            def makeKeyAndOrderFront_(_self, sender):
                pass

        self.enterContext(mock.patch.object(w, "window", Unshown()))
        self.enterContext(mock.patch.object(AppKit, "NSApp", mock.Mock()))
        w.opened = True

    def tearDown(self):
        self.real_window.close()

    def disclosures(self):
        for root in [*self.control.pages.values(), self.control.panel.sheet.view]:
            for view in descendants(root):
                if isinstance(view, feature_details._DisclosureStack):
                    yield view

    def sections(self):
        w = self.control
        yield from w.design_sections
        for sections in w.page_sections.values():
            yield from sections
        for ledger in w.capability_ledgers.values():
            yield from ledger.sections.values()

    def folds(self):
        # Grouped panels have no fold of their own; only a section that can open and close counts.
        for section in self.sections():
            if not getattr(section, "always_open", False) and hasattr(section, "is_open"):
                yield section

    def grouped_rows(self, page=None):
        w = self.control
        for key, rows in w.grouped_disclosures.items():
            if page in (None, key):
                yield from rows
        if page in (None, "readiness"):
            yield from w.readiness_disclosures

    def expand(self):
        w = self.control
        for section in self.folds():
            section.set_open(True)
        for row in self.grouped_rows():
            row.set_open(True)
        for disclosure in self.disclosures():
            if not disclosure.refresh_disclosure() and disclosure.feature_body.isHidden():
                disclosure.feature_button.view.accessibilityPerformPress()
        w.crossing_page.show_advanced_edges(True)
        if not getattr(w, "_other_ways_open", False):
            w.crossing_page.toggle_other_ways()
        w.earlier_host.setHidden_(False)
        w.panel.network_help.view.setHidden_(False)
        w.panel.directions_open.add("synthetic")

    def assert_collapsed(self, page):
        w = self.control
        for section in self.folds():
            if section.view.isDescendantOf_(w.pages[page]):
                self.assertFalse(section.is_open)
        for row in self.grouped_rows(page):
            self.assertFalse(row.is_open)
        # Pages are built and closed one at a time: the page arrived at, and the pairing sheet,
        # must be closed; a page not shown closes when it is next arrived at.
        for disclosure in self.disclosures():
            if not (disclosure.isDescendantOf_(w.pages[page])
                    or disclosure.isDescendantOf_(w.panel.sheet.view)):
                continue
            if not disclosure.refresh_disclosure():
                self.assertTrue(disclosure.feature_body.isHidden())
        self.assertFalse(w.crossing_page.showing_advanced_edges)
        self.assertFalse(getattr(w, "_other_ways_open", False))
        self.assertTrue(w.earlier_host.isHidden())
        self.assertTrue(w.panel.network_help.view.isHidden())
        self.assertEqual(w.panel.directions_open, set())
        self.assertFalse(self.real_window.isVisible())

    def test_all_pages_collapse_on_return_and_window_reopen_without_saving(self):
        w = self.control
        before = copy.deepcopy(w.settings_store.current())
        for page in w.pages:
            with self.subTest(page=page):
                w._select_page(page)
                self.expand()
                w._select_page("app" if page != "app" else "features")
                w._select_page(page)
                self.assert_collapsed(page)
                self.expand()
                w.show()
                self.assertEqual(w.page, page)
                self.assert_collapsed(page)
        self.assertEqual(w.settings_store.current(), before)

    def test_fold_out_stays_open_during_refresh_on_the_same_page(self):
        w = self.control
        w._select_page("crossing")
        w.crossing_page.toggle_other_ways()
        w.crossing_page.refresh()
        self.assertTrue(w._other_ways_open)


if __name__ == "__main__":
    unittest.main()
