import copy
import unittest

from core import node_mode
from core.node_editor_model import EditorDraft, LABELS
from core.tests.test_node_mode import PARENT, OTHER, policy


class Session:
    def __init__(self):
        self.data = dict(role='full', peers=[
            dict(id=PARENT, name='Test computer', online=True, displays=['display-1']),
            dict(id=OTHER, name='Other computer', online=True, displays=['display-2'])],
            children=[], offers=[], local_policy=policy(), displays=['display-1'])
        self.calls = []

    def editor_view(self):
        return copy.deepcopy(self.data)

    def request_parent(self, peer, policy, **kwargs):
        self.calls.append(('manage', peer, copy.deepcopy(policy), kwargs))

    def accept_offer(self, peer, **kwargs):
        self.calls.append(('accept', peer, kwargs))

    def propose(self, peer, policy, **kwargs):
        self.calls.append(('apply', peer, copy.deepcopy(policy), kwargs))

    def release_child(self, peer):
        self.calls.append(('release', peer))


class EditorModelTests(unittest.TestCase):
    def setUp(self):
        self.session = Session()
        self.editor = EditorDraft(self.session)
        self.editor.select(PARENT)

    def test_every_managed_value_has_a_human_label_and_draft_is_isolated(self):
        self.assertEqual(set(self.editor.policy['values']), set(LABELS))
        self.editor.set_value('resistance_px', 333)
        self.assertEqual(120, self.session.data['local_policy']['values']['resistance_px'])
        self.editor.refresh()
        self.assertEqual(333, self.editor.policy['values']['resistance_px'])

    def test_offer_replacement_invalidates_local_consent(self):
        self.session.data['offers'] = [dict(peer_id=PARENT, generation=1, digest='first', policy=policy())]
        self.editor.select(PARENT)
        identity = self.editor.selection_identity()
        self.session.data['offers'][0]['generation'] = 2
        with self.assertRaisesRegex(node_mode.PolicyRejected, 'selection changed'):
            self.editor.perform('accept', consent=True, identity=identity)
        self.assertEqual([], self.session.calls)

    def test_same_generation_offer_change_invalidates_local_consent(self):
        self.session.data['offers'] = [dict(peer_id=PARENT, generation=1, policy=policy())]
        self.editor.select(PARENT)
        identity = self.editor.selection_identity()
        self.session.data['offers'][0]['policy']['values']['resistance_px'] = 444
        with self.assertRaises(node_mode.PolicyRejected):
            self.editor.perform('accept', consent=True, identity=identity)
        self.assertEqual([], self.session.calls)
        with self.assertRaisesRegex(node_mode.PolicyRejected, 'Choose this computer again'):
            self.editor.perform('accept', consent=True, identity=self.editor.selection_identity())

    def test_every_action_requires_bound_explicit_consent(self):
        for action in ('manage', 'accept', 'apply', 'release'):
            with self.subTest(action=action), self.assertRaises(node_mode.PolicyRejected):
                self.editor.perform(action, consent=False, identity=self.editor.selection_identity())
        self.assertEqual([], self.session.calls)
        self.editor.perform('manage', consent=True, identity=self.editor.selection_identity())
        self.assertEqual('manage', self.session.calls[-1][0])
        self.assertEqual({'local_consent': True}, self.session.calls[-1][-1])

    def test_local_accept_passes_the_exact_reviewed_offer_to_the_runtime(self):
        self.session.data['offers'] = [dict(peer_id=PARENT, generation=7, revision=1, policy=policy())]
        self.editor.select(PARENT)
        self.editor.perform('accept', consent=True, identity=self.editor.selection_identity())
        self.assertEqual({'local_consent': True, 'expected': dict(generation=7, revision=1,
            digest=node_mode.policy_digest(policy()))}, self.session.calls[-1][-1])

    def test_complete_policy_validation_precedes_send(self):
        self.editor.policy['values'].pop('media_policy')
        with self.assertRaises(node_mode.PolicyRejected):
            self.editor.perform('manage', consent=True, identity=self.editor.selection_identity())
        self.assertEqual([], self.session.calls)

    def test_route_addition_validates_and_bad_route_keeps_the_draft(self):
        self.editor.add_target(OTHER, 'display-1', 'left', ['edge'])
        original = copy.deepcopy(self.editor.policy)
        with self.assertRaises(node_mode.PolicyRejected):
            self.editor.add_target(OTHER, 'display-1', 'right', ['edge'])
        self.assertEqual(original, self.editor.policy)

    def test_child_status_separates_acknowledged_and_desired(self):
        self.session.data['children'] = [dict(id=PARENT, status='active', revision=2,
                                            desired_revision=4, policy=policy())]
        self.editor.select(PARENT)
        self.assertIn('Acknowledged revision 2', self.editor.status())
        self.assertIn('desired revision 4', self.editor.status())

    def test_missing_display_requirements_stay_visible_and_offer_uses_local_facts(self):
        self.editor.policy['displays'] = ['missing']
        self.assertIn(('missing', 'Unavailable display'), self.editor.required_displays())
        self.session.data['offers'] = [dict(peer_id=PARENT, generation=1, policy=policy())]
        self.session.data['displays'] = ['local-only']
        self.editor.select(PARENT)
        self.assertEqual([('local-only', 'local-only')], self.editor.displays())

    def test_route_can_return_to_the_parent_computer(self):
        self.session.data['machine_id'] = 'this-parent'
        self.editor.refresh()
        self.assertIn(('this-parent', 'This computer'), self.editor.target_peers())


if __name__ == '__main__':
    unittest.main()
