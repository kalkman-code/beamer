"""A single manager approval replaces lost group links through signed exchanges."""

import copy
import unittest

from core import group_crypto, group_pairing
from core.tests.test_group_pairing import Network, ident


class GroupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.net = Network()
        self.owner, self.target, self.member = [self.net.node(n) for n in (1, 2, 3)]
        for node in (self.target, self.member):
            self.net.pair(self.owner, node)
        self.gid = self.owner.service.create_group('Synthetic desk')
        for node in (self.target, self.member):
            self.owner.service.offer_group(self.gid, node.id)
            self.net.drain()
            node.service.approve(node.service.pending()[0]['id'])
            self.net.drain()
        self.owner.service.introduce(self.gid, self.member.id, self.target.id, forward=True, reverse=True)
        self.net.drain()
        for node in (self.member, self.target):
            node.service.approve(next(p['id'] for p in node.service.pending() if p['kind'] == 'intro'))
            self.net.drain()
        self.previous_token = next(p['token'] for p in self.target.peers if p['id'] == self.member.id)
        self.snapshots = {}
        for node in (self.member, self.target):
            self.snapshot(node)

    def snapshot(self, node):
        self.snapshots[node.id] = {p['id']: {'group': p.get('group_id'), 'key': p.get('group_key'),
            'send': p.get('send') is True, 'allow_drive': p.get('allow_drive') is True}
            for p in node.peers if p.get('group_id')}
        node.service.recovery_permissions = lambda: copy.deepcopy(self.snapshots[node.id])

    def reinstall(self):
        self.member.peers = []
        self.member.restart()
        self.member.service.recovery_permissions = lambda: copy.deepcopy(self.snapshots[self.member.id])
        self.owner.peers = [p for p in self.owner.peers if p['id'] != self.member.id]
        self.net.pair(self.owner, self.member)

    def test_one_restore_approval_reissues_pair_token_without_other_prompts(self):
        self.reinstall()
        self.owner.service.restore_member(self.gid, self.member.id)
        self.net.drain()
        restored = next(p for p in self.member.peers if p['id'] == self.target.id)
        reciprocal = next(p for p in self.target.peers if p['id'] == self.member.id)
        self.assertEqual(restored['token'], reciprocal['token'])
        self.assertNotEqual(self.previous_token, restored['token'])
        self.assertTrue(restored['send'])
        self.assertTrue(restored['allow_drive'])
        self.assertTrue(reciprocal['send'])
        self.assertTrue(reciprocal['allow_drive'])
        self.assertFalse(restored['clipboard_send'])
        self.assertFalse(restored['files_send'])
        self.assertEqual([], self.member.service.pending())
        self.assertEqual([], self.target.service.pending())

    def test_restore_reaches_two_targets_without_disclosing_or_enrolling_their_sibling_pair(self):
        extra = self.net.node(4)
        self.net.pair(self.owner, extra)
        self.owner.service.offer_group(self.gid, extra.id)
        self.net.drain()
        extra.service.approve(next(p['id'] for p in extra.service.pending() if p['kind'] == 'setup'))
        self.net.drain()
        self.owner.service.introduce(self.gid, self.member.id, extra.id, forward=True, reverse=False)
        self.net.drain()
        for node in (self.member, extra):
            node.service.approve(next(p['id'] for p in node.service.pending() if p['kind'] == 'intro'))
            self.net.drain()
        self.snapshot(self.member)
        self.snapshot(extra)
        self.assertNotIn(extra.id, self.target.saved['groups'][self.gid]['members'])
        self.reinstall()
        for target in (self.target, extra):
            token = next(p['token'] for p in self.member.peers if p['id'] == target.id)
            self.assertEqual(token, next(p['token'] for p in target.peers if p['id'] == self.member.id))
        self.assertNotIn(extra.id, self.target.saved['groups'][self.gid]['members'])
        self.assertNotIn(extra.id, self.target.saved['pins'])
        self.assertFalse(any(p['id'] == extra.id for p in self.target.peers))

    def test_signed_restore_cannot_add_an_unknown_target_to_the_restored_members_roster(self):
        self.reinstall()
        event = copy.deepcopy(next(iter(self.owner.saved['restorations'].values()))['event'])
        body = event['body']
        stranger = self.net.node(4)
        body['id'] = 'f' * 32
        body['targets'][stranger.id] = stranger.service.identity
        body['ceilings'][stranger.id] = {'forward': True, 'reverse': False}
        event['signature'] = group_crypto.sign(self.owner.seed, 'restore', body)
        before = copy.deepcopy(self.member.peers)
        self.assertFalse(self.member.service.handle(self.owner.id, {'type': 'group_restore', 'data': event}))
        self.assertEqual(before, self.member.peers)

    def _restore_alias(self, alias):
        request = self.owner.service.restore_member(self.gid, self.member.id)
        event = copy.deepcopy(self.owner.saved['restorations'][request]['event'])
        event['body']['member']['id'] = alias
        event['signature'] = group_crypto.sign(self.owner.seed, 'restore', event['body'])
        return {'type': 'group_restore', 'data': event}

    def test_signed_restore_cannot_replace_an_independently_pinned_identity(self):
        independent = self.net.node(4)
        self.net.pair(self.target, independent)
        message = self._restore_alias(independent.id)
        before = copy.deepcopy(self.target.saved)
        self.assertFalse(self.target.service.handle(self.owner.id, message))
        self.assertEqual(before, self.target.saved)

    def test_signed_restore_cannot_replace_the_receiving_installation(self):
        message = self._restore_alias(self.target.id)
        before = copy.deepcopy(self.target.saved)
        self.assertFalse(self.target.service.handle(self.owner.id, message))
        self.assertEqual(before, self.target.saved)

    def test_signed_restore_cannot_replace_a_roster_identity_without_a_pin(self):
        independent = self.net.node(4)
        descriptor = independent.service.identity
        self.target.service._commit(lambda state:
            state['groups'][self.gid]['members'].__setitem__(independent.id, descriptor))
        message = self._restore_alias(independent.id)
        before = copy.deepcopy(self.target.saved)
        self.assertFalse(self.target.service.handle(self.owner.id, message))
        self.assertEqual(before, self.target.saved)

    def test_pair_approval_automatically_restores_asymmetric_input_without_a_second_click(self):
        self.snapshots[self.member.id][self.target.id]['allow_drive'] = False
        self.snapshots[self.target.id][self.member.id]['send'] = False
        self.reinstall()
        restored = next(p for p in self.member.peers if p['id'] == self.target.id)
        reciprocal = next(p for p in self.target.peers if p['id'] == self.member.id)
        self.assertTrue(restored['send'])
        self.assertFalse(restored['allow_drive'])
        self.assertFalse(reciprocal['send'])
        self.assertTrue(reciprocal['allow_drive'])

    def test_reduced_local_rights_and_missing_snapshot_never_take_pairing_defaults(self):
        self.snapshots[self.target.id][self.member.id]['allow_drive'] = False
        self.snapshots[self.member.id] = {}
        self.reinstall()
        restored = next(p for p in self.member.peers if p['id'] == self.target.id)
        reciprocal = next(p for p in self.target.peers if p['id'] == self.member.id)
        self.assertFalse(any(p[right] for p in (restored, reciprocal) for right in ('send', 'allow_drive')))

    def test_generic_new_identity_does_not_automatically_join_a_group(self):
        newcomer = self.net.node(4)
        newcomer.descriptor['name'] = self.member.descriptor['name']
        newcomer.restart()
        self.net.pair(self.owner, newcomer)
        self.assertNotIn(self.gid, newcomer.saved['groups'])
        self.assertEqual({}, self.owner.saved['restorations'])

    def test_lost_group_journal_cannot_be_recreated_from_a_roster_claim(self):
        self.member.saved = {}
        self.reinstall()
        self.assertFalse(any(p['id'] == self.target.id for p in self.member.peers))
        self.assertNotIn(self.gid, self.member.saved['groups'])
        self.assertTrue(any(p['kind'] == 'progress' for p in self.owner.service.pending()))

    def test_missing_current_revocation_receipt_keeps_recovery_pending(self):
        self.net.offline.add(self.target.id)
        self.reinstall()
        request = next(p for p in self.owner.service.pending() if p['kind'] == 'progress')
        self.owner.service.reject(request['id'])
        self.net.offline.clear()
        self.owner.service.flush()
        self.net.drain()
        self.assertFalse(any(p['id'] == self.target.id for p in self.member.peers))

    def test_offline_recovery_can_be_reapproved_after_expiry(self):
        self.net.offline.add(self.target.id)
        self.reinstall()
        self.net.now += 61
        self.net.offline.clear()
        self.owner.service.restore_member(self.gid, self.member.id)
        self.net.drain()
        self.assertNotEqual(self.previous_token, next(p['token'] for p in self.member.peers if p['id'] == self.target.id))
        self.assertFalse(any('Restore expired' in p.get('detail', '') for p in self.owner.service.pending()))

    def test_manager_signature_cannot_widen_the_endpoints_signed_restore_consent(self):
        self.snapshots[self.member.id][self.target.id]['send'] = False
        self.reinstall()
        tx = next(tx for tx in self.owner.saved['transactions'].values() if tx['grant'].get('recovery'))
        grant = copy.deepcopy(tx['grant'])
        grant['forward'] = True
        grant['id'] = 'f' * 32
        message = {'type': 'group_intro', 'data': {'grant': grant,
            'signature': group_crypto.sign(self.owner.seed, 'grant', grant)}}
        before = copy.deepcopy(self.target.peers)
        self.assertFalse(self.target.service.handle(self.owner.id, message))
        self.assertEqual(before, self.target.peers)

    def test_owner_id_rollover_requires_its_retained_key_and_retires_the_old_owner_link(self):
        old_id = self.owner.id
        old_key = self.owner.service.identity['key']
        self.owner.id = ident(4)
        self.owner.descriptor['id'] = self.owner.id
        self.owner.peers = []
        self.owner.restart()
        self.net.nodes[self.owner.id] = self.owner
        self.net.pair(self.owner, self.member)
        self.assertEqual(self.owner.id, self.owner.saved['groups'][self.gid]['owner'])
        self.assertEqual(self.owner.id, self.member.saved['groups'][self.gid]['owner'])
        self.assertEqual(old_key, self.member.saved['groups'][self.gid]['authorities'][self.owner.id]['key'])
        self.assertFalse(any(p['id'] == old_id for p in self.member.peers))
        self.assertTrue(any(p['id'] == self.owner.id for p in self.member.peers))
        group = next(g for g in self.owner.service.status() if g['id'] == self.gid)
        self.assertEqual(1, group['pending_reconnections'])
        self.assertTrue(self.owner.service.pending())

    def test_owner_id_cannot_roll_over_with_a_new_signing_key(self):
        old_id = self.owner.id
        self.owner.id = ident(4)
        self.owner.descriptor['id'] = self.owner.id
        self.owner.seed = b'z' * 32
        self.owner.peers = []
        self.owner.restart()
        self.assertEqual(old_id, self.owner.saved['groups'][self.gid]['owner'])

    def test_name_or_new_key_cannot_restore_an_old_member(self):
        self.member.peers = []
        self.member.seed = b'z' * 32
        self.member.restart()
        self.owner.saved['pins'].pop(self.member.id, None)
        self.owner.restart()
        self.owner.service.on_link(self.member.id)
        self.member.service.on_link(self.owner.id)
        self.net.drain()
        with self.assertRaises(group_pairing.GroupError):
            self.owner.service.restore_member(self.gid, self.member.id)

    def test_revoked_identity_cannot_be_restored(self):
        self.owner.service.remove(self.gid, self.member.id)
        self.net.drain()
        self.reinstall()
        with self.assertRaises(group_pairing.GroupError):
            self.owner.service.restore_member(self.gid, self.member.id)

    def test_locally_withdrawn_consent_is_not_restored(self):
        self.target.service.forget_pair(self.member.id)
        self.target.forget(self.member.id)
        self.reinstall()
        self.owner.service.restore_member(self.gid, self.member.id)
        self.net.drain()
        self.assertFalse(any(p['id'] == self.member.id for p in self.target.peers))
        self.assertFalse(any(p['id'] == self.target.id for p in self.member.peers))

    def test_offline_target_remains_pending_and_old_token_is_not_reinstalled(self):
        self.net.offline.add(self.target.id)
        self.reinstall()
        rid = self.owner.service.restore_member(self.gid, self.member.id)
        self.net.drain()
        held = self.owner.saved['restorations'][rid]
        self.assertNotIn(self.target.id, held['acks'])
        self.assertFalse(any(p['id'] == self.target.id for p in self.member.peers))
        self.net.offline.clear()
        self.owner.service.flush(self.target.id)
        self.net.drain()
        self.assertNotEqual(self.previous_token, next(p['token'] for p in self.member.peers if p['id'] == self.target.id))

    def test_replaying_a_completed_restore_does_not_replace_the_fresh_token(self):
        self.reinstall()
        rid = self.owner.service.restore_member(self.gid, self.member.id)
        self.net.drain()
        fresh = copy.deepcopy(self.target.peers)
        event = self.owner.saved['restorations'][rid]['event']
        self.target.service.handle(self.owner.id, {'type': 'group_restore', 'data': event})
        self.net.drain()
        self.assertEqual(fresh, self.target.peers)

    def test_expired_offline_attempts_do_not_exhaust_future_recovery(self):
        self.net.offline.add(self.target.id)
        self.reinstall()
        for _ in range(64):
            self.net.now += 61
            self.owner.service.restore_member(self.gid, self.member.id)
            self.net.drain()
        self.assertEqual(1, len(self.owner.saved['restorations']))
        self.net.offline.clear()
        self.owner.service.flush(self.target.id)
        self.net.drain()
        restored = next(p for p in self.member.peers if p['id'] == self.target.id)
        self.assertNotEqual(self.previous_token, restored['token'])
        self.assertEqual(restored['token'], next(p['token'] for p in self.target.peers if p['id'] == self.member.id))

    def test_expired_restore_retains_evidence_for_persisted_exchange_receipts(self):
        self.reinstall()
        rid = self.owner.service.restore_member(self.gid, self.member.id)
        self.net.drain()
        iid, exchange = next((iid, tx) for iid, tx in self.target.saved['transactions'].items()
                             if tx['grant'].get('recovery') == rid)
        confirmation = self.member.saved['transactions'][iid]['confirmation']
        for _ in range(64):
            self.net.now += 61
            self.owner.service.restore_member(self.gid, self.member.id)
            self.net.drain()
        for node in (self.owner, self.target, self.member):
            node.service.flush()
            self.assertIn(rid, node.saved['restorations'])
        before = copy.deepcopy(self.target.peers)
        self.assertTrue(self.target.service.handle(self.owner.id, {'type': 'group_exchange', 'data': {
            'id': iid, 'from': self.member.id, 'to': self.target.id, 'phase': 'confirm', 'body': confirmation}}))
        self.net.drain()
        self.assertEqual(before, self.target.peers)
        self.assertTrue(exchange['stored'])

    def test_expired_incoming_restore_keeps_the_old_pair_quarantined(self):
        self.reinstall()
        rid = self.owner.service.restore_member(self.gid, self.member.id)
        self.net.drain()
        restore = self.target.saved['restorations'][rid]
        old_pair = next(p for p in self.target.peers if p['id'] == self.member.id)
        old_pair = dict(old_pair, token=self.previous_token)
        self.assertTrue(self.target.service.recovering_pair(old_pair))
        self.net.now += 61
        self.target.service.flush()
        self.assertEqual(restore, self.target.saved['restorations'][rid])
        self.assertTrue(self.target.service.recovering_pair(old_pair))

    def test_live_restore_attempts_keep_their_bound_after_history_retirement(self):
        self.net.offline.add(self.target.id)
        self.reinstall()
        for index in range(64):
            descriptor = dict(self.member.service.identity, name='Renamed member %s' % index)
            self.owner.service._commit(lambda s: s['pins'].__setitem__(self.member.id, descriptor))
            if index < 63:
                self.owner.service.restore_member(self.gid, self.member.id)
            else:
                with self.assertRaisesRegex(group_pairing.GroupError, 'Too many group restorations'):
                    self.owner.service.restore_member(self.gid, self.member.id)
        self.net.now += 61
        self.owner.service.restore_member(self.gid, self.member.id)
        self.assertEqual(1, len(self.owner.saved['restorations']))


if __name__ == '__main__':
    unittest.main()
