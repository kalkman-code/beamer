import unittest

from core.tests.audio_page_fixture import switch_on_for
from core.row_descriptions import SETTINGS_ROW_HEIGHT
import os
from unittest import mock
import test_qtport_pages as fixture
from grouped_settings import SectionPanel, OptionRow
from widgets import FormRow
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

PAGES = ('mobile', 'transfers', 'audio', 'computers', 'app', 'design', 'parity')


class RemainingPages(fixture.QtPortPages):
    def setUp(self):
        switch_on_for(self, "test_retained_controls_stay_on_their_pages")
        if os.environ.get('DIRBUILD_TRACE'):
            import grouped_remaining_pages
            original = grouped_remaining_pages.apply
            def traced(owner, key, page):
                print('ADAPTER ENTER', key, flush=True)
                original(owner, key, page)
                print('ADAPTER EXIT', key, flush=True)
            self.enterContext(mock.patch.object(grouped_remaining_pages, 'apply', traced))
        super().setUp()

    def test_all_pages_retain_grouped_content_after_refresh(self):
        for key in PAGES:
            with self.subTest(page=key):
                if os.environ.get('DIRBUILD_TRACE'):
                    print('PAGE', key, flush=True)
                self.window._select_page(key)
                fixture.settle(self.app)
                page = self.window.stack.currentWidget()
                self.assertTrue(page.findChildren(SectionPanel))
                self.window._refresh_peers()
                fixture.settle(self.app)
                self.assertTrue(page.findChildren(SectionPanel))

    def test_retained_controls_stay_on_their_pages(self):
        window = self.window
        controls = {
            'mobile': (window.mobile_page.pair_button, window.mobile_page.phone_zone_enabled),
            'transfers': (window.files_page.peer, window.files_page.receive, window.files_page.maximum),
            'computers': (window.machines.pair_button, window.port_entry),
            'app': (window.language_choice, window.updates_switch, window.check_updates_button),
            'design': (window.frame_rate_choice.view,),
        }
        if hasattr(window, 'audio_page'):
            audio = window.audio_page
            controls['audio'] = (audio.local_row.play_on_combo, audio.output, audio.automatic.mic)
        for key, views in controls.items():
            window._select_page(key)
            if key == 'computers':
                window.connection_more.set_open(True)
            elif key == 'transfers':
                for disclosure in window._page_ledgers['transfers'].disclosures:
                    disclosure.set_open(True)
            fixture.settle(self.app)
            for view in views:
                with self.subTest(page=key, control=view.accessibleName()):
                    self.assertTrue(view.isVisibleTo(window.stack.currentWidget()))
                    self.assertGreater(view.width(), 0)

    def test_computers_port_field_clears_its_rule(self):
        window = self.window
        window._select_page('computers')
        window.connection_more.set_open(True)
        port = window.port_entry
        row = port.parentWidget()
        while not isinstance(row, FormRow):
            row = row.parentWidget()
        for width in (640, 1024):
            with self.subTest(width=width):
                window.resize(width, 800)
                fixture.settle(self.app)
                top = port.mapTo(row, QPoint()).y()
                self.assertGreaterEqual(top, 8)
                self.assertGreaterEqual(row.height() - top - port.height() - 1, 7)

    def test_compact_app_language_help_uses_the_card_width(self):
        window = self.window
        window.resize(640, 728)
        QTest.mouseClick(window.sidebar._buttons['app'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        row = window.app_setting_rows['Language']
        self.assertTrue(row.help.isVisibleTo(window))
        self.assertGreater(row.help.width(), row.reading.geometry().width())
        self.assertLess(row.help.heightForWidth(row.help.width()), 2 * row.help.fontMetrics().height())

    def test_one_and_five_computer_rows_keep_controls_inside(self):
        from core.tests import responder_harness
        from peers_view import PeerState
        window = self.window
        window._select_page('computers')
        for count in (1, 5):
            items = [(responder_harness.entry(bytes([70 + index]) * 16,
                                             'Synthetic workstation ' + str(index), side='right',
                                             token=responder_harness.token(70 + index)),
                      'Synthetic workstation ' + str(index), PeerState('off', 'Waiting', 'Synthetic waiting state'), 'Windows')
                     for index in range(count)]
            window.machines.set_peers(items)
            window.resize(640, 860)
            fixture.settle(self.app)
            self.assertEqual(len(window.machines.rows), count)
            for row in window.machines.rows.values():
                row.more.set_open(True)
            fixture.settle(self.app)
            for row in window.machines.rows.values():
                for view in (row.direction_choice, row.send_input, row.in_use, row.pin_address, row.remove_button):
                    rect = view.rect()
                    rect.moveTopLeft(view.mapTo(row, QPoint()))
                    self.assertGreaterEqual(rect.left(), 0)
                    self.assertLessEqual(rect.right(), row.width())

    def test_real_navigation_edit_return_and_delayed_refresh(self):
        window = self.window
        for key in PAGES:
            button = window.parity_button if key == 'parity' else window.sidebar._buttons[key]
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertEqual(window._page, key)
        QTest.mouseClick(window.sidebar._buttons['app'], Qt.MouseButton.LeftButton)
        window.stack.currentWidget().ensureWidgetVisible(window.updates_switch)
        before = window.updates_switch.isChecked()
        retained = window.updates_switch
        QTest.mouseClick(retained, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertNotEqual(retained.isChecked(), before)
        QTest.mouseClick(window.sidebar._buttons['mobile'], Qt.MouseButton.LeftButton)
        QTest.mouseClick(window.sidebar._buttons['app'], Qt.MouseButton.LeftButton)
        QTest.qWait(1050)
        window._refresh_peers()
        fixture.settle(self.app)
        self.assertEqual(window._page, 'app')
        self.assertIs(window.updates_switch, retained)
        chain = []
        view = retained
        while view is not None:
            chain.append((type(view).__name__, view.isHidden(), view.geometry().getRect()))
            view = view.parentWidget()
        self.assertTrue(retained.isVisibleTo(window.stack.currentWidget()), chain)
        self.assertNotEqual(retained.isChecked(), before)

    def test_grouped_components_at_three_widths(self):
        for width in (640, 900, 1800):
            self.window.resize(width, 860)
            for key in PAGES:
                self.window._select_page(key)
                fixture.settle(self.app)
                page = self.window.stack.currentWidget()
                panels = page.findChildren(SectionPanel)
                self.assertTrue(panels)
                for panel in panels:
                    if not panel.isVisibleTo(page):
                        continue
                    self.assertEqual(panel.title.font().pixelSize(), 15)
                    for row in panel.rows:
                        if not row.isHidden() and isinstance(row, OptionRow):
        # A note or lone control keeps its own height (no
                            # mostly empty card); it must still not be crushed below it.
                            floor = SETTINGS_ROW_HEIGHT if row.content_only is None else row.minimumSizeHint().height()
                            self.assertGreaterEqual(row.height(), floor)

    def test_mobile_pairing_open_close_and_page_return(self):
        self.window.pairing = None
        mobile = self.window.mobile_page
        QTest.mouseClick(self.window.sidebar._buttons['mobile'], Qt.MouseButton.LeftButton)
        for _ in range(2):
            QTest.mouseClick(mobile.pair_button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertTrue(self.window._pairing_open)
            self.assertTrue(self.window.pocket_pairing.cancel_button.isVisibleTo(self.window.stack.currentWidget()))
            QTest.mouseClick(self.window.pocket_pairing.cancel_button, Qt.MouseButton.LeftButton)
            fixture.settle(self.app)
            self.assertFalse(self.window._pairing_open)
            self.assertTrue(mobile.pair_button.isVisibleTo(self.window.stack.currentWidget()))
        QTest.mouseClick(mobile.pair_button, Qt.MouseButton.LeftButton)
        QTest.mouseClick(self.window.sidebar._buttons['app'], Qt.MouseButton.LeftButton)
        QTest.mouseClick(self.window.sidebar._buttons['mobile'], Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        self.assertFalse(self.window._pairing_open)
        self.assertTrue(mobile.pair_button.isVisibleTo(self.window.stack.currentWidget()))
        shortcut_notes = [label.text() for label in mobile.shortcuts_module.findChildren(QLabel)
                          if label.isVisibleTo(mobile)]
        self.assertIn('Shortcuts appear on your paired phone when you save them.', shortcut_notes)

    def test_language_action_and_search_reveal_retained_controls(self):
        window = self.window
        QTest.mouseClick(window.sidebar._buttons['app'], Qt.MouseButton.LeftButton)
        window.stack.currentWidget().ensureWidgetVisible(window.language_choice)
        QTest.keyClick(window.language_choice, Qt.Key.Key_Down)
        fixture.settle(self.app)
        self.assertTrue(window.language_note.isVisibleTo(window.stack.currentWidget()))
        self.assertTrue(window.language_relaunch.isVisibleTo(window.stack.currentWidget()))
        for key in ('app', 'computers', 'transfers'):
            entry = next(entry for entry in window.settings_filter.entries() if entry.page == key)
            window.settings_filter.open_result(entry)
            fixture.settle(self.app)
            self.assertEqual(window._page, key)

    def test_comparison_header_aligns_with_answers_at_all_widths(self):
        page = self.window.stack.widget(self.window._page_indexes['parity'])
        self.assertEqual(len(page.comparison.grouped_panels), 8)
        for width in (640, 900, 1800):
            self.window.resize(width, 860)
            self.window._select_page('parity')
            fixture.settle(self.app)
            for _feature, answers in page.comparison.rows:
                for index, answer in enumerate(answers):
                    header = page.header.systems[index]
                    actual = answer.mapTo(page, answer.rect().center()).x()
                    expected = header.mapTo(page, header.rect().center()).x()
                    self.assertAlmostEqual(actual, expected, delta=1)

    def test_phone_zone_edit_retains_control_after_refresh(self):
        mobile = self.window.mobile_page
        original = mobile._phone_zone_state
        mobile._phone_zone_state = lambda: {**original(), 'supported': True}
        mobile.refresh()
        QTest.mouseClick(self.window.sidebar._buttons['mobile'], Qt.MouseButton.LeftButton)
        retained = mobile.phone_zone_enabled
        before = retained.isChecked()
        QTest.mouseClick(retained, Qt.MouseButton.LeftButton)
        fixture.settle(self.app)
        mobile.refresh()
        self.assertIs(mobile.phone_zone_enabled, retained)
        self.assertNotEqual(retained.isChecked(), before)
        self.assertTrue(retained.isVisibleTo(self.window.stack.currentWidget()))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(RemainingPages(name) for name in RemainingPages.__dict__ if name.startswith('test_'))
