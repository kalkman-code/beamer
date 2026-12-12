import json
import os
import sys
import unittest
from pathlib import Path

import test_settings_ledger as ledger_fixture
from feature_ledger import ROOMY_ROW_HEIGHT
from grouped_settings import OptionRow
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QLabel, QScrollArea
from core.i18n import tr


class RowMeasurements(unittest.TestCase):
    setUpClass = classmethod(ledger_fixture.SettingsLedgerJourneys.setUpClass.__func__)
    tearDownClass = classmethod(ledger_fixture.SettingsLedgerJourneys.tearDownClass.__func__)
    setUp = ledger_fixture.SettingsLedgerJourneys.setUp
    tearDown = ledger_fixture.SettingsLedgerJourneys.tearDown
    settle = ledger_fixture.SettingsLedgerJourneys.settle

    def test_rows_at_narrow_and_wide_widths(self):
        result = []
        before = self.path.read_bytes()
        for width in (640, 1400):
            self.window.resize(width, 900)
            for page, ledger in dict([('features', self.window.features_page),
                                      *self.window._page_ledgers.items()]).items():
                self.window.sidebar._buttons[page].click()
                self.settle()
                self.measure(page, width, ledger, result)
                if page == 'crossing':
                    self.window.crossing_extra_button.click()
                    self.settle()
                    self.measure(page, width, ledger, result)
                    ledger.back_button.click()
                    self.settle()
        self.assertEqual(self.path.read_bytes(), before)
        measured = {(row['width'], row['page']) for row in result}
        pages = {'features', *self.window._page_ledgers}
        self.assertEqual({(width, page) for width in (640, 1400) for page in pages} - measured, set())
        import os
        # The export refreshes a tracked record only when asked; a plain run left the
        # checkout dirty (docs/asks4-31-10-2026/qt-row-geometry.json).
        if output := os.environ.get('BEAMER_ROW_GEOMETRY_OUTPUT'):
            report = Path(output)
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps(result, indent=2) + '\n')
        print('rows', len(result), 'heights', sorted({r['rowHeight'] for r in result}))

    def assert_app_property_copy(self, capability, block):
        if capability.key == 'keyboard-shortcuts':
            from core.shortcut_customiser import entries
            editor = self.window.app_shortcuts
            self.assertTrue(block.isAncestorOf(editor))
            self.assertTrue(editor.isVisibleTo(block))
            expected = {entry.key: entry for entry in entries(editor.snapshot(), 'windows')
                        if entry.key.startswith('application:')}
            self.assertTrue(expected)
            self.assertEqual(set(editor.rows), set(expected))
            for key, entry in expected.items():
                recorder = editor.rows[key]['recorder']
                self.assertIsNotNone(recorder)
                self.assertTrue(block.isAncestorOf(recorder))
                self.assertTrue(recorder.isVisibleTo(block))
                self.assertGreater(recorder.height(), 0)
                self.assertEqual(recorder.value, entry.value)
            return
        expected = {
            "appearance": [("Appearance", "System follows your Linux desktop's light or dark setting."
                            if sys.platform.startswith("linux") else
                            "System follows Windows' light or dark setting.")],
            "window-size": [("Settings text and controls size", "Changes the scale of the contents in this window.")],
            "language": [("Language", "Read Beamer in the system language or choose a language by its native name.")],
            "startup": [("Start Beamer when you sign in", None)],
            "tray": [("Show in tray", "With the tray hidden, closing Settings quits Beamer."
                      if self.window.tray_available else
                      "This desktop has no tray. Closing Settings quits Beamer."),
                     ("Show response time in tray", "Replaces the tray icon with the live response time in ms.")],
            "updates": [("Automatically check for updates", "Checks once a day for a newer Beamer release."),
                        ("Updates", "")],
            "support": [("Support", "Previews a safe support report; nothing is sent automatically.")],
        }
        self.assertIn(capability.key, expected)
        # Grouped App (9b8133da6) converts each PropertyRow into an OptionRow that keeps the same
        # heading and help labels; app_setting_rows names them by their untranslated titles.
        for title, help_text in expected[capability.key]:
            row = self.window.app_setting_rows[title]
            self.assertIsInstance(row, OptionRow)
            self.assertTrue(block.isAncestorOf(row))
            self.assertEqual(row.heading.text(), tr(title))
            self.assertTrue(row.heading.isVisibleTo(block))
            self.assertIs(row.heading.buddy(), row.control)
            if help_text is None:
                self.assertIs(row.help, self.window.logon_hint)
            else:
                self.assertEqual(row.help.text(), tr(help_text))
            self.assertEqual(row.help.isVisibleTo(row), bool(row.help.text()))

    def measure(self, page, width, ledger, result):
        # Grouped rows are mounted OptionRows rather than register items: measure each
        # visible row header of every record root, which carries the row's own title and help.
        scroll = ledger.parentWidget()
        while not isinstance(scroll, QScrollArea):
            scroll = scroll.parentWidget()
        for root, capability in ledger._records:
            if not root.isVisibleTo(ledger):
                continue
            if any(row['width'] == width and row['page'] == page and row['key'] == capability.key
                   for row in result):
                continue
            scroll.ensureWidgetVisible(root, 0, 0)
            self.settle()
            rows = [row for row in (root, *root.findChildren(OptionRow))
                    if isinstance(row, OptionRow) and row.header.isVisibleTo(ledger)]
            labels = []
            for row in rows:
                header = row.header
                # A row with a note in its card (App's Language, 2ce9bf73d) lets the header shrink
                # to its words; the card, header and note together keep the roomy height.
                roomy = row if getattr(row, 'notes', None) else header
                editor_switch = page == 'design' and capability.key in (
                    'shuffle', 'on-screen-rate', 'shortcut-arrival')
                self.assertGreaterEqual(roomy.height(), 42 if editor_switch else ROOMY_ROW_HEIGHT,
                                        (page, capability.key))
                self.assertGreaterEqual(header.height(), header.minimumSizeHint().height())
                self.assertLessEqual(header.width(), root.width())
                visible = [label for label in header.findChildren(QLabel)
                           if label.isVisibleTo(header) and label.text()]
                labels.extend(visible)
                for label in visible:
                    with self.subTest(page=page, width=width, capability=capability.key, text=label.text()):
                        origin = label.mapTo(header, QPoint())
                        self.assertGreaterEqual(origin.x(), 0)
                        self.assertLessEqual(origin.x() + label.width(), header.width() + 1)
                        self.assertGreaterEqual(origin.y(), 0)
                        self.assertLessEqual(origin.y() + label.height(), header.height() + 1)
                        if label.wordWrap():
                            self.assertGreaterEqual(label.height() + 1, label.heightForWidth(label.width()))
                        else:
                            self.assertGreaterEqual(label.width() + 1, label.fontMetrics().horizontalAdvance(label.text()))
                            self.assertGreaterEqual(label.height() + 1, label.fontMetrics().height())
            if page == 'app':
                self.assert_app_property_copy(capability, root)
            result.append(dict(width=width, page=page, key=capability.key,
                title=capability.title, summary=capability.description,
                rowHeight=root.height(), rowWidth=root.width(), labelCount=len(labels)))

    def test_narrow_row_fits_its_native_control_and_header(self):
        before = self.path.read_bytes()
        self.window.resize(640, 900)
        self.window.sidebar._buttons['features'].click()
        self.settle()
        ledger = self.window.features_page
        item, capability = next((item, capability) for item, capability in ledger._records
                                if capability.key == 'input-mode')
        # Grouped Keyboard and mouse (f05af31a1) mounts Input to send as an always-open group of
        # OptionRows; the record's root is that group and the native choice sits in its first row.
        self.assertIs(item, capability.controls)
        self.assertLess(item.width(), 640)
        control = self.window.input_mode_choice.view
        row = next(row for row in item.findChildren(OptionRow) if row.isAncestorOf(control))
        self.assertGreaterEqual(row.height(), row.minimumSizeHint().height())
        self.assertGreaterEqual(row.height(), ROOMY_ROW_HEIGHT)
        self.assertTrue(control.isVisibleTo(row))
        self.assertTrue(capability.controls.isAncestorOf(control))
        origin = control.mapTo(row, QPoint())
        self.assertGreaterEqual(origin.x(), 0)
        self.assertLessEqual(origin.x() + control.width(), row.width())
        self.assertGreaterEqual(origin.y(), 0)
        self.assertLessEqual(origin.y() + control.height(), row.height())
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
