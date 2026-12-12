"""Fixed Settings chrome stays clear while content scrolls through the viewport."""

from itertools import product
import unittest

from PySide6.QtCore import QPoint, QRect

from test_overview_scrolled import OverviewCaptureDriver, SETTINGS_SIZES
import test_qtport_pages as fixture

from feature_previews import FeaturePicture


def bounds(widget, parent):
    return QRect(widget.mapTo(parent, QPoint()), widget.size())


class SettingsScrollEdges(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_scroll_edges_clear_fixed_search_and_footer(self):
        window = self.window
        driver = OverviewCaptureDriver(window)
        for appearance, size in product(('light', 'dark'), SETTINGS_SIZES):
            window._apply_appearance(appearance)
            window.resize(*size)
            for key in ('overview', 'transfers', 'computers'):
                with self.subTest(appearance=appearance, size=size, page=key):
                    driver.select_sidebar_page(key)
                    scroll = driver.require_page(key)
                    viewport = scroll.viewport()
                    view = bounds(viewport, window._zoom_content)
                    rule = bounds(window.settings_filter.header_rule, window._zoom_content)
                    footer = window.footer_note.parentWidget()
                    fixed_footer = key != 'overview' and footer.isVisibleTo(window)
                    bottom = (bounds(footer, window._zoom_content).top() if fixed_footer
                              else bounds(scroll, window._zoom_content).bottom() + 1)
                    with self.subTest(edge='search'):
                        self.assertGreaterEqual(view.top() - rule.bottom() - 1, 8, (view, rule))
                    with self.subTest(edge='footer'):
                        self.assertGreaterEqual(bottom - view.bottom() - 1, 8, (view, bottom))

                    document = scroll.widget()
                    bar = scroll.verticalScrollBar()
                    if key == 'overview':
                        page = window.overview_page
                        targets = (page.node_status, page.headings['design'], page.headings['transfers'],
                                   page.headings['features'], page.controls['appearance'])
                    elif key == 'transfers':
                        receiving = window._page_ledgers[key].sections['file-receiving']
                        targets = (receiving.findChild(FeaturePicture),)
                    else:
                        targets = tuple(window.machines.rows.values())
                    self.assertTrue(targets)
                    for target in targets:
                        with self.subTest(target=target.accessibleName()):
                            self.assertTrue(document.isAncestorOf(target))
                            scroll.ensureWidgetVisible(target, 0, 0)
                            fixture.settle(self.app)
                            rect = bounds(target, viewport)
                            self.assertTrue(viewport.rect().contains(rect),
                                            (rect, viewport.rect(), bar.value(), bar.maximum()))
                            self.assertTrue(target.visibleRegion().contains(target.rect()))

    def test_search_fills_the_overview_and_design_reading_columns(self):
        window = self.window
        driver = OverviewCaptureDriver(window)
        for size, key in product(SETTINGS_SIZES, ('overview', 'design')):
            with self.subTest(size=size, page=key):
                window.resize(*size)
                driver.select_sidebar_page(key)
                column = driver.require_page(key).column_fit.column
                field = window.settings_filter.active_field()
                self.assertEqual(bounds(field, window._zoom_content).left(),
                                 bounds(column, window._zoom_content).left())
                self.assertEqual(bounds(field, window._zoom_content).right(),
                                 bounds(column, window._zoom_content).right())
