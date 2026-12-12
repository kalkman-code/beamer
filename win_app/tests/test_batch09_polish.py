"""Offscreen geometry regressions for Qt settings pages."""

import unittest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel

import theme
from support_page import SupportPage
import support_page


class Batch09PolishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def settle(self):
        for _ in range(5):
            self.app.processEvents()

    def test_parity_table_and_notes_share_the_capped_column(self):
        page = SupportPage(lambda: None)
        page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.addCleanup(page.deleteLater)

        for width in (1100, 1440):
            with self.subTest(width=width):
                page.resize(width, 900)
                page.show()
                self.settle()
                self.assertEqual(page.comparison.width(), page.platform_notes.width())
                self.assertEqual(page.comparison.width(), page.requirements_notes.width())
                self.assertEqual(page.comparison.width(), min(page.scroll.viewport().width(), support_page.PARITY_WIDTH))
                self.assertEqual(page.header.width(), page.comparison.width())
                left = lambda widget: widget.mapTo(page, widget.rect().topLeft()).x()
                self.assertEqual(left(page.comparison), left(page.header))
                self.assertEqual(left(page.platform_notes), left(page.comparison))
                title = next(label for label in page.findChildren(QLabel) if label.text() == "What works where")
                self.assertEqual(left(page.comparison), left(title))


if __name__ == "__main__":
    unittest.main()
