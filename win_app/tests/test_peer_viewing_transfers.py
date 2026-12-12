"""Existing peer viewing controls keep identity and invalidate former layout items."""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLayout
import shiboken6

import machines_win
import theme


def former_slot(control):
    parent = control.parentWidget()
    if parent is not None:
        for layout in parent.findChildren(QLayout):
            index = layout.indexOf(control)
            if index >= 0:
                return layout, layout.itemAt(index)
    return None


class PeerViewingTransfers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def make_row(self):
        self.callbacks = [Mock() for _ in range(5)]
        self.view_screen = Mock()
        row = machines_win.PeerRow('synthetic-token', *self.callbacks,
            on_screen_view=self.view_screen, screen_view_info=lambda _peer: (True, False))
        self.addCleanup(row.deleteLater)
        return row

    def tearDown(self):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def refresh(self, row, phone):
        row.refresh(dict(id='synthetic-peer', port=0 if phone else 24820,
                         platform='ios' if phone else 'windows', host='192.0.2.20',
                         send=True, allow_drive=True, in_use=True),
                    'Synthetic peer', SimpleNamespace(tone='off', word='Waiting', detail='Waiting.'),
                    'iPhone' if phone else 'Windows')

    def assert_retained_viewing_action(self, row, control):
        self.assertIs(row.screen_view, control)
        self.assertTrue(shiboken6.isValid(control))
        self.assertTrue(row._computer_actions.isAncestorOf(control))
        row.screen_view.click()
        self.view_screen.assert_called_once_with('synthetic-peer')

    def test_initial_computer_compaction_keeps_original_viewing_controls(self):
        row = self.make_row()
        control = row.screen_view
        self.refresh(row, False)
        self.assert_retained_viewing_action(row, control)

    def test_initial_computer_compaction_invalidates_the_existing_repair_item(self):
        row = self.make_row()
        control = row.repair_button
        layout, item = former_slot(control)
        self.refresh(row, False)
        self.assertIs(row.repair_button, control)
        self.assertTrue(row._computer_secondary.isAncestorOf(control))
        self.assertEqual(layout.indexOf(control), -1)
        self.assertFalse(shiboken6.isValid(item), 'Re-pair retained its former native item')
        self.assertTrue(shiboken6.isValid(control))

    def test_phone_to_computer_refresh_invalidates_existing_viewing_items(self):
        row = self.make_row()
        control = row.screen_view
        self.refresh(row, True)
        layout, item = former_slot(control)
        self.refresh(row, False)
        self.assert_retained_viewing_action(row, control)
        self.assertEqual(layout.indexOf(control), -1)
        observations = [dict(control='screen_view', previous_layout=type(layout).__name__, old_item_valid=shiboken6.isValid(item))]
        print(json.dumps(dict(peer_viewing_transfers=observations)), flush=True)
        self.assertTrue(all(not item['old_item_valid'] for item in observations), observations)
