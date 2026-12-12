"""Remembered label and button measurements must follow every change that alters them."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QLabel, QStyle, QWidget
import theme
import widgets

LONG = "A wrapped explanation long enough to need several lines in a narrow column of settings. " * 3


class MeasurementMemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def fresh(self, text):
        item = widgets.label(text, "body", wrap=True)
        item.setMaximumWidth(16777215)
        return item

    def test_label_height_follows_text_font_wrap_and_margins(self):
        item = self.fresh("Short")
        short = item.heightForWidth(180)
        item.setText(LONG)
        self.assertGreater(item.heightForWidth(180), short)
        self.assertEqual(item.heightForWidth(180), self.fresh(LONG).heightForWidth(180))
        tall = item.heightForWidth(180)
        font = QFont(item.font())
        font.setPointSizeF(font.pointSizeF() * 2)
        item.setFont(font)
        self.assertGreater(item.heightForWidth(180), tall)
        item.setFont(self.fresh("x").font())
        self.assertEqual(item.heightForWidth(180), tall)
        indent = item.indent()
        item.setIndent(40)
        self.assertGreater(item.heightForWidth(180), tall)
        indented = self.fresh(LONG)
        indented.setIndent(40)
        self.assertEqual(item.heightForWidth(180), indented.heightForWidth(180))
        item.setIndent(indent)
        self.assertEqual(item.heightForWidth(180), tall)
        item.setContentsMargins(0, 20, 0, 20)
        self.assertEqual(item.heightForWidth(180), tall + 40)
        item.setContentsMargins(0, 0, 0, 0)
        item.setWordWrap(False)
        self.assertLess(item.heightForWidth(180), tall)
        item.clear()
        self.assertEqual(item.heightForWidth(180), self.fresh("").heightForWidth(180))

    def test_label_height_follows_a_style_sheet(self):
        parent = QWidget()
        item = self.fresh(LONG)
        item.setParent(parent)
        before = item.heightForWidth(180)
        parent.setStyleSheet("QLabel { font-size: 30px; padding: 12px; }")
        item.ensurePolished()
        self.assertGreater(item.heightForWidth(180), before)

    def test_label_height_follows_native_height_constraints(self):
        item = self.fresh("Short")
        item.heightForWidth(180)
        for minimum in (40, 0, 80, 20):
            with self.subTest(minimum=minimum):
                item.setMinimumHeight(minimum)
                self.assertEqual(item.heightForWidth(180), QLabel.heightForWidth(item, 180))

    def test_label_height_follows_raised_and_released_minimum_size(self):
        item = self.fresh(LONG)
        width = 180
        natural = item.heightForWidth(width)
        item.setMinimumHeight(natural + 80)
        self.assertEqual(item.heightForWidth(width), natural + 80)
        item.setMinimumHeight(0)
        self.assertEqual(item.heightForWidth(width), natural)
        item.setMinimumWidth(width * 2)
        wider = item.heightForWidth(width)
        self.assertEqual(wider, QLabel.heightForWidth(item, width))
        self.assertLess(wider, natural)
        item.setMinimumWidth(0)
        self.assertEqual(item.heightForWidth(width), natural)

    def test_button_chrome_follows_style_and_property_changes(self):
        parent = QWidget()
        button = widgets.ActionButton("Send input to this computer", parent)
        parent.setStyleSheet("QPushButton { padding: 2px; }")
        button.ensurePolished()
        before = button.heightForWidth(120)
        text = button.text()
        button.setText("Send")
        self.assertLess(button.heightForWidth(120), before)
        button.setText(text)
        self.assertEqual(button.heightForWidth(120), before)
        font = QFont(button.font())
        larger = QFont(font)
        if larger.pointSizeF() > 0:
            larger.setPointSizeF(larger.pointSizeF() * 2)
        else:  # pixel-sized fonts report pointSizeF() == -1
            larger.setPixelSize(larger.pixelSize() * 2)
        button.setFont(larger)
        self.assertGreater(button.heightForWidth(120), before)
        button.setFont(font)
        self.assertEqual(button.heightForWidth(120), before)
        minimum = button.minimumHeight()
        button.setMinimumHeight(before + 80)
        self.assertEqual(button.heightForWidth(120), before + 80)
        button.setMinimumHeight(minimum)
        self.assertEqual(button.heightForWidth(120), before)
        parent.setStyleSheet("QPushButton { padding: 2px; } QPushButton[vernier=\"roomy\"] { padding: 30px; }")
        button.setProperty("vernier", "roomy")
        button.style().unpolish(button)
        button.style().polish(button)
        self.assertGreater(button.heightForWidth(120), before)
        remembered = button._chrome_axes()
        button.__dict__.pop("_chrome_cache")
        self.assertEqual(remembered, button._chrome_axes())


    def test_repeated_label_requests_reuse_the_base_measurement(self):
        item = self.fresh("Placeholder")
        item.ensurePolished()
        base_height = QLabel.heightForWidth
        calls = []
        def measured(label, width):
            if label is item:
                calls.append(width)
            return base_height(label, width)
        with patch.object(QLabel, "heightForWidth", new=measured):
            item.setText(LONG)
            first = item.heightForWidth(173)
            for _ in range(5):
                item.setIndent(item.indent())
                self.assertEqual(item.heightForWidth(173), first)
            self.assertEqual(calls.count(173), 1)
            second = item.heightForWidth(211)
            for _ in range(5):
                item.setIndent(item.indent())
                self.assertEqual(item.heightForWidth(211), second)
            self.assertEqual(calls.count(211), 1)

    def test_repeated_button_requests_reuse_the_style_measurement(self):
        button = widgets.ActionButton("Send input to this computer")
        button.ensurePolished()
        button.setFlat(True)
        style = button.style()
        with patch.object(style, "subElementRect", wraps=style.subElementRect) as measured, \
                patch.object(button, "fontMetrics", wraps=button.fontMetrics) as metrics:
            first = button.heightForWidth(120)
            for _ in range(5):
                self.assertEqual(button.heightForWidth(120), first)
            button.heightForWidth(160)
            button.heightForWidth(90)
            contents = [call for call in measured.call_args_list
                        if call.args[0] == QStyle.SubElement.SE_PushButtonContents]
            self.assertEqual(len(contents), 1)
            self.assertEqual(metrics.call_count, 1)

if __name__ == "__main__":
    unittest.main()
