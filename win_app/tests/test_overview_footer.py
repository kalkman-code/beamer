"""Overview has room for its controls and other pages retain their close note."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect

import test_map160
import test_qtport_pages as fixture
import tokens


class OverviewFooter(test_map160.PageMap):
    def test_overview_reserves_no_space_for_the_close_note(self):
        for appearance in ('light', 'dark'):
            for size in ((640, 728), tokens.MIN_WINDOW['windows']):
                with self.subTest(appearance=appearance, size=size):
                    self.check_footer(appearance, size)

    def check_footer(self, appearance, size):
        page = self.overview()
        window = self.window
        window._apply_appearance(appearance)
        window.resize(*size)
        with patch.object(window, '_grants_in', return_value=False):
            page.refresh()
            fixture.settle(self.app)
        scroll = window.stack.currentWidget()
        bar = scroll.verticalScrollBar()
        viewport = scroll.viewport()
        footer = window.footer_note
        bar.setValue(bar.minimum())
        fixture.settle(self.app)

        def save_frame(position):
            directory = os.environ.get('BEAMER_OVERVIEW_FOOTER_FRAMES')
            if directory:
                path = Path(directory)
                path.mkdir(parents=True, exist_ok=True)
                name = f'{appearance}-{size[0]}x{size[1]}-{position}.png'
                self.assertTrue(window.grab().save(str(path / name)))

        save_frame('top')
        self.assertNotIn('phones', page.controls)
        page.more.set_open(True)
        fixture.settle(self.app)
        policy = page.node_policy
        self.assertTrue(policy.isVisibleTo(window))
        scroll.ensureWidgetVisible(policy, 0, 8)
        fixture.settle(self.app)
        button = QRect(policy.mapTo(viewport, QPoint()), policy.size())
        self.assertTrue(viewport.rect().contains(button), (button, viewport.rect()))
        bar.setValue(bar.maximum())
        fixture.settle(self.app)
        save_frame('bottom')
        self.assertTrue(scroll.widget().isAncestorOf(footer))
        self.assertFalse(footer.isVisibleTo(window))
        frame = footer.parentWidget()
        self.assertTrue(page.layout.itemAt(page.layout.indexOf(frame)).isEmpty())

    def test_other_pages_keep_the_window_footer(self):
        self.overview()
        self.window._select_page('readiness')
        fixture.settle(self.app)
        footer = self.window.footer_note
        self.assertTrue(footer.isVisibleTo(self.window))
        self.assertIs(footer.parentWidget().parentWidget(), self.window._zoom_content)
        self.check_footer('light', (640, 728))
        scroll = self.window.stack.currentWidget()
        bar = scroll.verticalScrollBar()
        overview_footer = self.window.footer_note
        self.assertTrue(scroll.widget().isAncestorOf(overview_footer.parentWidget()))
        self.assertFalse(footer.isVisibleTo(self.window))
        self.assertIs(footer.parentWidget().parentWidget(), self.window._zoom_content)
        self.assertGreater(bar.maximum(), bar.minimum())
        self.assertEqual(bar.value(), bar.maximum())
        self.window._select_page('readiness')
        fixture.settle(self.app)
        self.assertIs(self.window.footer_note, footer)
        self.assertTrue(footer.isVisibleTo(self.window))

    def test_compact_error_can_scroll_into_view_with_its_card(self):
        page = self.overview()
        self.enterContext(patch.object(self.window, '_header_response_time', return_value=('Laptop', 31, True)))
        page.refresh(measurement=True)
        self.window.resize(640, 728)
        fixture.settle(self.app)
        with patch.object(self.window, 'set_clipboard_settings', side_effect=OSError('Synthetic save error')):
            page.change('receive', True)
        message = page.message
        self.assertTrue(page.rows['receive'].isAncestorOf(message))
        self.window.resize(*tokens.MIN_WINDOW['windows'])
        fixture.settle(self.app)
        scroll = self.window.stack.currentWidget()
        viewport = scroll.viewport()
        document = scroll.widget()
        footer = self.window.footer_note.parentWidget()
        self.assertTrue(page.rows['receive'].isAncestorOf(message))
        self.assertEqual(message.text(), 'Synthetic save error')
        self.assertTrue(message.isVisibleTo(scroll))
        self.assertTrue(document.isAncestorOf(footer))
        self.assertLess(page.layout.indexOf(page.panel), page.layout.indexOf(footer))
        self.assertTrue(page.panel.isAncestorOf(message))
        self.assertTrue(footer.isHidden())

        scroll.ensureWidgetVisible(message, 0, 0)
        fixture.settle(self.app)
        self.assertTrue(viewport.rect().contains(QRect(message.mapTo(viewport, QPoint()), message.size())))

        # Keep the failed switch in view when additional connection details are visible.
        page.more.set_open(True)
        self.window.resize(640, 540)
        fixture.settle(self.app)
        bar = scroll.verticalScrollBar()
        self.assertTrue(page.history.isVisibleTo(scroll))
        bar.setValue(bar.minimum())
        fixture.settle(self.app)
        scroll.ensureWidgetVisible(message, 0, 0)
        fixture.settle(self.app)
        self.assertGreater(bar.value(), bar.minimum())
        bounds = QRect(message.mapTo(viewport, QPoint()), message.size())
        self.assertTrue(viewport.rect().contains(bounds), (bounds, viewport.rect()))
        self.assertTrue(message.visibleRegion().contains(message.rect()))


def load_tests(loader, _tests, _pattern):
    return unittest.TestSuite(OverviewFooter(name) for name in vars(OverviewFooter) if name.startswith('test_'))
