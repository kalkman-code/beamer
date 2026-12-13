"""Parity subpage uses the same Qt route on Windows and Linux."""

import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QAbstractButton, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget, QLabel

import test_settings_ledger as ledger_fixture
import kvm_bridge_win
import pages_win
from core.tests.audio_page_fixture import switch_on_for
from core import support_matrix


class ParityRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_button_and_back_traverse_shared_subpage(self):
        stack = QStackedWidget()
        stack.resize(640, 700)
        app_page = QWidget()
        app_layout = QVBoxLayout(app_page)
        app_index = stack.addWidget(app_page)
        fixture = SimpleNamespace(stack=stack, _page_indexes={"app": app_index})
        def shell(*_args):
            widget = QWidget()
            return widget, QVBoxLayout(widget)
        fixture._page_shell = shell
        fixture._select_page = lambda key: stack.setCurrentIndex(fixture._page_indexes[key])
        kvm_bridge_win.WindowsApplication._mount_parity_page(fixture, app_layout)
        stack.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        stack.show()
        self.app.processEvents()
        QTest.mouseClick(fixture.parity_button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(stack.currentIndex(), fixture._page_indexes["parity"])
        self.assertTrue(fixture.parity_back.isVisible())
        labels = {label.text() for label in stack.currentWidget().findChildren(QLabel)}
        self.assertTrue(set(support_matrix.SYSTEMS).issubset(labels))
        self.assertTrue({title for title, _states in support_matrix.MATRIX
                         if support_matrix.is_shown(title)}.issubset(labels))
        self.assertIn('Platform-specific features', labels)
        self.assertTrue(set(support_matrix.PLATFORM_FEATURES).issubset(labels))
        QTest.mouseClick(fixture.parity_back, Qt.MouseButton.LeftButton)
        self.assertEqual(stack.currentIndex(), app_index)
        stack.close()
        stack.deleteLater()
        self.app.processEvents()


class ApplicationAudioRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ledger_fixture.SettingsLedgerJourneys.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        ledger_fixture.SettingsLedgerJourneys.tearDownClass.__func__(cls)

    def setUp(self):
        switch_on_for(self, "test_audio_page_and_parity_are_reachable")
        ledger_fixture.SettingsLedgerJourneys.setUp(self)

    tearDown = ledger_fixture.SettingsLedgerJourneys.tearDown
    settle = ledger_fixture.SettingsLedgerJourneys.settle

    def test_audio_page_and_parity_are_reachable(self):
        self.enterContext(mock.patch.object(self.window.audio_service, 'snapshot',
                                            return_value=dict(available=True)))
        self.window._select_page("audio")
        self.app.processEvents()
        self.assertEqual(self.window._page, "audio")
        self.assertTrue(self.window.audio_page.isVisible())
        self.assertTrue(self.window.audio_page.local_row.play_on_combo.isVisible())
        self.assertTrue(self.window.audio_page.output.isVisible())
        self.assertEqual(self.window.stack.currentWidget().verticalScrollBar().value(), 0)
        self.assertFalse(self.window.audio_page.more.is_open)
        self.assertFalse(self.window.audio_page.automatic.toggle.isVisible())
        self.window.audio_page.open_more()
        self.app.processEvents()
        self.assertTrue(self.window.audio_page.automatic.toggle.isVisible())
        self.assertTrue(self.window.audio_page.automatic.toggle.isEnabled())
        self.assertTrue(self.window.audio_page.automatic.toggle.isChecked())
        self.assertFalse(self.window.audio_page.automatic.mic.isChecked())
        self.window._select_page("app")
        QTest.mouseClick(self.window.parity_button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(self.window._page, "parity")
        QTest.mouseClick(self.window.parity_back, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window._page, "app")

    def test_only_subpages_have_a_back_button(self):
        window = self.window

        def back_buttons():
            return [button for button in window.findChildren(QAbstractButton)
                    if button.isVisibleTo(window) and
                    (button.text() == 'Back' or button.text().startswith('Back to '))]

        for key in pages_win.KEYS:
            QTest.mouseClick(window.sidebar._buttons[key], Qt.MouseButton.LeftButton)
            self.settle()
            self.assertEqual(window._page, key)
            self.assertEqual(back_buttons(), [], key)
        QTest.mouseClick(window.parity_button, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertEqual(back_buttons(), [window.parity_back])
        QTest.mouseClick(window.parity_back, Qt.MouseButton.LeftButton)
        self.assertEqual(window._page, 'app')
        self.assertEqual(back_buttons(), [])

        QTest.mouseClick(window.sidebar._buttons['computers'], Qt.MouseButton.LeftButton)
        QTest.mouseClick(window.machines.pair_button, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertEqual(back_buttons(), [])
        for key in ('code', 'address'):
            QTest.mouseClick(window.sheet.method_buttons[key], Qt.MouseButton.LeftButton)
            self.settle()
            self.assertEqual(back_buttons(), [window.sheet.back_button])
            QTest.mouseClick(window.sheet.back_button, Qt.MouseButton.LeftButton)
            self.settle()
            self.assertTrue(window.sheet.choose_box.isVisible())
            self.assertEqual(back_buttons(), [])

    def test_footer_matches_window_close_with_each_tray_state(self):
        window = self.window
        for available, visible in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(available=available, visible=visible), mock.patch.object(
                    QSystemTrayIcon, 'isSystemTrayAvailable', return_value=available), mock.patch.object(
                    window.tray, 'isVisible', return_value=visible):
                expected = pages_win.FOOTER_TRAY if available and visible else pages_win.FOOTER_QUIT
                for name in pages_win.KEYS:
                    QTest.mouseClick(window.sidebar._buttons[name], Qt.MouseButton.LeftButton)
                    if name == 'overview':
                        self.assertEqual(window.footer_note.text(), '')
                        self.assertTrue(window.footer_note.isHidden() or window.footer_note.parentWidget().isHidden())
                    else:
                        self.assertTrue(window.footer_note.text().endswith(expected), window.footer_note.text())
                QTest.mouseClick(window.parity_button, Qt.MouseButton.LeftButton)
                self.assertTrue(window.footer_note.text().endswith(expected))
                event = QCloseEvent()
                with mock.patch.object(window, 'quit') as quit_app, mock.patch.object(window, 'hide') as hide:
                    window.closeEvent(event)
                self.assertEqual(event.isAccepted(), not (available and visible))
                self.assertEqual(quit_app.called, not (available and visible))
                self.assertEqual(hide.called, available and visible)

    def test_unpaired_mobile_hides_the_transfers_link(self):
        window = self.window
        with mock.patch.object(window.mobile_page, '_has_paired', return_value=False):
            QTest.mouseClick(window.sidebar._buttons['mobile'], Qt.MouseButton.LeftButton)
            self.settle()
            self.assertFalse(window.mobile_page.transfers_link.isVisible())


if __name__ == "__main__":
    unittest.main()
