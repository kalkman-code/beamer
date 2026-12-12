"""Native popup regressions with synthetic peers and Qt offscreen."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QMenu, QStyle

import theme
from phone_zone_qt import RecipientChooser


class PopupSizingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.screen_config = tempfile.TemporaryDirectory(prefix="beamer-popup-screen-")
        config = Path(cls.screen_config.name) / "screen.json"
        config.write_text(json.dumps({"windowFrameMargins": False,
                                    "screens": [{"width": 800, "height": 800}]}), encoding="utf-8")
        previous_directory = Path.cwd()
        try:
            os.chdir(config.parent)
            cls.app = QApplication.instance() or QApplication([
                "popup-tests", "-platform", "offscreen:configfile=" + config.name])
        finally:
            os.chdir(previous_directory)
        cls.app.setStyle("Fusion")
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    @classmethod
    def tearDownClass(cls):
        cls.screen_config.cleanup()

    def settle(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def setUp(self):
        self.previous_stylesheet = self.app.styleSheet()
        self.previous_dark = theme.is_dark()
        theme.apply_stylesheet(self.app)
        self.windows = []
        self.screen = self.app.primaryScreen()
        self.area = self.screen.availableGeometry()

    def tearDown(self):
        for window in self.windows:
            if isinstance(window, QComboBox):
                window.hidePopup()
            window.close()
            window.deleteLater()
        theme.set_dark(self.previous_dark)
        self.app.setStyleSheet(self.previous_stylesheet)
        self.app.processEvents()

    def combo(self, count, y, selected=0):
        combo = QComboBox()
        self.windows.append(combo)
        combo.addItems([f"Option {index + 1}" for index in range(count)])
        combo.setCurrentIndex(selected)
        combo.resize(220, 32)
        combo.move(self.area.center().x(), y)
        combo.show()
        combo.showPopup()
        self.settle()
        self.assertEqual(combo.style().styleHint(QStyle.StyleHint.SH_ComboBox_Popup, None, combo), 1)
        self.assertTrue(self.area.contains(combo.view().window().geometry()),
                        f"work area {self.area}, popup {combo.view().window().geometry()}")
        return combo

    def test_twelve_combo_items_fit_in_both_palettes_and_at_screen_edges(self):
        for dark in (True, False):
            theme.set_dark(dark)
            theme.apply_stylesheet(self.app)
            for y in (self.area.top() + 8, self.area.center().y(), self.area.bottom() - 40):
                for selected in (0, 6, 11):
                    with self.subTest(dark=dark, y=y, selected=selected):
                        combo = self.combo(12, y, selected)
                        view = combo.view()
                        self.assertEqual(view.verticalScrollBar().maximum(), 0)
                        for row in range(combo.count()):
                            row_rect = view.visualRect(combo.model().index(row, combo.modelColumn()))
                            self.assertGreaterEqual(row_rect.top(), 0)
                            self.assertLess(row_rect.bottom(), view.viewport().height())
                            self.assertLessEqual(view.fontMetrics().horizontalAdvance(combo.itemText(row)),
                                                 view.viewport().width())
                        combo.hidePopup()
                        combo.close()

    def test_overflow_combo_scrolls_and_its_last_item_remains_selectable(self):
        combo = self.combo(200, self.area.center().y())
        self.assertGreater(combo.view().verticalScrollBar().maximum(), 0)
        QTest.keyClick(combo.view(), Qt.Key.Key_End)
        QTest.keyClick(combo.view(), Qt.Key.Key_Return)
        self.assertEqual(combo.currentIndex(), 199)

    def test_menu_overflow_reaches_the_last_action_without_losing_disabled_rows_or_separators(self):
        for dark in (True, False):
            theme.set_dark(dark)
            theme.apply_stylesheet(self.app)
            for count in (14, 200):
                with self.subTest(dark=dark, count=count):
                    menu = QMenu()
                    self.windows.append(menu)
                    disabled = menu.addAction("Unavailable action")
                    disabled.setEnabled(False)
                    separator = menu.addSeparator()
                    actions = [menu.addAction(f"Synthetic row {row + 1}") for row in range(count)]
                    triggered = []
                    menu.triggered.connect(triggered.append)
                    menu.popup(self.area.topLeft() + QPoint(8, 8))
                    self.settle()
                    self.assertTrue(self.area.contains(menu.geometry()))
                    if count == 14:
                        for action in actions:
                            self.assertTrue(menu.rect().contains(menu.actionGeometry(action)))
                    QTest.keyClick(menu, Qt.Key.Key_End)
                    self.settle()
                    self.assertIs(menu.activeAction(), actions[-1])
                    self.assertTrue(menu.rect().contains(menu.actionGeometry(actions[-1])))
                    self.assertFalse(disabled.isEnabled())
                    self.assertTrue(separator.isSeparator())
                    self.assertEqual(triggered, [])
                    menu.close()

    def chooser(self, count, name="Phone"):
        peers = [{"id": index.to_bytes(16, "big"), "name": f"{name} {index}",
                  "platform": "android", "connected": True, "eligible": True}
                 for index in range(count)]
        chooser = RecipientChooser(SimpleNamespace(), {"peers": peers})
        self.windows.append(chooser)
        chooser.setScreen(self.screen)
        chooser.adjustSize()
        chooser.move(self.area.topLeft() + QPoint(8, 8))
        chooser.show()
        self.settle()
        self.assertTrue(self.area.contains(chooser.geometry()))
        return chooser

    def test_twelve_recipients_fit_on_the_first_show(self):
        chooser = self.chooser(12)
        self.assertEqual(chooser.rows.verticalScrollBar().maximum(), 0)
        for row in range(12):
            self.assertTrue(chooser.rows.viewport().rect().contains(
                chooser.rows.visualItemRect(chooser.rows.item(row))))

    def test_wrapped_recipient_rows_fit_when_their_measured_height_fits(self):
        chooser = self.chooser(2, "A longer phone name that wraps over several lines")
        self.assertEqual(chooser.rows.verticalScrollBar().maximum(), 0)

    def test_overflow_recipients_scroll_inside_the_work_area(self):
        chooser = self.chooser(100)
        self.assertGreater(chooser.rows.verticalScrollBar().maximum(), 0)
