"""Cross-page search and keyboard routing with a minimal real Qt page."""
import copy
from types import SimpleNamespace as NS
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import settings_filter
import tokens


class SettingsFilterPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def search(self):
        window = QWidget()
        outer = QVBoxLayout(window)
        window.sidebar = QWidget()
        sidebar_layout = QVBoxLayout(window.sidebar)
        sidebar_layout.addWidget(QLabel("Navigation"))
        outer.addWidget(window.sidebar)
        pane = QVBoxLayout()
        outer.addLayout(pane)
        window.stack = QStackedWidget()
        pane.addWidget(window.stack)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("Connection settings"))
        layout.addWidget(QPushButton("Wake this computer"))
        window.stack.addWidget(page)
        window.page_choice = QComboBox()
        window.page_choice.addItem("App", "app")
        window._page, window._page_indexes, window._page_ledgers = "app", {"app": 0}, {}
        window._cancel_outgoing_capability_recorders = Mock()
        arrange = QPushButton(window)
        arrange.setCheckable(True)
        window.crossing_page = NS(sections={}, showing_extras=False, arranging=False, arrange_button=arrange)
        window.crossing_page.show_extras = lambda shown: setattr(window.crossing_page, 'showing_extras', shown)
        window._profile_viewed, window._chosen = None, 'synthetic-peer'
        window.atlas_canvas = NS(selected='synthetic-peer')
        window._edit_profile_machine = lambda peer: setattr(window, '_profile_viewed', peer)
        window.display_size_machine = QComboBox(window)
        window.display_size_machine.addItem('This computer', 'synthetic-local')
        action_draft = NS(state=dict(
            choices=dict(selection='synthetic-action', display='synthetic-display', action='desktop', shape='edge',
                         edge='right', corner='top_left', target='synthetic-peer', destination='next',
                         ssh_peer='synthetic-peer', continuation=''),
            numbers=dict(start=10, end=90, desktop=2, numbered_slot=3), rect=[10, 20, 300, 200],
            enabled=True, checked=False, hotkey='alt+f18', fields=dict(ssh_entry='synthetic-host', ssh_user='tester')))
        action_draft.navigation_state = lambda: copy.deepcopy(action_draft.state)
        action_draft.restore_navigation_state = lambda state: setattr(action_draft, 'state', copy.deepcopy(state))
        window.local_actions_module = action_draft
        window.shortcut_customiser = NS(refresh=Mock(), rows={})
        def select(key):
            window._page = key
            window.stack.setCurrentWidget(page)
        window._select_page = select
        search = settings_filter.SettingsFilter(window, pane)
        self.addCleanup(window.close)
        self.addCleanup(window.deleteLater)
        return window, page, search

    def test_query_updates_the_scoped_field_and_clear_restores_page(self):
        window, page, search = self.search()
        self.assertEqual(search.header_rule.height(), 1)
        search.set_query("wake")
        self.assertEqual([field.text() for field in search.fields], ["wake"])
        self.assertFalse(window.sidebar.findChildren(settings_filter.QLineEdit))
        self.assertEqual([entry.title for entry in search.matches], ["Wake this computer"])
        self.assertIs(window.stack.currentWidget(), search.results)
        search.set_query("  ")
        self.assertEqual(search.matches, [])
        self.assertIs(window.stack.currentWidget(), page)

    def test_search_header_keeps_its_height_when_the_minimum_window_changes_page(self):
        window, _page, search = self.search()
        window.setMinimumSize(640, 540)
        window.resize(window.minimumSize())
        holder = search.holders[0]
        search.page_changed('overview')
        height = holder.sizeHint().height()
        for page in ('features', 'design', 'computers', 'overview'):
            with self.subTest(page=page):
                search.page_changed(page)
                self.assertEqual(holder.sizeHint().height(), height)

    def test_search_field_edges_match_the_page_column_at_minimum_width(self):
        window, page, search = self.search()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.resize(640, 540)
        column_parent = QWidget(page)
        column_layout = QHBoxLayout(column_parent)
        column_layout.setContentsMargins(0, 0, 0, 0)
        page.layout().addWidget(column_parent)
        column = QWidget(column_parent)
        column.setObjectName('page_column')
        column.setProperty('grouped_page', False)
        page.column_fit = NS(column=column)
        column_layout.setContentsMargins(0, 0, 16, 0)
        column_layout.addStretch(1)
        column_layout.addWidget(column)
        column_layout.addStretch(1)
        window.show()
        self.app.processEvents()
        expected = max(1, round(window.stack.width() - 16 - 2 * tokens.PAGE_INSET))
        column.setFixedWidth(expected)
        self.app.processEvents()
        search.page_changed('app')
        self.app.processEvents()
        field_left = search.fields[0].mapTo(window, QPoint(0, 0)).x()
        column_left = column.mapTo(window, QPoint(0, 0)).x()
        self.assertEqual(search.fields[0].width(), column.width())
        self.assertEqual(field_left, column_left)

    def test_keyboard_return_opens_selected_match_and_escape_clears_search(self):
        window, page, search = self.search()
        search.set_query("wake")
        with patch.object(search, "open_result") as open_result:
            event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
            self.assertTrue(search.eventFilter(search.list, event))
            open_result.assert_called_once_with(search.matches[0])
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        self.assertTrue(search.eventFilter(search.fields[0], event))
        self.assertEqual(search.query, "")
        self.assertIs(window.stack.currentWidget(), page)

    def test_opening_match_keeps_query_and_returns_to_owning_page(self):
        window, page, search = self.search()
        search.set_query("wake")
        entry = search.matches[0]
        with patch.object(settings_filter.QTimer, "singleShot") as reveal:
            search.open_result(entry)
        self.assertEqual(search.query, "wake")
        self.assertIs(window.stack.currentWidget(), page)
        self.assertEqual(window._page, "app")
        self.assertEqual(reveal.call_args.args[0], 0)

    def test_grouped_content_result_reveals_its_button_without_a_control_slot(self):
        from grouped_settings import OptionRow

        window, page, search = self.search()
        button = QPushButton('Choose input mode')
        row = OptionRow('Input to send', content=button)
        page.layout().addWidget(row)
        cap = NS(key='input-mode', title='Input to send', description='', controls=row)
        ledger = QWidget(page)
        ledger._records, ledger.select = [(row, cap)], Mock()
        window._page_ledgers['app'] = ledger
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        window.show()
        QApplication.setActiveWindow(window)
        self.app.processEvents()
        search.set_query('Input to send')
        entry = next(entry for entry in search.matches if entry.key == 'input-mode')
        self.assertIsNone(row.control)
        search.open_result(entry)
        for _ in range(8):
            self.app.processEvents()
        self.assertEqual(search.query, 'Input to send')
        self.assertIs(window.stack.currentWidget(), page)
        self.assertTrue(button.hasFocus())

    def test_newer_result_on_the_same_page_cancels_pending_focus(self):
        window,page,search=self.search()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen,True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating,True)
        window.show()
        self.app.processEvents()
        search.set_query('wake')
        entry=search.matches[0]
        target=search.targets[(entry.page,entry.key)][0]
        with patch.object(settings_filter.QTimer,'singleShot') as queued:
            search.open_result(entry)
            queued.call_args.args[-1]()
            pending_focus=queued.call_args.args[-1]
            search.set_query('connection')
            search.open_result(search.matches[0])
            with patch.object(target,'setFocus') as focus:
                pending_focus()
            focus.assert_not_called()

    def test_leaving_and_returning_to_a_page_cancels_pending_focus(self):
        window,page,search=self.search()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen,True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating,True)
        window.show()
        self.app.processEvents()
        search.set_query('wake')
        entry=search.matches[0]
        target=search.targets[(entry.page,entry.key)][0]
        with patch.object(settings_filter.QTimer,'singleShot') as queued:
            search.open_result(entry)
            queued.call_args.args[-1]()
            pending_focus=queued.call_args.args[-1]
            other=QWidget()
            window.stack.addWidget(other)
            window.stack.setCurrentWidget(other)
            window.stack.setCurrentWidget(page)
            with patch.object(target,'setFocus') as focus:
                pending_focus()
            focus.assert_not_called()
