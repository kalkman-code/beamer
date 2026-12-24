"""Existing direct pairs join through endpoint consent without replacing credentials."""

import copy
import unittest

from core import group_crypto as crypto
from core.tests import test_group_join


class ExistingPairTests(unittest.TestCase):
    setUp = test_group_join.GroupJoinTests.setUp
    approve = test_group_join.GroupJoinTests.approve

    def start(self):
        self.net.pair(self.member, self.first)
        self.before = [copy.deepcopy(node.peers) for node in (self.member, self.first)]
        rid = self.owner.service.join_group(self.gid, self.member.id, forward=False, reverse=False)
        self.net.drain()
        self.approve(self.member, 'setup')
        return rid

    def test_existing_pair_needs_both_approvals_then_completes_the_whole_queue(self):
        rid = self.start()
        self.assertTrue(any(p['kind'] == 'intro' for p in self.member.service.pending()))
        self.approve(self.member, 'intro')
        self.assertEqual(self.before[1], self.first.peers)
        self.assertTrue(any(p['id'] == rid for p in self.owner.service.pending()))
        self.approve(self.first, 'intro')
        for index, (node, other) in enumerate(((self.member, self.first), (self.first, self.member))):
            old = next(p for p in self.before[index] if p['id'] == other.id)
            entry = next(p for p in node.peers if p['id'] == other.id)
            self.assertEqual(old, {k: v for k, v in entry.items() if not k.startswith('group_')})
            self.assertEqual(self.gid, entry['group_id'])
            self.assertTrue(entry['group_existing'])
            self.assertNotIn(entry['token'], repr(self.owner.saved))
        self.approve(self.member, 'intro')
        self.approve(self.second, 'intro')
        self.assertFalse(any(p['id'] == rid for p in self.owner.service.pending()))
        self.owner.service.remove(self.gid, self.member.id)
        self.net.drain()
        self.assertFalse(any(p['id'] == self.member.id for p in self.first.peers))

    def test_mismatched_credentials_cannot_enrol_or_complete(self):
        self.start()
        self.first.peers[-1]['token'] = 'synthetic-replaced-token'
        self.approve(self.member, 'intro')
        with self.assertRaises(ValueError):
            self.approve(self.first, 'intro')
        self.assertFalse(next(p for p in self.member.peers if p['id'] == self.first.id).get('group_id'))

    def test_rejection_cancellation_and_expiry_cannot_complete(self):
        for action in ('reject', 'cancel', 'expire'):
            with self.subTest(action=action):
                self.setUp()
                rid = self.start()
                request = next(p['id'] for p in self.first.service.pending() if p['kind'] == 'intro')
                self.approve(self.member, 'intro')
                if action == 'reject':
                    self.first.service.reject(request)
                elif action == 'cancel':
                    self.owner.service.reject(rid)
                else:
                    self.net.now += 181
                if action != 'reject':
                    try:
                        self.first.service.approve(request)
                    except ValueError:
                        pass
                self.net.drain()
                self.assertFalse(any(tx.get('stored') for tx in self.owner.saved['transactions'].values()))

    def test_saved_receipts_survive_restart_and_lost_delivery(self):
        rid = self.start()
        self.approve(self.member, 'intro')
        request = next(p['id'] for p in self.first.service.pending() if p['kind'] == 'intro')
        self.first.service.approve(request)
        self.net.offline.add(self.owner.id)
        self.net.drain()
        for node in (self.owner, self.member, self.first):
            node.restart()
        self.net.offline.clear()
        for a, b in ((self.owner, self.member), (self.owner, self.first), (self.member, self.first)):
            a.service.on_link(b.id)
            b.service.on_link(a.id)
            self.net.drain()
        for node in (self.owner, self.member, self.first):
            node.service.flush()
            self.net.drain()
        tx = self.owner.saved['transactions'][self.owner.saved['joins'][rid]['started'][self.first.id]]
        self.assertTrue(tx.get('stored'))

    def test_signed_but_different_pair_tokens_cannot_fake_completion(self):
        rid = self.start()
        self.first.peers[-1]['token'] = 'synthetic-different-pair'
        self.first.service.on_link(self.member.id)
        self.member.service.on_link(self.first.id)
        self.net.drain()
        self.approve(self.member, 'intro')
        with self.assertRaisesRegex(ValueError, 'credentials do not match'):
            self.approve(self.first, 'intro')
        self.net.drain()
        tx = self.owner.saved['transactions'][self.owner.saved['joins'][rid]['started'][self.first.id]]
        self.assertFalse(tx.get('stored'))
        for one, other in ((self.member, self.first), (self.first, self.member)):
            self.assertFalse(next(p for p in one.peers if p['id'] == other.id).get('group_id'))

    def test_forgery_rebinding_and_early_saved_receipt_are_refused(self):
        rid = self.start()
        self.approve(self.member, 'intro')
        iid = self.owner.saved['joins'][rid]['started'][self.first.id]
        proof = self.member.saved['transactions'][iid]['existing_consents'][self.member.id]
        original = {'type': 'group_exchange', 'data': {'id': iid, 'from': self.member.id,
            'to': self.first.id, 'phase': 'existing', 'body': proof}}
        for change in ('signature', 'grant', 'sender', 'saved'):
            with self.subTest(change=change):
                message = copy.deepcopy(original)
                data = message['data']
                if change == 'signature':
                    data['body']['signature'] = 'forged'
                elif change == 'grant':
                    data['body']['grant'] = '0' * 64
                elif change == 'sender':
                    data['from'], data['to'] = self.first.id, self.member.id
                else:
                    data['phase'] = 'existing_saved'
                    value = {k: proof[k] for k in ('grant', 'tag', 'permissions')}
                    data['body']['signature'] = crypto.sign(self.member.seed, 'existing_saved', value)
                self.assertFalse(self.owner.service.handle(data['from'], message))
        self.owner.service.reject(rid)
        self.assertFalse(self.owner.service.handle(self.member.id, original))

    def test_no_receipt_is_emitted_before_durable_approval(self):
        self.start()
        request = next(p['id'] for p in self.member.service.pending() if p['kind'] == 'intro')
        self.member.fail_save = True
        with self.assertRaises(OSError):
            self.member.service.approve(request)
        self.assertFalse(self.net.queue)
        self.assertFalse(self.member.saved['transactions'][request].get('approved'))

    def test_revocation_withdrawal_and_other_group_refuse_enrolment(self):
        for action in ('revoke', 'forget', 'other_group', 'unlink'):
            with self.subTest(action=action):
                self.setUp()
                self.start()
                self.approve(self.member, 'intro')
                request = next(p['id'] for p in self.first.service.pending() if p['kind'] == 'intro')
                if action == 'revoke':
                    self.owner.service.remove(self.gid, self.member.id)
                    self.net.drain()
                elif action == 'forget':
                    self.first.service.forget_pair(self.member.id)
                elif action == 'other_group':
                    self.first.peers[-1]['group_id'] = 'different-group'
                else:
                    self.first.service.on_unlink(self.member.id)
                with self.assertRaises(ValueError):
                    self.first.service.approve(request)
                self.assertFalse(any(tx.get('stored') for tx in self.owner.saved['transactions'].values()))

    def test_failed_install_does_not_report_saved_and_retries_without_new_token(self):
        rid = self.start()
        self.approve(self.member, 'intro')
        install = self.member.service._install
        def fail(_entry):
            raise OSError('Synthetic settings failure')
        self.member.service._install = fail
        self.first.service.approve(next(p['id'] for p in self.first.service.pending() if p['kind'] == 'intro'))
        with self.assertRaises(OSError):
            self.net.drain()
        tx = self.owner.saved['transactions'][self.owner.saved['joins'][rid]['started'][self.first.id]]
        self.assertFalse(tx.get('stored'))
        self.member.service._install = install
        self.member.service.flush()
        self.net.drain()
        self.assertTrue(self.owner.saved['transactions'][tx['grant']['id']].get('stored'))

    def test_legacy_endpoint_leaves_existing_target_pending_without_starving_new_pairs(self):
        self.net.pair(self.member, self.first)
        before = [copy.deepcopy(node.peers) for node in (self.member, self.first)]
        receive = self.member.service._receive_intro
        def legacy(peer, data):
            if data['grant']['target']['id'] == self.first.id:
                raise ValueError('Already paired or peer list full')
            return receive(peer, data)
        self.member.service._receive_intro = legacy
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.net.drain()
        self.approve(self.member, 'setup')
        self.net.now += 181
        self.owner.service.retry(rid)
        self.net.drain()
        self.approve(self.member, 'intro')
        self.approve(self.second, 'intro')
        self.assertTrue(any(p['id'] == rid for p in self.owner.service.pending()))
        for old_peers, node, other in zip(before, (self.member, self.first), (self.first, self.member)):
            self.assertEqual(next(p for p in old_peers if p['id'] == other.id),
                             next(p for p in node.peers if p['id'] == other.id))

    def test_both_saved_receipts_are_required_and_replay_finishes_after_expiry(self):
        rid = self.start()
        self.approve(self.member, 'intro')
        send = self.first.send
        def drop_saved(target, message):
            if message['type'] == 'group_exchange' and message['data']['phase'] == 'existing_saved':
                return True
            return send(target, message)
        self.first.service._send = drop_saved
        self.approve(self.first, 'intro')
        iid = self.owner.saved['joins'][rid]['started'][self.first.id]
        self.assertEqual(1, len(self.owner.saved['transactions'][iid]['existing_receipts']))
        self.assertFalse(self.owner.saved['transactions'][iid].get('stored'))
        self.net.now += 181
        self.first.service._send = send
        self.first.service.flush()
        self.net.drain()
        self.assertTrue(self.owner.saved['transactions'][iid]['stored'])

    def test_only_one_end_having_a_pair_cannot_create_or_replace_credentials(self):
        rid = self.start()
        self.first.forget(self.member.id)
        self.approve(self.member, 'intro')
        request = next(p['id'] for p in self.first.service.pending() if p['kind'] == 'intro')
        with self.assertRaises(ValueError):
            self.first.service.approve(request)
        self.net.drain()
        self.assertFalse(any(p['id'] == self.member.id for p in self.first.peers))
        iid = self.owner.saved['joins'][rid]['started'][self.first.id]
        self.assertFalse(self.owner.saved['transactions'][iid].get('stored'))

    def test_lost_consent_delivery_finishes_after_expiry_without_new_approval(self):
        rid = self.start()
        self.approve(self.member, 'intro')
        send = self.owner.send
        def drop_consent(target, message):
            if (target == self.member.id and message['type'] == 'group_exchange'
                    and message['data']['phase'] == 'existing'):
                return True
            return send(target, message)
        self.owner.service._send = drop_consent
        self.approve(self.first, 'intro')
        self.net.now += 181
        self.member.restart()
        self.owner.service._send = send
        for other in (self.owner, self.first):
            self.member.service.on_link(other.id)
            other.service.on_link(self.member.id)
            self.net.drain()
        self.owner.service.flush()
        self.net.drain()
        iid = self.owner.saved['joins'][rid]['started'][self.first.id]
        self.assertTrue(self.owner.saved['transactions'][iid].get('stored'))

    def test_restore_ceilings_come_from_signed_existing_permissions(self):
        self.start()
        self.approve(self.member, 'intro')
        self.approve(self.first, 'intro')
        previous = next(p['token'] for p in self.member.peers if p['id'] == self.first.id)
        self.approve(self.member, 'intro')
        self.approve(self.second, 'intro')
        snapshots = {}
        for node in (self.member, self.first, self.second):
            snapshots[node.id] = {p['id']: {'group': p.get('group_id'), 'key': p.get('group_key'),
                'send': p.get('send') is True, 'allow_drive': p.get('allow_drive') is True} for p in node.peers}
            node.service.recovery_permissions = lambda node=node: copy.deepcopy(snapshots[node.id])
        self.member.peers = []
        self.member.restart()
        self.member.service.recovery_permissions = lambda: copy.deepcopy(snapshots[self.member.id])
        self.owner.peers = [p for p in self.owner.peers if p['id'] != self.member.id]
        self.net.pair(self.owner, self.member)
        restoration = self.owner.service.restore_member(self.gid, self.member.id)
        self.net.drain()
        body = self.owner.saved['restorations'][restoration]['event']['body']
        self.assertEqual({'forward': True, 'reverse': True}, body['ceilings'][self.first.id])
        restored = next(p for p in self.member.peers if p['id'] == self.first.id)
        self.assertNotEqual(previous, restored['token'])
        self.assertTrue(restored['send'])
        self.assertTrue(restored['allow_drive'])

    def test_explicit_retry_replaces_an_expired_single_approval_with_fresh_consent(self):
        rid = self.start()
        self.approve(self.member, 'intro')
        old = self.owner.saved['joins'][rid]['started'][self.first.id]
        self.net.now += 181
        self.owner.service.retry(rid)
        self.net.drain()
        self.approve(self.member, 'intro')
        self.approve(self.second, 'intro')
        self.owner.service.retry(rid)
        self.net.drain()
        request = next(p['id'] for p in self.member.service.pending() if p['kind'] == 'intro')
        self.assertNotEqual(old, request)
        self.assertNotIn(old, self.member.saved['transactions'])
        self.approve(self.member, 'intro')
        self.approve(self.first, 'intro')
        self.assertFalse(any(p['id'] == rid for p in self.owner.service.pending()))

