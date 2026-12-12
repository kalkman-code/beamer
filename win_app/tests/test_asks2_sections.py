import json
import os
import unittest
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

import test_settings_ledger as ledger_fixture
from app_settings import AppSettingsPage
from feature_ledger import ROOMY_ROW_HEIGHT


class Asks2SectionsTests(unittest.TestCase):
    setUpClass = classmethod(ledger_fixture.SettingsLedgerJourneys.setUpClass.__func__)
    tearDownClass = classmethod(ledger_fixture.SettingsLedgerJourneys.tearDownClass.__func__)
    setUp = ledger_fixture.SettingsLedgerJourneys.setUp
    tearDown = ledger_fixture.SettingsLedgerJourneys.tearDown
    settle = ledger_fixture.SettingsLedgerJourneys.settle

    def test_flat_rows_keep_native_controls_and_rich_bodies_on_page_return(self):
        measurements = []
        before = self.path.read_bytes()
        for width in (640, 1400):
            self.window.resize(width, 900)
            for page, ledger in [('features', self.window.features_page), *self.window._page_ledgers.items()]:
                if not hasattr(ledger, 'register'):
                    continue
                self.window.sidebar._buttons[page].click()
                self.settle()
                for item, capability in ledger._records:
                    if item is None or item.isHidden():
                        continue
                    ledger.register.scrollToItem(item)
                    self.settle()
                    rect = ledger.register.visualItemRect(item)
                    header = ledger.register.itemWidget(item, 0)
                    detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
                    with self.subTest(width=width, page=page, capability=capability.key):
                        self.assertTrue(ledger.always_open)
                        self.assertIsNotNone(header)
                        self.assertEqual(header.width(), rect.width())
                        # App is a compact property sheet with 48 px rows.
                        minimum = (48 if isinstance(ledger, AppSettingsPage)
                                   else ROOMY_ROW_HEIGHT if item in ledger._inline_controls else 54)
                        self.assertGreaterEqual(rect.height(), minimum)
                        self.assertGreaterEqual(rect.height(), header.minimumSizeHint().height())
                        self.assertFalse(item.flags() & Qt.ItemFlag.ItemIsSelectable)
                        self.assertEqual(item.isExpanded(), detail is not None)
                        QTest.mouseClick(ledger.register.viewport(), Qt.MouseButton.LeftButton,
                                         pos=rect.center())
                        self.settle()
                        self.assertEqual(item.isExpanded(), detail is not None)
                        self.window.sidebar._buttons['app' if page != 'app' else 'features'].click()
                        self.window.sidebar._buttons[page].click()
                        self.settle()
                        self.assertEqual(item.isExpanded(), detail is not None)
                        self.assertIs(ledger.register.itemWidget(item, 0), header)
                        self.assertTrue(header.isVisibleTo(ledger))
                        if detail is not None:
                            body = ledger.register.itemWidget(detail, 0)
                            self.assertIs(capability.controls.parentWidget(), body)
                            self.assertTrue(capability.controls.isVisibleTo(ledger))
                        elif isinstance(ledger, AppSettingsPage):
                            self.assertIs(header, capability.controls)
                        else:
                            self.assertTrue(ledger._inline_controls[item][0].control.isVisibleTo(ledger))
                    measurements.append(dict(width=width, page=page, key=capability.key,
                                             rowHeight=rect.height(), expanded=item.isExpanded()))
        self.assertEqual(self.path.read_bytes(), before)
        import os
        # The export refreshes a tracked record only when asked; a plain run left the
        # checkout dirty (docs/asks2-31-10-2026/qt-row-geometry.json).
        if output := os.environ.get('BEAMER_ROW_GEOMETRY_OUTPUT'):
            Path(output).write_text(json.dumps(measurements, indent=2) + '\n')
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
