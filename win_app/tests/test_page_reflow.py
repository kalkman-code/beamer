"""Real page allocation after map, appearance and Design changes."""

import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget
import test_settings_layout_acceptance as acceptance


class PageReflowTests(unittest.TestCase):
    setUpClass = acceptance.SettingsLayoutAcceptance.__dict__['setUpClass']
    setUp = acceptance.SettingsLayoutAcceptance.setUp
    tearDown = acceptance.SettingsLayoutAcceptance.tearDown
    settle = acceptance.SettingsLayoutAcceptance.settle

    def settled(self):
        self.settle()
        QTest.qWait(150)
        self.settle()

    def assert_contains(self, parent, child):
        self.assertTrue(parent.rect().contains(child.geometry()),
                        (type(parent).__name__, parent.rect(), type(child).__name__, child.geometry()))

    def test_readiness_sharing_cells_fit_after_width_round_trips(self):
        self.window._select_page('readiness')
        for width in (480, 640, 1000, 1600, 640, 480, 1000):
            self.window.resize(width, 600)
            self.settled()
            table = self.window.same_table
            with self.subTest(width=width):
                self.assert_contains(table.parentWidget(), table)
                for row in table.findChildren(QWidget):
                    if row.property("vernier") == "same-row":
                        self.assert_contains(table, row)

    def test_crossing_subtitle_fits_with_the_arranged_map(self):
        self.window._select_page('crossing')
        subtitle = self.window.page_subtitles['crossing']
        for width, height in ((480, 600), (640, 600), (1000, 800), (480, 600)):
            self.window.resize(width, height)
            self.settled()
            with self.subTest(width=width):
                self.assertTrue(subtitle.text())
                self.assert_contains(subtitle.parentWidget(), subtitle)
            ledger = self.window.crossing_page
            if ledger.parentWidget().objectName() == 'page_column':
                self.assert_contains(ledger.parentWidget(), ledger)

    def test_design_document_contains_ledger_after_moment_and_pin_changes(self):
        self.window._select_page('design')
        ledger = self.window._page_ledgers['design']
        for width, height in ((480, 600), (1000, 800), (640, 600), (1600, 1000), (480, 600)):
            self.window.resize(width, height)
            for moment in ('crossing', 'switch', 'shake', 'crossing'):
                self.window.design_moment_choice.set_value(moment)
                self.window._design_moment_changed(moment)
                self.settled()
                with self.subTest(width=width, height=height, moment=moment):
                    self.assert_contains(ledger.parentWidget(), ledger)

    def test_crossing_vm_display_fits_after_other_pages_and_width_changes(self):
        for width in (480, 640):
            self.window.resize(width, 600)
            for key in self.page_keys:
                self.window._select_page(key)
                self.settled()
                if key == 'crossing':
                    ledger = self.window.crossing_page
                    for state in ('default', 'advanced', 'extras'):
                        ledger.show_advanced_edges(state == 'advanced')
                        ledger.show_extras(state == 'extras')
                        self.settled()
                        vm = self.window.display_peer_module
                        # VM screen lives in the Advanced edges deck as a collapsed disclosure.
                        if state == 'advanced' and not ledger.vm_disclosure.is_open:
                            QTest.mouseClick(ledger.vm_disclosure.button, Qt.MouseButton.LeftButton)
                            self.settled()
                        with self.subTest(width=width, state=state):
                            if state == 'advanced':
                                self.assertTrue(vm.isVisibleTo(self.window))
                                self.assert_contains(vm.parentWidget(), vm)
                                layout = vm.parentWidget().layout()
                                item = layout.itemAt(layout.indexOf(vm))
                                self.assertGreaterEqual(item.heightForWidth(vm.width()), vm.minimumHeight())
                    ledger.show_extras(False)
