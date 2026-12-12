"""Render compact capability rows without a repeated decorative icon."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem, QTreeWidget, QTreeWidgetItem, QWidget
from feature_ledger import Capability, _DisclosureDelegate
import theme


class MeasuringPainter(QPainter):
    def __init__(self, image):
        super().__init__(image)
        self.shapes = []

    def drawRoundedRect(self, *args):
        self.shapes.append("chip")
        return super().drawRoundedRect(*args)

    def drawEllipse(self, *args):
        self.shapes.append("ellipse")
        return super().drawEllipse(*args)

    def drawPath(self, *args):
        self.shapes.append("path")
        return super().drawPath(*args)

    def drawLine(self, *args):
        self.shapes.append("line")
        return super().drawLine(*args)

    def drawText(self, *args):
        if len(args) == 3 and args[2] == "Synthetic setting":
            self.title_left = args[0].left()
        return super().drawText(*args)


class CompactRowMarks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def test_compact_rows_use_text_instead_of_repeated_icons(self):
        for specimen in ("route", "gesture", "design", "file", "network", "device", "panel"):
            with self.subTest(specimen=specimen):
                register = QTreeWidget()
                controls = QWidget()
                capability = Capability("synthetic", "Synthetic setting", controls, lambda: "Off",
                                        "This PC", "Synthetic help", specimen, lambda: "")
                item = QTreeWidgetItem(register)
                item.setData(0, Qt.ItemDataRole.UserRole, capability)
                delegate = _DisclosureDelegate(register)
                option = QStyleOptionViewItem()
                option.rect = QRect(0, 0, 480, 70)
                option.font = theme.font(theme.TYPE["body"])
                image = QImage(480, 70, QImage.Format.Format_ARGB32)
                image.fill(Qt.GlobalColor.transparent)
                painter = MeasuringPainter(image)
                try:
                    delegate.paint(painter, option, register.indexFromItem(item))
                    self.assertEqual(painter.shapes, ["chip", "line", "line"])
                    self.assertEqual(painter.title_left, 12)
                finally:
                    painter.end()
                    register.deleteLater()
                    controls.deleteLater()
                    self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
