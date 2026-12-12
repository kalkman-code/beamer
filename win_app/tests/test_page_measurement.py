"""Measurement must not change retained rows or restart unchanged text layout."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QBoxLayout, QComboBox, QLineEdit, QVBoxLayout, QWidget
import app_settings
import feature_ledger
import theme
import widgets


class PageMeasurementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def settle(self):
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def test_hidden_value_details_mark_content_dirty_without_starting_a_timer(self):
        ledger = feature_ledger.CapabilityLedgerPage(None, [])
        ledger.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        combo = QComboBox()
        combo.addItem("A long retained value " * 20)
        pill = widgets.SettingValuePill(combo)
        ledger.layout().addWidget(pill)
        ledger._adapt_timer.stop()
        ledger._adapt_dirty = False
        try:
            pill._show_details()
            self.assertTrue(ledger._adapt_dirty)
            self.assertFalse(ledger._adapt_timer.isActive())
            ledger.show()
            ledger._adapt_timer.stop()
            ledger._adapt_dirty = False
            pill._show_details()
            self.assertTrue(ledger._adapt_dirty)
            self.assertTrue(ledger._adapt_timer.isActive())
        finally:
            ledger.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_property_height_measurement_preserves_actual_layout_direction(self):
        host = QWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(host)
        control = QComboBox()
        control.addItems(["System", "Light", "Dark"])
        row = app_settings.PropertyRow("Appearance", control, "Read this explanation at every size. " * 5)
        layout.addWidget(row)
        host.resize(900, 700)
        host.show()
        self.settle()
        try:
            actual = row.line.direction()
            geometry = (row.header.geometry().getRect(), row.holder.geometry().getRect(), control.geometry().getRect())
            narrow = row.heightForWidth(140)
            self.assertEqual(row.line.direction(), actual, "a measurement changed the retained row")
            self.assertEqual((row.header.geometry().getRect(), row.holder.geometry().getRect(), control.geometry().getRect()), geometry)
            wide = row.heightForWidth(850)
            self.assertEqual(row.line.direction(), actual)
            self.assertEqual((row.header.geometry().getRect(), row.holder.geometry().getRect(), control.geometry().getRect()), geometry)
            self.assertGreater(narrow, wide)
            host.resize(180, 700)
            self.settle()
            self.assertEqual(row.line.direction(), QBoxLayout.Direction.TopToBottom)
            host.resize(900, 700)
            self.settle()
            self.assertEqual(row.line.direction(), QBoxLayout.Direction.LeftToRight)
        finally:
            host.close()
            host.deleteLater()
            self.settle()

    def test_large_text_field_and_named_switch_fit_the_balanced_header(self):
        host = QWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        host.setProperty("balanced_setting_rows", True)
        layout = QVBoxLayout(host)
        field = QLineEdit("24820")
        field.setFixedSize(112, 50)
        switch = widgets.Switch("Allow audio from " + "a long machine name " * 5)
        switch.setFont(theme.font(theme.TYPE["body"] * 2))
        rows = [widgets.FormRow(widgets.label(title, "body"), control)
                for title, control in (("Listening port", field), ("Audio", switch))]
        for row in rows:
            layout.addWidget(row)
        host.resize(520, 260)
        host.show()
        self.settle()
        try:
            for row in rows:
                with self.subTest(title=row.heading.text()):
                    self.assertIsInstance(row.holder, widgets.SettingValuePill)
                    self.assertIsNone(row.holder.summary)
                    self.assertTrue(row._header.rect().contains(row.holder.geometry()))
                    self.assertTrue(row.holder.rect().contains(row.control.geometry()))
        finally:
            host.close()
            host.deleteLater()
            self.settle()

    def test_unchanged_truncated_value_does_not_replace_the_summary_text(self):
        host = QWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(host)
        control = QComboBox()
        first = "A long value that belongs in the detailed control " * 8
        second = "A changed long value " * 20
        control.addItems([first, second])
        pill = widgets.SettingValuePill(control)
        layout.addWidget(pill)
        host.resize(200, 100)
        host.show()
        self.settle()
        try:
            self.assertIsNotNone(pill.summary)
            pill.refresh_value()
            self.assertNotEqual(pill.summary.text(), first)
            with patch.object(pill.summary, "setText", wraps=pill.summary.setText) as changes:
                pill.refresh_value()
                self.assertEqual(changes.call_count, 0, "unchanged value toggled between full and short text")
            control.setCurrentIndex(1)
            self.settle()
            self.assertEqual(pill.summary.toolTip(), second)
            self.assertEqual(pill.summary.accessibleDescription(), second)
        finally:
            host.close()
            host.deleteLater()
            self.settle()


if __name__ == "__main__":
    unittest.main()
