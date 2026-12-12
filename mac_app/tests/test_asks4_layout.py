"""Regression for collapsed responsive bodies spinning AppKit's native layout cycle."""
import copy
import unittest
import grouped_remaining_pages
import widgets

from mac_app.tests.test_window_geometry import offscreen_control_window
from mac_app.tests.design_offscreen import settle


class CollapsedLayoutTests(unittest.TestCase):
    def setUp(self):
        self.control = offscreen_control_window(computers=5, cleanup=self.addCleanup)
        self.addCleanup(self.control.window.close)
        self.addCleanup(self.control.previews.stop)

    def open_page(self, page):
        self.assertTrue(self.control.sidebar.rows[page][1].accessibilityPerformPress())
        settle(self.control.window)

    def sections(self, page):
        ledger = self.control.capability_ledgers.get(page)
        if ledger is not None:
            return tuple(ledger.sections.values())
        if page == 'design':
            return tuple(self.control.design_sections)
        return tuple(self.control.page_sections.get(page, ()))

    def test_resize_then_open_and_reopen_all_settings_sections(self):
        before = copy.deepcopy(self.control.settings_store.current())
        for width in (640, 1400):
            self.control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for page in ('crossing', 'features', 'design', 'transfers',
                         'computers', 'readiness', 'app'):
                self.open_page(page)
                print('page', width, page, flush=True)
                for section in self.sections(page):
                    if section.view.isHidden():
                        continue
                    with self.subTest(width=width, page=page, title=section.row.title.text):
                        owner = section.content.superview()
                        # Features sections are roots mounted inside Grouped panels, so they
                        # stay on screen instead of opening and closing like ledger bodies.
                        if isinstance(section, grouped_remaining_pages._Section) or page == 'features':
                            self.assertFalse(section.content.isHiddenOrHasHiddenAncestor())
                            self.assertGreater(section.content.bounds().size.width, 0)
                            self.assert_visible_grids(section.content)
                            section.collapse()
                            self.open_page('app' if page != 'app' else 'features')
                            self.open_page(page)
                            self.assertFalse(section.content.isHiddenOrHasHiddenAncestor())
                            self.assertEqual(section.content.superview(), owner)
                            continue
                        inline = section.inline_control
                        if inline is not None:
                            self.assertFalse(section.row.view.accessibilityPerformPress())
                            self.assertFalse(section.is_open)
                            self.assertTrue(inline.isDescendantOf_(section.row.view))
                            self.assertFalse(inline.isHiddenOrHasHiddenAncestor())
                            section.collapse()
                            self.open_page('app' if page != 'app' else 'features')
                            self.open_page(page)
                            self.assertEqual(section.inline_control, inline)
                            self.assertFalse(inline.isHiddenOrHasHiddenAncestor())
                            self.assertEqual(section.content.superview(), owner)
                            continue
                        if getattr(section, 'always_open', False):
                            self.assertTrue(section.is_open)
                            self.assertGreater(section.body.bounds().size.width, 0)
                            self.assertFalse(section.row.view.accessibilityPerformPress())
                            self.assert_visible_grids(section.body)
                            section.collapse()
                            self.assertTrue(section.is_open)
                            self.open_page('app' if page != 'app' else 'features')
                            self.open_page(page)
                            self.assertTrue(section.is_open)
                            self.assertEqual(section.content.superview(), owner)
                            continue
                        self.assertFalse(section.is_open)
                        self.assertTrue(section.row.view.accessibilityPerformPress())
                        settle(self.control.window)
                        self.assertTrue(section.is_open)
                        self.assertGreater(section.body.bounds().size.width, 0)
                        if page == 'crossing' and section is self.sections(page)[0]:
                            self.assert_visible_grids(section.body)
                        self.open_page('app' if page != 'app' else 'features')
                        self.open_page(page)
                        self.assertFalse(section.is_open)
        self.assertEqual(self.control.settings_store.current(), before)

    def assert_visible_grids(self, view):
        if view.isHiddenOrHasHiddenAncestor():
            return
        owner = getattr(view, 'owner', None)
        if isinstance(owner, widgets.FormGrid):
            width = view.bounds().size.width
            expected = (1 if width < 350 else owner.columns if width >= 100 * owner.columns
                        else max(2, int(width // 100)))
            self.assertEqual(owner.count, expected)
            for cell in owner.cells:
                self.assertLessEqual(cell.frame().origin.x + cell.frame().size.width, width + 1)
        for child in view.subviews():
            self.assert_visible_grids(child)


if __name__ == '__main__':
    unittest.main()
