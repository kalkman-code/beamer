"""First-run controls come into view when requested, even when mounted below the fold."""
import unittest

from mac_app.tests.design_offscreen import offscreen_control_window, settle
import pages


class FirstRunRevealTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)
        self.addCleanup(self.control.appearance_watch.stop)
        self.control.window.setFrame_display_(((100000, 100000), (900, 640)), False)

    def test_pair_a_machine_shows_its_sheet(self):
        control = self.control
        control._open_computer_pairing()
        settle(control.window)
        self.assertEqual(control.page, "computers")
        scroll = control.pages["computers"]
        sheet = control.panel.sheet.view
        self.assertFalse(sheet.isHiddenOrHasHiddenAncestor())
        rect = sheet.convertRect_toView_(sheet.bounds(), scroll.documentView())
        visible = scroll.contentView().documentVisibleRect()
        self.assertGreaterEqual(rect.origin.y, visible.origin.y - 1, "the sheet starts above the view")
        self.assertLess(rect.origin.y, visible.origin.y + visible.size.height - 40, "the sheet starts below the fold")

    def test_each_sidebar_page_explains_its_purpose_on_first_visit(self):
        control = self.control
        for key, _title, _symbol, purpose in pages.PAGES:
            with self.subTest(page=key):
                self.assertTrue(control.sidebar.rows[key][1].accessibilityPerformPress())
                settle(control.window)
                def descendants(view):
                    yield view
                    for child in view.subviews():
                        yield from descendants(child)
                if key == "overview":
                    # Overview's heading row shows the Profile and its scope in place of the
                    # generic subtitle, which stays built but hidden.
                    scope = control.overview_page.profile_scope.view
                    self.assertTrue(str(scope.stringValue()))
                    self.assertFalse(scope.isHiddenOrHasHiddenAncestor())
                    self.assertIs(scope.window(), control.window)
                    continue
                if not purpose:
                    title_label = control.page_titles[key].view
                    self.assertFalse(title_label.isHiddenOrHasHiddenAncestor())
                    self.assertIs(title_label.window(), control.window)
                    continue
                label = next(view for view in descendants(control.window.contentView())
                             if hasattr(view, 'stringValue') and str(view.stringValue()) == purpose)
                self.assertEqual(str(label.stringValue()), purpose)
                self.assertFalse(label.isHiddenOrHasHiddenAncestor())


if __name__ == "__main__":
    unittest.main()
