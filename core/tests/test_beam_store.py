import copy
import json
import os
import stat
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from core.beam_store import (
    BeamStore,
    ConcurrentStoreError,
    StoreError,
    preview_ios_settings,
)


OWNER = 'AQEBAQEBAQEBAQEBAQEBAQ'
PEER = 'AgICAgICAgICAgICAgICAg'
OTHER = 'AwMDAwMDAwMDAwMDAwMDAw'
SET = '00000000-0000-4000-8000-000000000001'
ACTION = '00000000-0000-4000-8000-000000000002'


def shortcut(name='Open palette', key='p'):
    return {'version': 1, 'name': name, 'steps': [{'kind': 'beamer', 'action': 'show_action_list'}]}


def operation(**overrides):
    value = {
        'set_id': SET,
        'action_id': ACTION,
        'base_revision': 0,
        'base_collection_revision': 1,
        'shape': 'circle',
        'action': shortcut(),
    }
    value.update(overrides)
    return value


class BeamStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'beam.json'
        self.store = BeamStore(self.path, OWNER)
        self.store.create_set(SET, 'Published')

    def tearDown(self):
        self.temp.cleanup()

    def publish(self, store=None, action_id=ACTION, action=None, shape='circle'):
        store = store or self.store
        current = store.get_action(SET, action_id)
        draft_id = store.local_put(
            SET, action_id, shape, action or shortcut(),
            base_revision=0 if current is None else current['revision'],
            base_collection_revision=store.collection_revision,
        )
        return store.approve_draft(draft_id)

    def pair_and_grant(self, *, read=True, run=True, edit=True, run_hashes=(), peer=PEER):
        self.store.pair_peer(peer)
        self.store.set_peer_grants(
            peer, SET, read=read, run=run, edit=edit, run_hashes=run_hashes,
        )
        if read:
            self.store.set_default(peer, SET)

    def test_owner_identity_is_explicit_and_checked_when_reopening(self):
        self.assertEqual(BeamStore(self.path, OWNER).owner_id, OWNER)
        with self.assertRaises(StoreError):
            BeamStore(self.path, PEER)

    def test_corrupt_store_fails_closed(self):
        self.path.write_text('{broken', encoding='utf-8')
        with self.assertRaises(StoreError):
            BeamStore(self.path, OWNER)

    def test_local_mapping_stays_disabled_until_explicit_review(self):
        draft_id = self.store.local_put(
            SET, ACTION, 'circle', shortcut(), base_revision=0,
            base_collection_revision=self.store.collection_revision,
        )
        self.assertIsNone(self.store.get_action(SET, ACTION))
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, '0' * 64))

        result = self.store.approve_draft(draft_id)

        self.assertEqual(result['status'], 'applied')
        self.assertTrue(self.store.get_action(SET, ACTION)['enabled'])

    def test_remote_put_is_a_separate_disabled_draft_with_idempotent_receipt(self):
        self.publish()
        self.pair_and_grant(run_hashes=())
        request = operation(base_revision=1, base_collection_revision=self.store.collection_revision,
                            action=shortcut('Remote proposal', 'r'))
        op_id = '00000000-0000-4000-8000-000000000010'

        first = self.store.remote_put(PEER, op_id, request)
        retry = self.store.remote_put(PEER, op_id, copy.deepcopy(request))

        self.assertEqual(first, retry)
        self.assertEqual(first['status'], 'draft_saved')
        self.assertEqual(self.store.get_action(SET, ACTION)['action'], shortcut())
        self.assertFalse(self.store.get_action(SET, ACTION)['enabled'])
        self.assertFalse(self.store.get_action(SET, ACTION)['reviewed'])
        self.assertFalse(self.store.get_draft(first['draft_id'])['enabled'])

    def test_reusing_operation_id_with_another_body_is_rejected(self):
        self.pair_and_grant()
        op_id = '00000000-0000-4000-8000-000000000011'
        first = self.store.remote_put(PEER, op_id, operation())
        second = self.store.remote_put(PEER, op_id, operation(action=shortcut('Different', 'd')))
        self.assertEqual(first['status'], 'draft_saved')
        self.assertEqual(second['status'], 'invalid_operation')

    def test_operation_receipt_survives_reopen_and_put_delete_share_no_receipt(self):
        self.pair_and_grant()
        op_id = '00000000-0000-4000-8000-000000000040'
        request = operation()
        first = self.store.remote_put(PEER, op_id, request)
        reopened = BeamStore(self.path, OWNER)
        self.assertEqual(reopened.remote_put(PEER, op_id, request), first)
        different_kind = reopened.remote_delete(
            PEER, op_id, SET, ACTION, base_revision=1,
            base_collection_revision=reopened.collection_revision,
        )
        self.assertEqual(different_kind['status'], 'invalid_operation')

    def test_remote_put_requires_edit_grant_and_edit_does_not_imply_read_or_run(self):
        self.pair_and_grant(read=False, run=False, edit=True)
        result = self.store.remote_put(
            PEER, '00000000-0000-4000-8000-000000000012', operation(),
        )
        self.assertEqual(result['status'], 'draft_saved')
        self.assertIsNone(self.store.menu(PEER, SET))
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, '0' * 64))

    def test_exact_base_new_remote_put_needs_review_and_separate_run_hash_grant(self):
        self.pair_and_grant(read=True, run=True, edit=True)
        request = operation(base_collection_revision=self.store.collection_revision)

        saved = self.store.remote_put(
            PEER, '00000000-0000-4000-8000-000000000047', request,
        )

        draft = self.store.get_draft(saved['draft_id'])
        self.assertEqual(saved['status'], 'draft_saved')
        self.assertEqual(draft['status'], 'pending')
        self.assertFalse(draft['enabled'])
        self.assertIsNone(self.store.get_action(SET, ACTION))
        applied = self.store.review_draft(saved['draft_id'], accept=True)
        self.assertEqual(applied['status'], 'applied')
        self.assertTrue(self.store.get_action(SET, ACTION)['enabled'])
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, applied['content_hash']))

        self.store.set_peer_grants(
            PEER, SET, read=True, run=True, edit=True,
            run_hashes=[applied['content_hash']],
        )
        self.assertTrue(self.store.authorise_run(PEER, SET, ACTION, applied['content_hash']))

    def test_exact_action_and_collection_bases_conflict_without_losing_draft(self):
        self.publish()
        self.pair_and_grant()
        request = operation(base_revision=1, base_collection_revision=self.store.collection_revision,
                            action=shortcut('Remote draft', 'r'))
        saved = self.store.remote_put(PEER, '00000000-0000-4000-8000-000000000013', request)
        self.publish(action=shortcut('Local edit', 'l'))

        result = self.store.review_draft(saved['draft_id'])

        self.assertEqual(result['status'], 'conflict')
        self.assertEqual(self.store.get_draft(saved['draft_id'])['action'], shortcut('Remote draft', 'r'))
        self.assertEqual(self.store.get_action(SET, ACTION)['action'], shortcut('Local edit', 'l'))

    def test_stale_remote_put_preserves_enabled_live_mapping_and_hash_grant(self):
        published = self.publish()
        old_hash = published['content_hash']
        self.pair_and_grant(run_hashes=[old_hash])
        collection_revision = self.store.collection_revision

        result = self.store.remote_put(
            PEER, '00000000-0000-4000-8000-000000000040',
            operation(base_revision=0, base_collection_revision=1,
                     action=shortcut('Stale put')),
        )

        live = self.store.get_action(SET, ACTION)
        self.assertEqual(result['status'], 'draft_saved')
        self.assertEqual(self.store.get_draft(result['draft_id'])['status'], 'conflict')
        self.assertTrue(live['enabled'])
        self.assertEqual(live['content_hash'], old_hash)
        self.assertEqual(self.store.collection_revision, collection_revision)
        self.assertTrue(self.store.authorise_run(PEER, SET, ACTION, old_hash))

    def test_stale_remote_delete_preserves_enabled_live_mapping_and_hash_grant(self):
        published = self.publish()
        old_hash = published['content_hash']
        self.pair_and_grant(run_hashes=[old_hash])
        collection_revision = self.store.collection_revision

        result = self.store.remote_delete(
            PEER, '00000000-0000-4000-8000-000000000041', SET, ACTION,
            base_revision=1, base_collection_revision=1,
        )

        live = self.store.get_action(SET, ACTION)
        self.assertEqual(result['status'], 'draft_saved')
        self.assertEqual(self.store.get_draft(result['draft_id'])['status'], 'conflict')
        self.assertTrue(live['enabled'])
        self.assertEqual(live['content_hash'], old_hash)
        self.assertEqual(self.store.collection_revision, collection_revision)
        self.assertTrue(self.store.authorise_run(PEER, SET, ACTION, old_hash))

    def test_local_edit_revokes_old_approval_and_peer_hash_grant(self):
        published = self.publish()
        old_hash = published['content_hash']
        self.pair_and_grant(run_hashes=[old_hash])
        self.assertTrue(self.store.authorise_run(PEER, SET, ACTION, old_hash))

        changed = self.publish(action=shortcut('Changed', 'c'))

        self.assertNotEqual(old_hash, changed['content_hash'])
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, old_hash))
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, changed['content_hash']))

    def test_run_requires_independent_exact_hash_grant(self):
        published = self.publish()
        self.pair_and_grant(read=True, run=False, edit=False, run_hashes=[published['content_hash']])
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, published['content_hash']))
        self.store.set_peer_grants(PEER, SET, read=True, run=True, edit=False, run_hashes=[])
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, published['content_hash']))
        self.store.set_peer_grants(PEER, SET, read=True, run=True, edit=False,
                                   run_hashes=[published['content_hash']])
        self.assertTrue(self.store.authorise_run(PEER, SET, ACTION, published['content_hash']))

    def test_unbound_input_cannot_run_even_with_an_exact_hash_grant(self):
        published = self.publish(action={
            'version': 1, 'name': 'Type', 'steps': [{'kind': 'key', 'key': 'p'}],
        })
        self.pair_and_grant(run_hashes=[published['content_hash']])
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, published['content_hash']))

    def test_machine_binding_is_storage_ready_but_unbound_switch_is_not(self):
        switch = {'version': 1, 'name': 'Switch room',
                  'steps': [{'kind': 'switch_machine', 'machine': 'room'}]}
        draft_id = self.store.local_put(
            SET, ACTION, 'circle', switch, base_revision=0,
            base_collection_revision=self.store.collection_revision,
        )
        published = self.store.approve_draft(draft_id, bindings={
            'room': {'kind': 'machine', 'identity': OTHER, 'label': 'Presentation room'},
        })
        self.pair_and_grant(run_hashes=[published['content_hash']])
        self.assertTrue(self.store.authorise_run(PEER, SET, ACTION, published['content_hash']))
        self.assertTrue(self.store.menu(PEER, SET)[0]['available'])

        draft_id = self.store.local_put(
            SET, ACTION, 'circle', switch, base_revision=1,
            base_collection_revision=self.store.collection_revision,
        )
        unbound = self.store.approve_draft(draft_id)
        self.pair_and_grant(run_hashes=[unbound['content_hash']])
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, unbound['content_hash']))

    def test_initial_collection_epoch_is_wire_valid_and_denials_include_it(self):
        fresh = BeamStore(Path(self.temp.name) / 'fresh.json', OWNER)
        self.assertEqual(fresh.collection_revision, 1)
        denied = fresh.remote_put(PEER, '00000000-0000-4000-8000-000000000060', operation())
        self.assertEqual(denied['status'], 'permission_denied')
        self.assertEqual(denied['collection_revision'], 1)

    def test_reviewed_safe_app_binding_is_grantable_and_requires_confirmation(self):
        app_action = {'version': 1, 'name': 'Type', 'steps': [{'kind': 'text', 'text': 'hello', 'app': 'editor'}]}
        draft_id = self.store.local_put(SET, ACTION, 'circle', app_action, base_revision=0,
                                        base_collection_revision=self.store.collection_revision)
        published = self.store.approve_draft(draft_id, bindings={
            'editor': {'kind': 'app', 'identity': 'com.example.Editor', 'label': 'Editor'},
        })
        self.pair_and_grant(run_hashes=[published['content_hash']])

        self.assertTrue(self.store.authorise_run(PEER, SET, ACTION, published['content_hash']))
        self.assertTrue(self.store.menu(PEER, SET)[0]['confirmation_required'])

    def test_one_binding_slot_cannot_alias_app_and_machine(self):
        mixed = {
            'version': 1, 'name': 'Mixed binding', 'steps': [
                {'kind': 'key', 'key': 'p', 'app': 'same'},
                {'kind': 'switch_machine', 'machine': 'same'},
            ],
        }
        draft_id = self.store.local_put(SET, ACTION, 'circle', mixed, base_revision=0,
                                        base_collection_revision=self.store.collection_revision)
        with self.assertRaises(StoreError):
            self.store.approve_draft(draft_id, bindings={
                'same': {'kind': 'app', 'identity': 'com.example.Editor', 'label': 'Editor'},
            })
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, '0' * 64))

    def test_dangerous_native_binding_identity_is_blocked_at_local_review(self):
        action = {'version': 1, 'name': 'Open terminal', 'steps': [{'kind': 'open_app', 'binding': 'target'}]}
        draft_id = self.store.local_put(SET, ACTION, 'circle', action, base_revision=0,
                                        base_collection_revision=self.store.collection_revision)
        with self.assertRaises(StoreError):
            self.store.approve_draft(draft_id, bindings={
                'target': {'kind': 'app', 'identity': 'com.apple.Terminal', 'label': 'Terminal'},
            })

    def test_linux_terminal_and_shell_bindings_are_blocked_at_local_review(self):
        for index, (identity, label) in enumerate((
                ('org.kde.konsole', 'Konsole'), ('org.gnome.Terminal', 'Terminal'),
                ('org.gnome.Console', 'Console'), ('kitty', 'kitty'), ('fish', 'fish'))):
            with self.subTest(identity=identity):
                action_id = str(uuid.UUID(int=200 + index))
                action = {'version': 1, 'name': 'Open target',
                          'steps': [{'kind': 'open_app', 'binding': 'target'}]}
                draft_id = self.store.local_put(
                    SET, action_id, 'circle', action, base_revision=0,
                    base_collection_revision=self.store.collection_revision,
                )
                with self.assertRaises(StoreError):
                    self.store.approve_draft(draft_id, bindings={
                        'target': {'kind': 'app', 'identity': identity, 'label': label},
                    })

    def test_file_binding_storage_precheck_leaves_native_route_validation_to_handler(self):
        action = {'version': 1, 'name': 'Open report',
                  'steps': [{'kind': 'open_file', 'binding': 'report'}]}
        draft_id = self.store.local_put(SET, ACTION, 'circle', action, base_revision=0,
                                        base_collection_revision=self.store.collection_revision)
        published = self.store.approve_draft(draft_id, bindings={
            'report': {'kind': 'file', 'identity': '/Users/example/report.pdf', 'label': 'Report'},
        })
        self.pair_and_grant(run_hashes=[published['content_hash']])
        self.assertTrue(self.store.authorise_run(PEER, SET, ACTION, published['content_hash']))
        self.assertTrue(self.store.menu(PEER, SET)[0]['available'])

    def test_binding_kind_must_match_the_slot_use_and_unbound_predicates_are_unavailable(self):
        action = {'version': 1, 'name': 'Wait for editor', 'steps': [
            {'kind': 'wait', 'until': {'kind': 'frontmost_app', 'is': 'editor'}, 'timeout_ms': 1000},
        ]}
        draft_id = self.store.local_put(SET, ACTION, 'circle', action, base_revision=0,
                                        base_collection_revision=self.store.collection_revision)
        published = self.store.approve_draft(draft_id)
        self.pair_and_grant(run_hashes=[published['content_hash']])
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, published['content_hash']))

    def test_binding_kind_mismatch_is_refused_during_local_review(self):
        action = {'version': 1, 'name': 'Open editor',
                  'steps': [{'kind': 'open_app', 'binding': 'editor'}]}
        draft_id = self.store.local_put(SET, ACTION, 'circle', action, base_revision=0,
                                        base_collection_revision=self.store.collection_revision)
        with self.assertRaises(StoreError):
            self.store.approve_draft(draft_id, bindings={
                'editor': {'kind': 'file', 'identity': '/tmp/report.txt', 'label': 'Report'},
            })

    def test_duplicate_shape_mapping_is_conflicted_at_review(self):
        self.publish()
        second_id = '00000000-0000-4000-8000-000000000041'
        draft_id = self.store.local_put(SET, second_id, 'circle', shortcut('Duplicate'),
                                        base_revision=0,
                                        base_collection_revision=self.store.collection_revision)
        result = self.store.approve_draft(draft_id)
        self.assertEqual(result['status'], 'conflict')
        self.assertIsNotNone(self.store.get_draft(draft_id))
        self.assertEqual(len(self.store.menu(PEER, SET) or []), 0)

    def test_restore_rejects_boolean_store_version(self):
        state = json.loads(self.path.read_text(encoding='utf-8'))
        state['version'] = True
        self.path.write_text(json.dumps(state), encoding='utf-8')
        with self.assertRaises(StoreError):
            BeamStore(self.path, OWNER)

    def test_private_sets_are_hidden_without_explicit_read_grant(self):
        private_set = '00000000-0000-4000-8000-000000000020'
        self.store.create_set(private_set, 'Private', private=True)
        self.store.pair_peer(PEER)
        self.store.set_peer_grants(PEER, private_set, read=False, run=True, edit=False)
        self.assertIsNone(self.store.menu(PEER, private_set))
        with self.assertRaises(StoreError):
            self.store.set_default(PEER, private_set)

    def test_edit_projection_needs_edit_grant_but_not_read_or_run(self):
        published = self.publish(action={
            'version': 1, 'name': 'Sensitive label', 'steps': [{'kind': 'text', 'text': 'private text'}],
        })
        self.store.pair_peer(PEER)
        self.store.set_peer_grants(PEER, SET, read=False, run=False, edit=True)

        edit = self.store.edit_action(PEER, SET, ACTION)

        self.assertEqual(set(edit), {
            'set_id', 'action_id', 'revision', 'collection_revision', 'shape', 'action', 'content_hash',
        })
        self.assertEqual(edit['action']['steps'][0]['text'], 'private text')
        self.assertIsNone(self.store.menu_snapshot(PEER, SET))
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, published['content_hash']))

    def test_read_grant_does_not_allow_full_action_edit_fetch(self):
        self.publish()
        self.store.pair_peer(PEER)
        self.store.set_peer_grants(PEER, SET, read=True, run=False, edit=False)
        self.assertIsNone(self.store.edit_action(PEER, SET, ACTION))
        self.assertEqual(set(self.store.menu_snapshot(PEER, SET)), {
            'set_id', 'collection_revision', 'entries', 'deleted',
        })

    def test_permission_and_default_changes_advance_menu_snapshot_revision(self):
        published = self.publish()
        self.store.pair_peer(PEER)
        before_grant = self.store.collection_revision
        self.store.set_peer_grants(PEER, SET, read=True, run=True, edit=False,
                                   run_hashes=[published['content_hash']])
        after_grant = self.store.collection_revision
        self.store.set_default(PEER, SET)
        after_default = self.store.collection_revision
        self.store.set_peer_grants(PEER, SET, read=False, run=False, edit=False)
        after_revoke = self.store.collection_revision
        self.assertGreater(after_grant, before_grant)
        self.assertGreater(after_default, after_grant)
        self.assertGreater(after_revoke, after_default)
        self.assertIsNone(self.store.menu_snapshot(PEER, SET))

    def test_peer_defaults_are_owner_controlled_and_not_shared(self):
        other_set = '00000000-0000-4000-8000-000000000021'
        self.store.create_set(other_set, 'Other')
        self.pair_and_grant(peer=PEER)
        self.store.pair_peer(OTHER)
        self.store.set_peer_grants(OTHER, other_set, read=True, run=False, edit=False)
        self.store.set_default(OTHER, other_set)
        self.assertEqual(self.store.peer_default(PEER), SET)
        self.assertEqual(self.store.peer_default(OTHER), other_set)
        with self.assertRaises(StoreError):
            self.store.set_peer_default(PEER, OTHER, other_set)

    def test_menu_rows_are_detached_allowlisted_and_never_contain_body_or_binding(self):
        published = self.publish(action={
            'version': 1, 'name': 'Open', 'steps': [{'kind': 'open_file', 'binding': 'report'}],
        })
        self.pair_and_grant(run_hashes=[published['content_hash']])

        rows = self.store.menu(PEER, SET)

        self.assertEqual(set(rows[0]), {
            'action_id', 'revision', 'content_hash', 'shape', 'label', 'available',
            'confirmation_required', 'requires_flows',
        })
        self.assertFalse(rows[0]['available'])
        rows[0]['label'] = 'mutated copy'
        self.assertEqual(self.store.menu(PEER, SET)[0]['label'], 'Open')

    def test_remote_delete_is_draft_then_local_review_tombstones_id(self):
        self.publish()
        self.pair_and_grant()
        result = self.store.remote_delete(
            PEER, '00000000-0000-4000-8000-000000000014', SET, ACTION,
            base_revision=1, base_collection_revision=self.store.collection_revision,
        )
        self.assertEqual(result['status'], 'draft_saved')
        self.assertIsNotNone(self.store.get_action(SET, ACTION))

        deleted = self.store.review_draft(result['draft_id'], accept=True)

        self.assertEqual(deleted['status'], 'applied')
        self.assertIsNone(self.store.get_action(SET, ACTION))
        self.assertEqual(self.store.tombstones(SET)[0]['action_id'], ACTION)
        with self.assertRaises(StoreError):
            self.store.local_put(SET, ACTION, 'tick', shortcut(), base_revision=0,
                                 base_collection_revision=self.store.collection_revision)

    def test_owner_delete_invalidates_stale_put_draft_and_reopen_keeps_it_conflicted(self):
        self.publish()
        self.pair_and_grant()
        saved = self.store.remote_put(
            PEER, '00000000-0000-4000-8000-000000000061',
            operation(base_revision=1, base_collection_revision=1,
                      action=shortcut('Stale body')),
        )
        self.assertEqual(self.store.get_draft(saved['draft_id'])['status'], 'conflict')
        self.store.delete_local(
            SET, ACTION, base_revision=1,
            base_collection_revision=self.store.collection_revision,
        )

        reopened = BeamStore(self.path, OWNER)

        self.assertEqual(reopened.get_draft(saved['draft_id'])['status'], 'conflict')
        self.assertEqual(reopened.review_draft(saved['draft_id'])['status'], 'conflict')
        with self.assertRaises(StoreError):
            reopened.rebase_draft(saved['draft_id'])
        with self.assertRaises(StoreError):
            reopened.local_put(SET, ACTION, 'circle', shortcut(), base_revision=0,
                               base_collection_revision=reopened.collection_revision)

    def test_accepting_one_delete_conflicts_other_delete_proposals_and_reopens(self):
        self.publish()
        self.pair_and_grant()
        original_collection = self.store.collection_revision
        first = self.store.remote_delete(
            PEER, '00000000-0000-4000-8000-000000000062', SET, ACTION,
            base_revision=1, base_collection_revision=original_collection,
        )
        second = self.store.remote_delete(
            PEER, '00000000-0000-4000-8000-000000000063', SET, ACTION,
            base_revision=1, base_collection_revision=original_collection,
        )
        self.assertEqual(self.store.get_draft(first['draft_id'])['status'], 'pending')
        self.assertEqual(self.store.get_draft(second['draft_id'])['status'], 'conflict')

        self.assertEqual(self.store.review_draft(first['draft_id'])['status'], 'applied')
        reopened = BeamStore(self.path, OWNER)

        self.assertEqual(reopened.get_draft(second['draft_id'])['status'], 'conflict')
        self.assertEqual(reopened.review_draft(second['draft_id'])['status'], 'conflict')
        with self.assertRaises(StoreError):
            reopened.rebase_draft(second['draft_id'])

    def test_atomic_persistence_failure_rolls_back_memory(self):
        before = self.store.collection_revision
        with mock.patch.object(self.store, '_save', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.store.create_set('00000000-0000-4000-8000-000000000030', 'No save')
        self.assertEqual(self.store.collection_revision, before)
        self.assertIsNone(self.store.get_set('00000000-0000-4000-8000-000000000030'))

    @unittest.skipUnless(hasattr(os, 'O_DIRECTORY'), 'directory fsync is unavailable on this platform')
    def test_post_replace_directory_fsync_failure_recovers_exact_remote_receipt(self):
        self.pair_and_grant()
        operation_id = '00000000-0000-4000-8000-000000000042'
        request = operation()
        real_fsync = os.fsync
        failed = False

        def fail_directory_fsync(descriptor):
            nonlocal failed
            if stat.S_ISDIR(os.fstat(descriptor).st_mode) and not failed:
                failed = True
                raise OSError('directory fsync failed after replace')
            return real_fsync(descriptor)

        with mock.patch('core.beam_store.os.fsync', side_effect=fail_directory_fsync):
            with self.assertRaisesRegex(OSError, 'directory fsync'):
                self.store.remote_put(PEER, operation_id, request)
        self.assertTrue(failed)
        reopened = BeamStore(self.path, OWNER)

        retry = reopened.remote_put(PEER, operation_id, request)

        self.assertEqual(retry['status'], 'draft_saved')
        self.assertEqual(len(reopened._data['drafts']), 1)
        with self.assertRaises(ConcurrentStoreError):
            self.store.create_set('00000000-0000-4000-8000-000000000043', 'Stale instance')

    def test_restore_rejects_receipt_result_with_unallowlisted_fields(self):
        self.pair_and_grant()
        result = self.store.remote_put(PEER, '00000000-0000-4000-8000-000000000044', operation())
        data = json.loads(self.path.read_text(encoding='utf-8'))
        next(iter(data['receipts'].values()))['result']['binding'] = {'path': '/tmp/x'}
        self.path.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(StoreError):
            BeamStore(self.path, OWNER)

    def test_restore_rejects_draft_action_from_another_set(self):
        self.pair_and_grant()
        self.publish()
        result = self.store.remote_put(PEER, '00000000-0000-4000-8000-000000000045', operation())
        other_set = '00000000-0000-4000-8000-000000000046'
        self.store.create_set(other_set, 'Other')
        data = json.loads(self.path.read_text(encoding='utf-8'))
        data['drafts'][result['draft_id']]['set_id'] = other_set
        self.path.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(StoreError):
            BeamStore(self.path, OWNER)

    def test_stale_store_instance_refuses_to_overwrite_newer_disk_snapshot(self):
        stale = BeamStore(self.path, OWNER)
        self.store.create_set('00000000-0000-4000-8000-000000000031', 'Newer')
        with self.assertRaises(ConcurrentStoreError):
            stale.create_set('00000000-0000-4000-8000-000000000032', 'Stale')
        reopened = BeamStore(self.path, OWNER)
        self.assertIsNone(reopened.get_set('00000000-0000-4000-8000-000000000032'))

    def test_snapshot_limits_fail_closed_instead_of_silently_compacting_tombstones(self):
        self.publish()
        self.pair_and_grant()
        self.store.delete_local(SET, ACTION, base_revision=1,
                                base_collection_revision=self.store.collection_revision)
        for index in range(63):
            action_id = str(uuid.UUID(int=100 + index))
            draft_id = self.store.local_put(SET, action_id, 'tick', shortcut(f'A{index}'),
                                            base_revision=0,
                                            base_collection_revision=self.store.collection_revision)
            self.store.approve_draft(draft_id)
            self.store.delete_local(SET, action_id, base_revision=1,
                                    base_collection_revision=self.store.collection_revision)
        self.assertEqual(len(self.store.tombstones(SET)), 64)
        action_id = str(uuid.UUID(int=999))
        draft_id = self.store.local_put(SET, action_id, 'tick', shortcut(), base_revision=0,
                                        base_collection_revision=self.store.collection_revision)
        self.store.approve_draft(draft_id)
        with self.assertRaises(StoreError):
            self.store.delete_local(SET, action_id, base_revision=1,
                                    base_collection_revision=self.store.collection_revision)

    def test_ios_preview_supports_swift_codable_dictionary_array_and_preserves_input(self):
        legacy = {'actions': [
            'm', {'kind': 'shortcut', 'shortcut': {'label': 'Save', 'key': 's', 'modifiers': ['cmd']}},
            'arrowLeft', {'kind': 'switchMachine', 'machineID': 'old-machine-id'},
        ]}
        original = copy.deepcopy(legacy)

        preview = preview_ios_settings(legacy, platform='macos', current_shapes={'m'})

        self.assertEqual(legacy, original)
        self.assertEqual(preview['source'], original)
        explicit = {item['shape']: item for item in preview['mappings']}
        candidate = next(conflict['candidate'] for conflict in preview['conflicts']
                         if conflict['reason'] == 'destination_shape_exists')
        self.assertEqual(candidate['action']['steps'][0],
                         {'kind': 'chord', 'key': 's', 'modifiers': ['cmd']})
        self.assertEqual(explicit['arrowLeft']['action']['steps'][0]['machine'], 'machine_1')
        self.assertEqual(explicit['arrowLeft']['unbound_slots']['machine_1']['source_id'], 'old-machine-id')
        self.assertEqual({item['shape'] for item in preview['suggestions']}, {'circle', 'z', 'tick'})
        self.assertTrue(preview['conflicts'])
        self.assertTrue(any(conflict['shape'] == 'm' for conflict in preview['conflicts']))

    def test_ios_preview_accepts_object_dictionary_and_marks_unknown_mapping_as_conflict(self):
        legacy = {'actions': {
            'circle': {'kind': 'futureAction', 'payload': 'keep me'},
            'z': {'kind': 'shortcut', 'shortcut': {'label': 'Undo', 'key': 'z', 'modifiers': ['cmd']}},
        }}
        preview = preview_ios_settings(legacy, platform='macos')
        self.assertEqual(preview['source'], legacy)
        self.assertTrue(any(conflict['shape'] == 'circle' for conflict in preview['conflicts']))
        self.assertNotIn('circle', {item['shape'] for item in preview['mappings']})
        self.assertNotIn('z', {item['shape'] for item in preview['suggestions']})

    def test_ios_preview_rejects_oversized_input_before_copying(self):
        with self.assertRaises((StoreError, ValueError)):
            preview_ios_settings({'actions': {'circle': 'x' * 70000}}, platform='macos')

    def test_ios_preview_rejects_non_json_values(self):
        with self.assertRaises(StoreError):
            preview_ios_settings({'actions': {'circle': float('nan')}}, platform='macos')


if __name__ == '__main__':
    unittest.main()
