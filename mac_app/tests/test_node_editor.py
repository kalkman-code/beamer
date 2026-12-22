import gc
import json
import unittest
import weakref

import AppKit
import objc

from core import crossing_designs

from core.tests.test_node_editor_model import Session
from core.tests.test_node_mode import PARENT, policy
from node_editor import NodeEditor


class NodeEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.session = Session()
        self.editor = NodeEditor(self.session)
        self.editor.peers.selectItemAtIndex_(1)
        AppKit.NSApp.sendAction_to_from_(self.editor.peers.action(), self.editor.peers.target(), self.editor.peers)
        self.assertEqual(PARENT, self.editor.draft.peer_id)

    def tearDown(self):
        self.assertFalse(self.editor.window.isVisible())
        self.editor.window.close()

    def click(self, button):
        button.performClick_(None)

    def test_manage_requires_consent_and_sends_complete_policy(self):
        self.click(self.editor.actions['manage'])
        self.assertEqual([], self.session.calls)
        self.click(self.editor.consent)
        self.click(self.editor.actions['manage'])
        self.assertEqual('manage', self.session.calls[-1][0])
        self.assertEqual(policy(), self.session.calls[-1][2])
        self.assertFalse(self.editor._checked(self.editor.consent))

    def test_refresh_preserves_unsent_edit_and_writes_nothing(self):
        self.editor.controls['resistance_px'][1].setStringValue_('321')
        for _ in range(200):
            self.editor.refresh()
        self.assertEqual('321', self.editor.controls['resistance_px'][1].stringValue())
        self.assertEqual([], self.session.calls)

    def test_unchanged_node_peers_refresh_their_menu_labels(self):
        editor = self.editor
        self.click(editor.methods['edge'])
        self.click(editor.add_route)
        target = editor._value(editor.target_peer)
        self.assertEqual(editor.peers.selectedItem().title(), 'Test computer')
        self.assertEqual(editor.target_peer.selectedItem().title(), 'Other computer')
        self.assertIn('Other computer', editor.routes.itemAtIndex_(0).title())
        for names in (('Computer 2', 'Computer 3'), ('Test computer', 'Other computer')):
            for peer, name in zip(self.session.data['peers'], names):
                peer['name'] = name
            editor.refresh()
            with self.subTest(names=names):
                self.assertEqual(editor.peers.selectedItem().title(), names[0])
                self.assertEqual(editor.target_peer.selectedItem().title(), names[1])
                self.assertIn(names[1], editor.routes.itemAtIndex_(0).title())
                self.assertEqual(editor._value(editor.peers), PARENT)
                self.assertEqual(editor._value(editor.target_peer), target)
                self.assertEqual([], self.session.calls)

    def test_dictionary_policy_round_trips_with_local_consent(self):
        expected = policy()
        designs = crossing_designs.with_override({}, PARENT, 'edge:left', {'glow_colour': 'signal'})
        self.assertTrue(designs)
        expected['values']['crossing_designs'] = designs
        self.editor.controls['crossing_designs'][1].setStringValue_(json.dumps(designs))
        self.click(self.editor.consent)
        self.click(self.editor.actions['manage'])
        self.assertEqual(expected, self.session.calls[-1][2])
        self.assertEqual({'local_consent': True}, self.session.calls[-1][3])
        self.assertFalse(self.editor._checked(self.editor.consent))

    def test_invalid_dictionary_json_never_sends_policy(self):
        for text in ('{', '[]', '{"bad": NaN}'):
            with self.subTest(text=text):
                self.editor.controls['crossing_designs'][1].setStringValue_(text)
                self.editor.consent.setState_(AppKit.NSControlStateValueOff)
                self.editor._consent_changed()
                self.click(self.editor.consent)
                self.click(self.editor.actions['manage'])
                self.assertEqual([], self.session.calls)
                self.assertTrue(self.editor.feedback.stringValue())

    def test_changed_offer_requires_new_local_consent(self):
        self.session.data['offers'] = [dict(peer_id=PARENT, generation=1, digest='first', policy=policy())]
        self.editor._select()
        self.click(self.editor.consent)
        self.session.data['offers'][0]['generation'] = 2
        self.click(self.editor.actions['accept'])
        self.assertEqual([], self.session.calls)
        self.assertIn('selection changed', self.editor.feedback.stringValue())

    def test_native_route_add_and_remove(self):
        self.click(self.editor.methods['edge'])
        self.click(self.editor.add_route)
        self.assertEqual(1, len(self.editor.draft.policy['targets']))
        self.assertEqual(1, self.editor.routes.numberOfItems())
        self.assertEqual('display-1', self.editor.draft.policy['targets'][0]['display'])

    def test_discarded_editor_is_collected_after_close(self):
        session = Session()
        with objc.autorelease_pool():
            editor = NodeEditor(session)
            editor.peers.selectItemAtIndex_(1)
            AppKit.NSApp.sendAction_to_from_(editor.peers.action(), editor.peers.target(), editor.peers)
            self.click(editor.consent)
            self.click(editor.actions['manage'])
            self.assertEqual('manage', session.calls[-1][0])
            action = editor.actions['manage'].target()
            reference = weakref.ref(editor)
            editor.window.close()
            del editor
            gc.collect()
        gc.collect()
        self.assertIsNone(reference(), 'Native action callbacks retain the discarded editor')
        calls_before = len(session.calls)
        action.fire_(None)
        self.assertEqual(calls_before, len(session.calls))


if __name__ == '__main__':
    unittest.main()
