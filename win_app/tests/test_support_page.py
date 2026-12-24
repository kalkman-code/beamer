"""Native offscreen geometry and claims for the Qt comparison page."""

import itertools
import time
import unittest

import tokens

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel

from core import support_matrix
from core.tests import waiting
from support_page import SupportPage
import theme


class SupportPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(13))
        cls.app.setStyleSheet(theme.stylesheet())

    def setUp(self):
        self.calls = []
        self.page = SupportPage(lambda: self.calls.append("app"))
        self.addCleanup(self.page.deleteLater)

    def layout(self, width):
        self.page.resize(width, 720)
        self.page.show()
        # A paragraph's LayoutRequest climbs one container per event pass and restarts the page's
        # zero-delay refit each time (seven passes on the PC), so wait for that refit to run.
        deadline = time.monotonic() + waiting.HANG_SECONDS
        for passes in itertools.count():
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()
            if passes >= 2 and not self.page._refit_timer.isActive():
                return
            self.assertLess(time.monotonic(), deadline, "support page refit did not settle")

    def test_claims_and_requirements_are_preserved_once(self):
        labels = [label.text() for label in self.page.findChildren(QLabel)]
        for title, _states in support_matrix.MATRIX:
            self.assertEqual(labels.count(title), 1 if support_matrix.is_shown(title) else 0)
        for note in support_matrix.PLATFORM_FEATURES + support_matrix.DEVICE_ONLY:
            self.assertEqual(labels.count(note), 1)
        self.page.back.click()
        self.assertEqual(self.calls, ["app"])

    def test_table_fills_width_and_answers_remain_aligned_without_clipping(self):
        for width in (320, 480, 640, 1300):
            with self.subTest(width=width):
                self.layout(width)
                table = self.page.comparison
                expected_width = min(self.page.scroll.viewport().width(), self.page.PARITY_WIDTH)
                self.assertEqual(table.width(), expected_width)
                self.assertEqual(table.width(), self.page.header.width())
                self.assertEqual(self.page.scroll.horizontalScrollBar().maximum(), 0)
                for _feature, answers in table.rows:
                    for column, answer in enumerate(answers):
                        header = self.page.header.systems[column]
                        self.assertAlmostEqual(answer.geometry().center().x(), header.geometry().center().x(), delta=1)
                        self.assertLessEqual(answer.heightForWidth(answer.width()), answer.height())
                        self.assertGreaterEqual(answer.x(), 0)
                        self.assertLessEqual(answer.geometry().right(), table.width())

    def test_title_and_columns_stay_fixed_while_document_scrolls(self):
        self.layout(640)
        before = self.page.header.geometry()
        self.page.scroll.verticalScrollBar().setValue(200)
        self.app.processEvents()
        self.assertEqual(before, self.page.header.geometry())
        self.assertGreater(self.page.scroll.verticalScrollBar().value(), 0)

    def test_grouped_paragraphs_wrap_and_shrink_at_their_allocated_width(self):
        self.page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        notes = [label for label in self.page.platform_notes.findChildren(QLabel)
                 if label.text() in support_matrix.PLATFORM_FEATURES]
        self.assertEqual(len(notes), len(support_matrix.PLATFORM_FEATURES))
        for index, label in enumerate(notes):
            label.setText(('Synthetic platform requirement with complete readable words. ' * (index + 5)).strip())
        self.page.grouped()
        heights = []
        for width in (480, 1300, 480):
            with self.subTest(width=width):
                self.layout(width)
                self.assertEqual(self.page.width(), width)
                self.assertEqual(self.page.column.width(), min(tokens.PAGE_CONTENT_MAX, width - 56))
                self.assertEqual(self.page.column.x(), (width - self.page.column.width()) // 2)
                for label in notes:
                    self.assertTrue(label.isVisible())
                    self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                heights.append(sum(label.minimumHeight() for label in notes))
                self.assertEqual(self.page.scroll.horizontalScrollBar().maximum(), 0)
        # At 1300 the 760 column splits into the feature and note columns, so the notes are about
        # as wide as the single 424 px column at 480: wider is never taller, but may be equal.
        self.assertLessEqual(heights[1], heights[0])
        self.assertEqual(heights[2], heights[0])
        previous = notes[0].minimumHeight()
        notes[0].setText('Short platform requirement.')
        self.layout(480)
        self.assertLess(notes[0].minimumHeight(), previous)
        self.assertGreaterEqual(notes[0].height(), notes[0].heightForWidth(notes[0].width()))


if __name__ == "__main__":
    unittest.main()
