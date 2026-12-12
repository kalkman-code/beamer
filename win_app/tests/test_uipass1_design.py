"""Design rows stay compact and keep real setting actions at every supported width."""

import unittest
from unittest import mock

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QComboBox, QLabel

import test_qtport_pages as fixture
import app_config
import theme
import widgets
from grouped_settings import OptionRow


class DesignRowsTests(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    dispose = fixture.QtPortPages.dispose

    def setUp(self):
        with mock.patch.object(fixture.responder_harness, "free_port", return_value=24820):
            fixture.QtPortPages.setUp(self)
        self.window._select_page("design")

    def test_appearance_is_one_compact_row_in_both_palettes(self):
        ledger = self.window._page_ledgers["design"]
        item, capability = next((item, cap) for item, cap in ledger._records if cap.key == "appearance")
        self.assertEqual(item.title.text(), "Window appearance")
        link = self.window.design_appearance_link
        self.assertTrue(item.isAncestorOf(link))
        self.assertFalse(self.window.design_appearance_choice.view.isVisibleTo(ledger))
        scroll = next(view for view in self.window.stack.currentWidget().findChildren(fixture.QScrollArea)
                      if hasattr(view, 'column_fit'))
        scroll.ensureWidgetVisible(link)
        fixture.settle(self.app)
        QTest.mouseClick(link, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(self.window._page, 'app')
        control = self.window.appearance_choice.view
        self.assertTrue(control.isVisibleTo(self.window))
        row = control.parentWidget()
        while not isinstance(row, OptionRow):
            row = row.parentWidget()
        self.assertTrue(self.window._page_ledgers['app'].isAncestorOf(row))
        title = row.title
        self.assertEqual(title.text(), "Appearance")
        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            for width in (640, 720, 900, 1440):
                with self.subTest(appearance=appearance, width=width):
                    self.window.resize(width, 860)
                    fixture.settle(self.app)
                    self.assertLessEqual(control.height(), 34)
                    self.assertTrue(title.isVisibleTo(row))
                    label_y = row.header.mapTo(row, row.reading.geometry().center()).y()
                    choice_y = control.mapTo(row, control.rect().center()).y()
                    self.assertAlmostEqual(label_y, choice_y, delta=1)
                    for button in control.buttons:
                        self.assertLessEqual(button.fontMetrics().horizontalAdvance(button.text()), button.width() - 16)
                        self.assertLessEqual(button.height(), 34)
                        self.assertEqual(button.y(), control.buttons[0].y())
                    self.assertTrue(row.rect().contains(control.mapTo(row, control.rect().bottomRight())))

    def test_each_appearance_action_is_applied_and_saved(self):
        link = self.window.design_appearance_link
        scroll = next(view for view in self.window.stack.currentWidget().findChildren(fixture.QScrollArea)
                      if hasattr(view, 'column_fit'))
        scroll.ensureWidgetVisible(link)
        fixture.settle(self.app)
        QTest.mouseClick(link, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertEqual(self.window._page, 'app')
        for value in ("light", "dark", "system"):
            with self.subTest(value=value), mock.patch.object(theme, "system_dark", return_value=False):
                button = self.window.appearance_choice._buttons[value]
                self.assertTrue(button.isVisibleTo(self.window))
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                fixture.settle(self.app)
                self.assertEqual(self.window._config.appearance, value)
                self.assertEqual(app_config.load_settings(self.window.config_path)["appearance"], value)
                self.assertEqual(self.window.appearance_choice.value, value)
                self.assertEqual(theme.is_dark(), value == "dark")

    def test_scope_buttons_wrap_without_duplicating_all_crossings(self):
        choice = self.window.design_target_choice
        choices = [("default", "For all crossings")] + [
            ((f"synthetic-{index}", "edge:right"), f"Right edge → Synthetic computer {index}")
            for index in range(6)]
        choice.set_choices(choices)
        for width in (640, 720, 900, 1440):
            self.window.resize(width, 860)
            fixture.settle(self.app)
            with self.subTest(width=width):
                visible = [button for button in choice.buttons if button.isVisibleTo(choice)]
                self.assertEqual([button.text() for button in visible], [label for _, label in choices])
                for control in visible:
                    self.assertTrue(choice.rect().contains(control.geometry()))
                    self.assertGreaterEqual(control.height(), control.heightForWidth(control.width()))
        choice.buttons[1].click()
        fixture.settle(self.app)
        selected = choice.choices[1][0]
        self.assertEqual(choice.value, selected)
        self.assertEqual(self.window._selected_design_crossing, selected)
        choice.set_choices(list(choices))
        self.assertEqual(choice.value, selected)
        self.assertFalse(any("haptic" in cap.key or "trackpad" in cap.key
                             for _item, cap in self.window._page_ledgers["design"]._records))


if __name__ == "__main__":
    unittest.main()
