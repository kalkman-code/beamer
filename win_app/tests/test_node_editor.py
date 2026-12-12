import copy
import json
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QWindowStateChangeEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core.tests.test_node_editor_model import Session
from core.tests.test_node_mode import PARENT, policy
from core.tests import test_node_integration as integration
from core import crossing_designs
from node_editor import NodeEditor
import platform_parts


class NodeEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.session = Session()
        self.editor = NodeEditor(self.session)
        QTest.keyClick(self.editor.peers, Qt.Key.Key_Down)
        self.app.processEvents()
        self.assertEqual(PARENT, self.editor.draft.peer_id)

    def tearDown(self):
        self.assertFalse(self.editor.isVisible())
        self.editor.timer.stop()
        self.editor.close()
        self.editor.deleteLater()
        self.app.processEvents()

    def click(self, button):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.app.processEvents()

    def test_open_select_and_refresh_never_write(self):
        self.assertEqual([], self.session.calls)
        self.editor.controls['resistance_px'].setFocus()
        QTest.keyClick(self.editor.controls['resistance_px'], Qt.Key.Key_Up)
        for _ in range(200):
            self.editor.refresh()
        self.assertEqual(121, self.editor.controls['resistance_px'].value())
        self.assertEqual([], self.session.calls)

    def test_unchanged_node_peers_refresh_their_menu_labels(self):
        editor = self.editor
        editor.methods['edge'].setChecked(True)
        editor.add_route.click()
        target = editor.target_peer.currentData()
        self.assertEqual(editor.peers.currentText(), 'Test computer')
        self.assertEqual(editor.target_peer.currentText(), 'Other computer')
        self.assertIn('Other computer', editor.routes.item(0).text())
        for names in (('Computer 2', 'Computer 3'), ('Test computer', 'Other computer')):
            for peer, name in zip(self.session.data['peers'], names):
                peer['name'] = name
            editor.refresh()
            with self.subTest(names=names):
                self.assertEqual(editor.peers.currentText(), names[0])
                self.assertEqual(editor.target_peer.currentText(), names[1])
                self.assertIn(names[1], editor.routes.item(0).text())
                self.assertEqual(editor.peers.currentData(), PARENT)
                self.assertEqual(editor.target_peer.currentData(), target)
                self.assertEqual([], self.session.calls)

    def test_hidden_editor_has_zero_refresh_callbacks_and_reopen_reconciles(self):
        calls = []
        self.editor.timer.timeout.connect(lambda: calls.append('tick'))
        self.assertFalse(self.editor.timer.isActive())
        self.editor.show()
        self.app.processEvents()
        self.assertTrue(self.editor.timer.isActive())
        self.editor.close()
        self.app.processEvents()
        self.assertFalse(self.editor.timer.isActive())
        QTest.qWait(1100)
        self.assertEqual([], calls)
        self.session.data['offers'] = [dict(peer_id=PARENT, generation=1, digest='new', policy=policy())]
        self.editor.show()
        self.app.processEvents()
        self.assertTrue(self.editor.actions['accept'].isEnabled())
        self.editor.hide()
        self.assertFalse(self.editor.timer.isActive())

    def test_minimised_editor_stops_and_restore_restarts(self):
        self.editor.show()
        self.app.processEvents()
        if platform_parts.WAYLAND:
            # Wayland never reports minimised state to the client, so drive the state change the
            # editor reacts to when a desktop that does report it minimises and restores Beamer.
            self.assertTrue(self.editor.timer.isActive())
            with patch.object(self.editor, 'isMinimized', return_value=True):
                QApplication.sendEvent(self.editor, QWindowStateChangeEvent(Qt.WindowState.WindowNoState))
                self.assertFalse(self.editor.timer.isActive())
            QApplication.sendEvent(self.editor, QWindowStateChangeEvent(Qt.WindowState.WindowMinimized))
        else:
            self.editor.showMinimized()
            self.app.processEvents()
            self.assertFalse(self.editor.timer.isActive())
            self.editor.showNormal()
        self.app.processEvents()
        self.assertTrue(self.editor.timer.isActive())
        self.editor.hide()

    def test_manage_requires_consent_and_sends_complete_visible_draft(self):
        self.click(self.editor.actions['manage'])
        self.assertEqual([], self.session.calls)
        self.click(self.editor.consent)
        self.click(self.editor.actions['manage'])
        self.assertEqual('manage', self.session.calls[-1][0])
        self.assertEqual(policy(), self.session.calls[-1][2])
        self.assertFalse(self.editor.consent.isChecked())

    def test_selection_switch_clears_consent(self):
        self.click(self.editor.consent)
        QTest.keyClick(self.editor.peers, Qt.Key.Key_Down)
        self.app.processEvents()
        self.assertFalse(self.editor.consent.isChecked())
        self.click(self.editor.actions['manage'])
        self.assertEqual([], self.session.calls)

    def test_dictionary_policy_round_trips_with_local_consent(self):
        expected = policy()
        designs = crossing_designs.with_override({}, PARENT, 'edge:left', {'glow_colour': 'signal'})
        self.assertTrue(designs)
        expected['values']['crossing_designs'] = designs
        self.editor.controls['crossing_designs'].setText(json.dumps(designs))
        self.click(self.editor.consent)
        self.click(self.editor.actions['manage'])
        self.assertEqual(expected, self.session.calls[-1][2])
        self.assertEqual({'local_consent': True}, self.session.calls[-1][3])
        self.assertFalse(self.editor.consent.isChecked())

    def test_invalid_dictionary_json_never_sends_policy(self):
        for text in ('{', '[]', '{"bad": NaN}'):
            with self.subTest(text=text):
                self.editor.controls['crossing_designs'].setText(text)
                self.editor.consent.setChecked(False)
                self.click(self.editor.consent)
                self.click(self.editor.actions['manage'])
                self.assertEqual([], self.session.calls)
                self.assertTrue(self.editor.feedback.text())

    def test_offer_acceptance_is_local_and_replacement_requires_review(self):
        self.session.data['offers'] = [dict(peer_id=PARENT, generation=1, digest='first', policy=policy())]
        self.editor._select()
        self.click(self.editor.consent)
        self.session.data['offers'][0]['generation'] = 2
        self.click(self.editor.actions['accept'])
        self.assertEqual([], self.session.calls)
        self.assertIn('selection changed', self.editor.feedback.text())
        self.click(self.editor.consent)
        self.click(self.editor.consent)
        self.click(self.editor.actions['accept'])
        self.assertEqual('accept', self.session.calls[-1][0])

    def test_route_add_remove_updates_complete_policy(self):
        self.click(self.editor.methods['edge'])
        self.click(self.editor.add_route)
        self.assertEqual(1, self.editor.routes.count())
        self.assertEqual('display-1', self.editor.draft.policy['targets'][0]['display'])
        self.editor.routes.setCurrentRow(0)
        self.editor._remove_route()
        self.assertEqual([], self.editor.draft.policy['targets'])

    def test_production_offer_is_read_only_and_accepts_only_after_a_local_click(self):
        harness = integration.NodeIntegrationTests()
        harness.pair()
        child = integration.HERE
        before = copy.deepcopy(harness.documents[child])
        harness.sessions[PARENT].request_parent(child, policy(), local_consent=True)
        harness.drain()
        self.assertEqual(before, harness.documents[child])
        editor = NodeEditor(harness.sessions[child])
        try:
            QTest.keyClick(editor.peers, Qt.Key.Key_Down)
            self.app.processEvents()
            self.assertFalse(editor.controls['resistance_px'].isEnabled())
            self.click(editor.actions['accept'])
            self.assertEqual(before, harness.documents[child])
            self.click(editor.consent)
            self.click(editor.actions['accept'])
            harness.drain()
            self.assertEqual('active', harness.documents[child]['node_mode']['status'])
            self.assertEqual('active', harness.documents[PARENT]['node_children'][child]['status'])
            self.assertEqual(before['crossing']['media_policy'], harness.documents[child]['crossing']['media_policy'])
        finally:
            editor.timer.stop()
            editor.close()
            editor.deleteLater()
            self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
