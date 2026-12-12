"""Exercise the visible family chooser through the flat Design register, offscreen."""

import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
import test_settings_ledger as ledger_tests
import theme


class DesignGroupingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ledger_tests.SettingsLedgerJourneys.setUpClass.__func__(cls)
        cls.app.setFont(theme.font(theme.TYPE['body']))
    tearDownClass = classmethod(ledger_tests.SettingsLedgerJourneys.tearDownClass.__func__)
    setUp = ledger_tests.SettingsLedgerJourneys.setUp
    tearDown = ledger_tests.SettingsLedgerJourneys.tearDown
    settle = ledger_tests.SettingsLedgerJourneys.settle

    def test_grouped_picker_stays_open_through_clicks_and_page_changes(self):
        library = self.window.glow_style_choice
        picker = library.view
        owner = picker.parentWidget()
        for width in (640, 1400):
            self.window.resize(width, 900)
            self.window.sidebar._buttons["design"].click()
            self.settle()
            ledger = self.window._page_ledgers["design"]
            item = next(item for item, capability in ledger._records
                        if capability.key == "animation-styles")
            self.assertTrue(ledger.always_open)
            self.assertTrue(item.isAncestorOf(picker))
            self.assertTrue(item.isVisible())
            self.assertTrue(picker.isVisible())
            ledger.scroll.ensureWidgetVisible(item.title)
            self.settle()
            QTest.mouseClick(item.title, Qt.MouseButton.LeftButton, pos=item.title.rect().center())
            self.settle()
            self.assertTrue(item.isVisible())
            self.assertTrue(picker.isVisible())
            self.assertFalse(any(disclosure.is_open for disclosure in ledger.disclosures))
            library.disclosure.setChecked(True)
            self.settle()
            for family, button in library._family_buttons.items():
                if not button.isVisible():
                    continue
                self.assertTrue(family)
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.settle()
                self.assertIn(library.value, [key for key, _name, _detail
                                             in library._family_entries[family]])
            header = self.window.design_target_header
            self.assertIs(header.parentWidget(), self.window.design_preview_stage)
            target = self.window.design_target_choice
            self.assertTrue(header.rect().contains(target.geometry()))
            for button in target.buttons:
                self.assertTrue(target.rect().contains(button.geometry()))
                self.assertGreaterEqual(button.height(), button.heightForWidth(button.width()))
            print("QT DESIGN", width, len(library._family_buttons), header.height())
            self.window.sidebar._buttons["app"].click()
            self.window.sidebar._buttons["design"].click()
            self.settle()
            self.assertTrue(item.isVisible())
            self.assertTrue(picker.isVisible())
            self.assertIs(self.window.glow_style_choice.view, picker)
            self.assertIs(picker.parentWidget(), owner)


if __name__ == "__main__":
    unittest.main()
