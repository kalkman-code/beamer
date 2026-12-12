from pathlib import Path
import tempfile
import unittest
import uuid

from core import beam_review
from core.beam_editor import FlowEditor
from core.beam_store import BeamStore, StoreError


OWNER = 'AQEBAQEBAQEBAQEBAQEBAQ'


class BeamReviewTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = BeamStore(Path(self.directory.name) / 'beam.json', OWNER)
        self.set_id = str(uuid.uuid4())
        self.action_id = str(uuid.uuid4())
        self.store.create_set(self.set_id, 'Private', private=True)
        draft_id = self.store.local_put(
            self.set_id, self.action_id, 'circle',
            {'version': 1, 'name': 'Reviewed', 'steps': [{'kind': 'key', 'key': 'space'}]},
            base_revision=0, base_collection_revision=self.store.collection_revision,
        )
        self.store.approve_draft(draft_id)

    def test_run_review_requires_current_enabled_reviewed_complete_action(self):
        review = beam_review.capture_run_review(self.store, self.set_id, self.action_id)
        self.assertTrue(beam_review.matches_run_review(self.store, review))
        self.assertEqual(review['action_id'], self.action_id)
        self.assertEqual(review['content_hash'], self.store.get_action(self.set_id, self.action_id)['content_hash'])

        self.store.local_put(
            self.set_id, self.action_id, 'circle',
            {'version': 1, 'name': 'Changed', 'steps': [{'kind': 'key', 'key': 'space'}]},
            base_revision=review['revision'], base_collection_revision=self.store.collection_revision,
        )
        self.assertFalse(beam_review.matches_run_review(self.store, review))

    def test_draft_review_rejects_replacement_after_consent_snapshot(self):
        action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(
            self.set_id, action_id, 'circle',
            {'version': 1, 'name': 'Before consent', 'steps': [{'kind': 'key', 'key': 'space'}]},
            base_revision=0, base_collection_revision=self.store.collection_revision,
        )
        reviewed = self.store.get_draft(draft_id)
        reviewed_hash = beam_review.beam.content_hash(reviewed['action'], reviewed['bindings'])
        replacement_action = {'version': 1, 'name': 'Changed during consent',
                              'steps': [{'kind': 'key', 'key': 'enter'}]}
        self.store.replace_local_draft(draft_id, reviewed, 'circle', replacement_action)

        result = self.store.approve_draft(
            draft_id, expected_draft=reviewed, expected_hash=reviewed_hash,
        )

        self.assertEqual('stale', result['status'])
        self.assertIsNone(self.store.get_action(self.set_id, action_id))
        current = self.store.get_draft(draft_id)
        self.assertEqual(replacement_action, current['action'])
        self.assertFalse(current['enabled'])

    def test_owner_grant_projection_is_detached_and_peer_scoped(self):
        peer = 'AgICAgICAgICAgICAgICAg'
        self.store.pair_peer(peer)
        self.store.set_peer_grants(peer, self.set_id, read=True, run=True, edit=False,
                                   run_hashes=[self.store.get_action(self.set_id, self.action_id)['content_hash']])
        grants = beam_review.owner_grants(self.store)
        self.assertEqual([peer], [item['peer_id'] for item in grants])
        self.assertTrue(grants[0]['sets'][self.set_id]['run'])
        grants[0]['sets'][self.set_id]['run'] = False
        self.assertTrue(beam_review.owner_grants(self.store)[0]['sets'][self.set_id]['run'])

    def test_binding_requirements_include_nested_branches_and_predicates(self):
        action = {'version': 1, 'name': 'Nested', 'steps': [
            {'kind': 'if', 'condition': {'kind': 'frontmost_app', 'is': 'editor'},
             'then': [{'kind': 'open_app', 'binding': 'editor'}],
             'else': [{'kind': 'open_file', 'binding': 'document'},
                      {'kind': 'move', 'display': 'screen', 'x': 1, 'y': 2, 'app': 'editor'}]},
        ]}
        self.assertEqual({'document': 'file', 'editor': 'app', 'screen': 'display'},
                         beam_review.required_bindings(action))

    def test_new_empty_editor_has_no_required_bindings(self):
        self.assertEqual({}, beam_review.required_bindings(FlowEditor().action))

    def test_empty_editor_binding_discovery_still_validates_the_action_schema(self):
        for changes in ({'version': 2}, {'name': ''}, {'extra': True}, {'steps': {}},
                        {'steps': [{'kind': 'unsupported'}]}):
            with self.subTest(changes=changes):
                action = dict(FlowEditor().action, **changes)
                with self.assertRaises(beam_review.beam.BeamError):
                    beam_review.required_bindings(action)

    def test_empty_editor_cannot_be_reviewed_saved_or_run_as_an_action(self):
        action = FlowEditor().action
        with self.assertRaises(beam_review.beam.BeamError):
            beam_review.beam.validate_action(action)
        with self.assertRaises(beam_review.beam.BeamError):
            beam_review.review_report(action, {})
        with self.assertRaises(StoreError):
            self.store.local_put(self.set_id, str(uuid.uuid4()), 'circle', action,
                base_revision=0, base_collection_revision=self.store.collection_revision)

    def test_review_report_exposes_full_literals_branches_bindings_and_hash(self):
        action = {'version': 1, 'name': 'Sensitive flow', 'steps': [
            {'kind': 'if', 'condition': {'kind': 'machine', 'is': 'computer'},
             'then': [{'kind': 'text', 'text': 'Reviewed literal'}],
             'else': [{'kind': 'open_url', 'url': 'https://example.test/path'}]},
        ]}
        report = beam_review.review_report(action, {'computer': {'kind': 'machine', 'identity': OWNER,
                                                                  'label': 'This computer'}}, content_hash='a' * 64)
        self.assertIn('Otherwise', report)
        self.assertIn('Reviewed literal', report)
        self.assertIn('https://example.test/path', report)
        self.assertIn('a' * 64, report)
        self.assertIn('This computer', report)


if __name__ == '__main__':
    unittest.main()
