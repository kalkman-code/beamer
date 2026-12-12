"""App property blocks and native pickers retain their geometry across width changes."""

import sys
import unittest

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QComboBox, QStyle, QStyleOptionComboBox
from app_settings import AppSettingsPage, PropertyRow
from core.i18n import tr
import test_qtport_pages as fixture


class InlineRowGeometry(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_app_rows_and_last_picker_fit_after_repeated_width_changes(self):
        self.window._select_page("app")
        ledger = self.window._page_ledgers["app"]
        if not hasattr(ledger, "register"):
            self.assert_grouped_rows_hold_their_geometry(ledger)
            return
        self.assertIsInstance(ledger, AppSettingsPage)
        window_records = next(records for group, records in ledger._group_roots
                              if group.text(0) == tr("This window"))
        self.assertEqual([capability.key for _item, capability in window_records],
                         ["appearance", "window-size", "language"])
        retained = {capability.key: capability.controls for _item, capability in ledger._records}
        seen = {}
        for width in (1300, 640, 900, 1300, 640):
            self.window.resize(width, 720)
            fixture.settle(self.app)
            rows = []
            property_count = 0
            for item, capability in ledger._records:
                if item.isHidden():
                    continue
                block = ledger.register.itemWidget(item, 0)
                self.assertIs(block, retained[capability.key])
                self.assertTrue(block.isVisibleTo(ledger), capability.key)
                rect = ledger.register.visualItemRect(item)
                self.assertEqual(block.height(), item.sizeHint(0).height(), capability.key)
                self.assertEqual(rect.height(), item.sizeHint(0).height(), capability.key)
                self.assertLess(rect.bottom(), ledger.register.viewport().height(), capability.key)
                property_rows = getattr(block, "rows", None)
                if property_rows is None:
                    self.assertEqual(capability.key, "startup")
                    self.assertTrue(sys.platform.startswith("linux"))
                    self.assertIs(block, self.window.sign_in_module)
                    self.assertIs(block, self.window._flatpak_startup)
                    rows.append((capability.key, rect.getRect(), []))
                    continue
                self.assertTrue(property_rows, capability.key)
                property_count += len(property_rows)
                native_rows = []
                for row in property_rows:
                    self.assertIsInstance(row, PropertyRow)
                    self.assertGreaterEqual(row.height(), row.heightForWidth(row.width()))
                    self.assertIs(row.heading.buddy(), row.control)
                    for widget in (row.heading, row.help, row.control):
                        if not widget.isVisibleTo(row):
                            continue
                        origin = widget.mapTo(row, QPoint())
                        self.assertGreaterEqual(origin.x(), 0)
                        self.assertGreaterEqual(origin.y(), 0)
                        self.assertLessEqual(origin.x() + widget.width(), row.width() + 1)
                        self.assertLessEqual(origin.y() + widget.height(), row.height() + 1)
                        if widget is row.heading or widget is row.help:
                            self.assertGreaterEqual(widget.height(), widget.heightForWidth(widget.width()))
                    if isinstance(row.control, QComboBox):
                        picker = row.control
                        self.assertTrue(picker.isVisibleTo(row))
                        option = QStyleOptionComboBox()
                        picker.initStyleOption(option)
                        room = picker.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                            QStyle.SubControl.SC_ComboBoxEditField, picker).width()
                        self.assertGreaterEqual(room, picker.fontMetrics().horizontalAdvance(picker.currentText()))
                    native_rows.append((row.heading.text(), row.geometry().getRect(),
                                        row.control.mapTo(row, QPoint()).toTuple(),
                                        row.control.size().toTuple()))
                rows.append((capability.key, rect.getRect(), native_rows))
            self.assertEqual(len(rows), len(retained))
            self.assertGreater(property_count, 0)
            language = window_records[-1][1]
            self.assertIs(language.controls.rows[-1].control, self.window.language_choice)
            if width in seen:
                self.assertEqual(rows, seen[width])
            seen[width] = rows

    def assert_grouped_rows_hold_their_geometry(self, page):
        # Grouped App (9b8133da6) cedes each property block's rows to a SectionPanel as OptionRows;
        # there is no register, so each section's rows are measured directly.
        from grouped_settings import OptionRow
        window_panel = page.sections["appearance"]
        self.assertEqual(window_panel.title.text(), tr("This window"))
        self.assertEqual([capability.key for panel, capability in page._records if panel is window_panel],
                         ["appearance", "window-size", "language"])
        panels = list(dict.fromkeys(panel for panel, _capability in page._records))
        retained = {title: row for title, row in self.window.app_setting_rows.items()}
        self.assertIs(retained["Language"].control, self.window.language_choice)
        seen = {}
        for width in (1300, 640, 900, 1300, 640):
            self.window.resize(width, 720)
            fixture.settle(self.app)
            rows = []
            for panel in panels:
                self.assertTrue(panel.isVisibleTo(page), panel.title.text())
                for row in panel.findChildren(OptionRow):
                    if not row.isVisibleTo(page) or row.control is None:
                        continue
                    self.assertIn(row, retained.values(), row.title.text())
                    for widget in (row.title, row.help, row.control):
                        if not widget.isVisibleTo(row):
                            continue
                        origin = widget.mapTo(row, QPoint())
                        self.assertGreaterEqual(origin.x(), 0)
                        self.assertGreaterEqual(origin.y(), 0)
                        self.assertLessEqual(origin.x() + widget.width(), row.width() + 1)
                        self.assertLessEqual(origin.y() + widget.height(), row.height() + 1)
                        if widget is row.title or widget is row.help:
                            self.assertGreaterEqual(widget.height(), widget.heightForWidth(widget.width()))
                    if isinstance(row.control, QComboBox):
                        picker = row.control
                        self.assertTrue(picker.isVisibleTo(row))
                        option = QStyleOptionComboBox()
                        picker.initStyleOption(option)
                        room = picker.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                            QStyle.SubControl.SC_ComboBoxEditField, picker).width()
                        self.assertGreaterEqual(room, picker.fontMetrics().horizontalAdvance(picker.currentText()))
                    rows.append((row.title.text(), row.geometry().getRect(),
                                 row.control.mapTo(row, QPoint()).toTuple(), row.control.size().toTuple()))
            self.assertEqual(sorted(title for title, *_rest in rows), sorted(retained))
            if width in seen:
                self.assertEqual(rows, seen[width])
            seen[width] = rows


if __name__ == "__main__":
    unittest.main()
