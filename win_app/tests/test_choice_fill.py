"""Fill a selected Vernier choice with the current palette's ink, black in Light and light in Dark.
Reusing the Dark ink in Light made the selection fill disappear on Linux."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QWidget

import theme
import tokens
import widgets


class ChoiceFillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.previous_stylesheet = self.app.styleSheet()
        theme.set_dark(True)
        theme.apply_stylesheet(self.app)
        self.host = QWidget()

    def tearDown(self):
        self.host.close()
        self.host.deleteLater()
        self.app.setStyleSheet(self.previous_stylesheet)
        theme.set_dark(True)

    def assert_selected_fill(self, button, expected):
        self.app.processEvents()
        image = button.grab().toImage()
        dpr = image.devicePixelRatio()
        self.assertEqual(image.pixelColor(round(8 * dpr), round(8 * dpr)), QColor(expected))

    def assert_label_ink(self, button, expected):
        # The label is painted by ActionButton.paintEvent, not the stylesheet: it must follow the
        # palette too, or Light shows black text on the black fill.
        image = button.grab().toImage()
        want = QColor(expected)
        near = sum(1 for x in range(image.width()) for y in range(image.height())
                   if max(abs(image.pixelColor(x, y).red() - want.red()),
                          abs(image.pixelColor(x, y).green() - want.green()),
                          abs(image.pixelColor(x, y).blue() - want.blue())) < 24)
        self.assertGreater(near, 10)

    def test_settings_choice_fill_matches_selected_colour_in_both_themes(self):
        choice = widgets.Choice((("one", "First option"), ("two", "Second option")), 2, "one", parent=self.host)
        choice.view.resize(choice.view.sizeHint())
        self.host.resize(choice.view.sizeHint())
        self.host.show()
        for dark in (True, False):
            with self.subTest(dark=dark):
                theme.set_dark(dark)
                theme.apply_stylesheet(self.app)
                self.app.processEvents()
                palette = tokens.PALETTE if dark else tokens.PALETTE_LIGHT
                self.assert_selected_fill(choice._buttons["one"], palette["ink"])
                self.assert_label_ink(choice._buttons["one"], palette["ground"])

    def test_segments_of_one_row_touch_and_know_their_place(self):
        # One joined bar, as on macOS: gaps made three choices read as three separate buttons.
        choice = widgets.Choice((("a", "System"), ("b", "Light"), ("c", "Dark")), 3, "b", parent=self.host)
        self.host.resize(400, 80)
        self.host.show()
        for width in (choice.view.sizeHint().width(), choice.view.sizeHint().width() + 60):
            with self.subTest(width=width):
                choice.view.resize(width, choice.view.heightForWidth(width))
                self.app.processEvents()
                first, middle, last = choice.view.buttons
                self.assertEqual(first.geometry().left(), 0)
                self.assertEqual(middle.geometry().left(), first.geometry().right() + 1)
                self.assertEqual(last.geometry().left(), middle.geometry().right() + 1)
                self.assertEqual([button.property("segment") for button in choice.view.buttons],
                                 ["first", "middle", "last"])
        self.assertEqual(choice.view.cap, choice.view.cell_width() * 3)
        stacked = widgets.Choice((("a", "One"), ("b", "Two")), 1, "a", parent=self.host)
        stacked.view.resize(stacked.view.cell_width(), stacked.view.heightForWidth(stacked.view.cell_width()))
        stacked.view.show()
        self.app.processEvents()
        self.assertEqual([button.property("segment") for button in stacked.view.buttons], ["only", "only"])

    def test_hidden_choices_obey_their_cell_width_before_first_layout(self):
        for labels in (("Preset", "Custom"), ("Solid colour", "Gradient")):
            with self.subTest(labels=labels):
                choice = widgets.Choice(tuple((text, text) for text in labels), 2, labels[0], parent=self.host)
                self.assertFalse(choice.view.isVisible())
                for button in choice._buttons.values():
                    self.assertLessEqual(button.width(), choice.view.cell_width())


if __name__ == "__main__":
    unittest.main()
