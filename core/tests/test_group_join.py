"""A single desktop invitation, actual signed messages and synthetic endpoints only."""

import unittest

from core.group_pairing import GroupError
from core.tests.test_group_pairing import Network


class GroupJoinTests(unittest.TestCase):
    def setUp(self):
        self.net = Network()
        self.owner, self.first, self.second, self.member = [self.net.node(n) for n in (1, 2, 3, 4)]
        for node in (self.first, self.second, self.member):
            self.net.pair(self.owner, node)
        self.gid = self.owner.service.create_group('Synthetic group')
        for node in (self.first, self.second):
            self.owner.service.offer_group(self.gid, node.id)
            self.net.drain()
            node.service.approve(node.service.pending()[0]['id'])
            self.net.drain()

    def approve(self, node, kind):
        request = next(p for p in node.service.pending() if p['kind'] == kind)
        node.service.approve(request['id'])
        self.net.drain()

    def finish(self):
        for target in (self.first, self.second):
            self.approve(self.member, 'intro')
            self.approve(target, 'intro')

    def test_one_join_queues_all_desktops_without_approving_either_endpoint(self):
        rid = self.owner.service.join_group(self.gid, self.member.id, forward=True, reverse=False)
        self.net.drain()
        self.assertFalse(any(p['id'] == self.first.id for p in self.member.peers))
        self.approve(self.member, 'setup')
        self.assertEqual(1, sum(p['kind'] == 'intro' for p in self.member.service.pending()))
        self.assertFalse(any(p['id'] == self.member.id for p in self.first.peers))
        self.finish()
        tokens = []
        for target in (self.first, self.second):
            entry = next(p for p in self.member.peers if p['id'] == target.id)
            reciprocal = next(p for p in target.peers if p['id'] == self.member.id)
            self.assertEqual(entry['token'], reciprocal['token'])
            self.assertTrue(entry['send'])
            self.assertFalse(entry['allow_drive'])
            self.assertFalse(entry['clipboard_send'])
            self.assertFalse(reciprocal.get('files', False))
            self.assertEqual('', entry['side'])
            self.assertNotIn(entry['token'], repr(self.owner.saved))
            tokens.append(entry['token'])
        self.assertNotEqual(*tokens)
        self.assertFalse(any(p['id'] == rid for p in self.owner.service.pending()))

    def test_phone_joins_as_controller_but_cannot_manage_a_queue(self):
        phone = self.net.node(5, 'ios')
        self.net.pair(self.owner, phone)
        self.owner.service.join_group(self.gid, phone.id, forward=True, reverse=False)
        self.net.drain()
        self.approve(phone, 'setup')
        for target in (self.first, self.second):
            self.approve(phone, 'intro')
            self.approve(target, 'intro')
            self.assertFalse(next(p for p in target.peers if p['id'] == phone.id)['send'])
        with self.assertRaises(GroupError):
            phone.service.join_group(self.gid, self.first.id)

    def test_join_is_idempotent_and_directions_cannot_change_while_pending(self):
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.assertEqual(rid, self.owner.service.join_group(self.gid, self.member.id))
        with self.assertRaises(GroupError):
            self.owner.service.join_group(self.gid, self.member.id, forward=False)
        self.net.drain()
        self.approve(self.member, 'setup')
        self.assertEqual(1, len(self.owner.service.state['transactions']))

    def test_cancel_stops_the_remaining_queue_across_restart(self):
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.net.drain()
        self.approve(self.member, 'setup')
        self.owner.service.reject(rid)
        self.owner.restart()
        for node in (self.first, self.second, self.member):
            self.owner.service.on_link(node.id)
            node.service.on_link(self.owner.id)
        self.net.drain()
        self.owner.service.flush()
        self.net.drain()
        self.assertEqual([], self.second.service.pending())
        self.assertFalse(any(p['id'] == self.member.id for p in self.second.peers))

    def test_offline_target_waits_for_fresh_identity_after_restart(self):
        self.net.offline.add(self.first.id)
        self.owner.restart()
        self.owner.service.on_link(self.member.id)
        self.member.service.on_link(self.owner.id)
        self.owner.service.on_link(self.second.id)
        self.second.service.on_link(self.owner.id)
        self.net.drain()
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.net.drain()
        self.approve(self.member, 'setup')
        self.approve(self.member, 'intro')
        self.approve(self.second, 'intro')
        self.assertTrue(any(p['id'] == rid for p in self.owner.service.pending()))
        self.owner.restart()
        self.net.offline.clear()
        for node in (self.first, self.member):
            self.owner.service.on_link(node.id)
            node.service.on_link(self.owner.id)
        self.net.drain()
        self.approve(self.member, 'intro')
        self.approve(self.first, 'intro')
        self.assertFalse(any(p['id'] == rid for p in self.owner.service.pending()))

    def test_roster_is_frozen_and_expired_grants_need_an_explicit_retry(self):
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.net.drain()
        self.approve(self.member, 'setup')
        first_attempt = self.owner.service.state['joins'][rid]['started'][self.first.id]
        extra = self.net.node(6)
        self.net.pair(self.owner, extra)
        self.owner.service.offer_group(self.gid, extra.id)
        self.net.drain()
        self.approve(extra, 'setup')
        self.net.now += 181
        self.owner.service.flush()
        self.net.drain()
        self.assertNotIn(first_attempt, self.owner.service.state['transactions'])
        self.assertEqual(first_attempt, self.owner.service.state['joins'][rid]['started'][self.first.id])
        self.assertNotIn(extra.id, self.owner.service.state['joins'][rid]['targets'])
        self.owner.service.retry(rid)
        self.net.drain()
        self.approve(self.member, 'intro')
        self.approve(self.second, 'intro')
        self.assertNotEqual(first_attempt, self.owner.service.state['joins'][rid]['started'][self.first.id])
        self.assertEqual([], extra.service.pending())

    def test_forget_or_signed_removal_stops_a_queued_member(self):
        for action in ('forget', 'remove'):
            with self.subTest(action=action):
                self.setUp()
                rid = self.owner.service.join_group(self.gid, self.member.id)
                self.net.drain()
                self.approve(self.member, 'setup')
                if action == 'forget':
                    self.owner.service.forget_pair(self.member.id)
                else:
                    self.owner.service.remove(self.gid, self.member.id)
                self.owner.service.flush()
                self.net.drain()
                self.assertFalse(any(p['id'] == self.member.id for p in self.second.peers))
                with self.assertRaises(GroupError):
                    self.owner.service.retry(rid)

    def test_phone_reverse_and_non_boolean_directions_are_refused_before_setup(self):
        phone = self.net.node(5, 'android')
        self.net.pair(self.owner, phone)
        for choices in ({'reverse': True}, {'forward': 1}, {'reverse': 'false'}):
            with self.subTest(choices=choices), self.assertRaises(GroupError):
                self.owner.service.join_group(self.gid, phone.id, **choices)
        self.assertEqual({}, self.owner.service.state['joins'])
        self.assertEqual([], phone.service.pending())

    def test_failed_journal_write_sends_no_introduction(self):
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.net.drain()
        self.member.service.approve(self.member.service.pending()[0]['id'])
        original = self.owner.service._save
        def save(state):
            if state['joins'][rid]['started']:
                raise OSError('Synthetic queue write failure')
            original(state)
        self.owner.service._save = save
        with self.assertRaises(OSError):
            self.net.drain()
        self.assertEqual({}, self.owner.saved['joins'][rid]['started'])
        self.assertFalse(any(message['type'] == 'group_intro' for _, _, message in self.net.queue))

    def test_cancellation_is_one_durable_write_including_children(self):
        for cancel_child in (False, True):
            with self.subTest(cancel_child=cancel_child):
                self.setUp()
                rid = self.owner.service.join_group(self.gid, self.member.id)
                self.net.drain()
                self.approve(self.member, 'setup')
                iid = self.owner.service.state['joins'][rid]['started'][self.first.id]
                original = self.owner.service._save
                writes = []
                def save(state):
                    if writes:
                        raise OSError('Synthetic interruption after first cancellation write')
                    original(state)
                    writes.append(state)
                self.owner.service._save = save
                self.owner.service.reject(iid if cancel_child else rid)
                self.assertEqual(1, len(writes))
                self.assertTrue(self.owner.saved['joins'][rid]['cancelled'])
                self.assertNotIn(iid, self.owner.saved['transactions'])
                self.assertEqual('refused', self.owner.saved['used'][iid])

    def test_completed_join_allows_a_new_roster_without_repeating_saved_links(self):
        old = self.owner.service.join_group(self.gid, self.member.id)
        self.net.drain()
        self.approve(self.member, 'setup')
        self.finish()
        extra = self.net.node(6)
        self.net.pair(self.owner, extra)
        self.owner.service.offer_group(self.gid, extra.id)
        self.net.drain()
        self.approve(extra, 'setup')
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.assertNotEqual(old, rid)
        self.net.drain()
        self.approve(self.member, 'intro')
        self.approve(extra, 'intro')
        self.assertFalse(any(p['id'] == rid for p in self.owner.service.pending()))
        for node in (self.first, self.second, extra):
            self.assertEqual(1, sum(p['id'] == self.member.id for p in node.peers))

    def test_disconnected_target_does_not_consume_an_invitation(self):
        self.owner.service.on_unlink(self.first.id)
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.net.drain()
        self.approve(self.member, 'setup')
        self.assertNotIn(self.first.id, self.owner.service.state['joins'][rid]['started'])
        self.approve(self.member, 'intro')
        self.approve(self.second, 'intro')
        self.owner.service.on_link(self.first.id)
        self.first.service.on_link(self.owner.id)
        self.net.drain()
        self.approve(self.member, 'intro')
        self.approve(self.first, 'intro')
        self.assertFalse(any(p['id'] == rid for p in self.owner.service.pending()))

    def test_retry_prioritises_unattempted_targets_after_an_existing_pair_refuses(self):
        import copy
        self.net.pair(self.member, self.first)
        existing = copy.deepcopy(next(p for p in self.member.peers if p['id'] == self.first.id))
        reciprocal = copy.deepcopy(next(p for p in self.first.peers if p['id'] == self.member.id))
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.net.drain()
        self.approve(self.member, 'setup')
        existing_intro = next(p for p in self.member.service.pending() if p['kind'] == 'intro')
        self.member.service.reject(existing_intro['id'])
        self.assertEqual([], self.member.service.pending())
        self.net.now += 181
        self.owner.service.retry(rid)
        self.net.drain()
        self.assertTrue(any(p['kind'] == 'intro' for p in self.second.service.pending()))
        self.approve(self.member, 'intro')
        self.approve(self.second, 'intro')
        self.assertTrue(any(p['id'] == self.second.id for p in self.member.peers))
        self.assertEqual(existing, next(p for p in self.member.peers if p['id'] == self.first.id))
        self.assertEqual(reciprocal, next(p for p in self.first.peers if p['id'] == self.member.id))
        self.assertTrue(any(p['id'] == rid and p['kind'] == 'progress'
                            for p in self.owner.service.pending()))

    def test_retried_setup_is_always_durable_with_its_parent_reference(self):
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.net.drain()
        self.net.now += 181
        original = self.owner.service._save
        def save(state):
            for iid, offer in state['offers'].items():
                if offer['outgoing'] and offer['event']['body']['member']['id'] == self.member.id:
                    self.assertEqual(iid, state['joins'][rid]['setup'])
            original(state)
        self.owner.service._save = save
        self.owner.service.retry(rid)
        self.net.drain()
        self.approve(self.member, 'setup')
        self.finish()

    def test_cancelling_a_retry_also_refuses_a_late_earlier_setup_receipt(self):
        from core import group_crypto
        rid = self.owner.service.join_group(self.gid, self.member.id)
        self.net.drain()
        old = self.owner.service.state['joins'][rid]['setup']
        body = self.owner.service.state['offers'][old]['event']['body']
        receipt = {'type': 'group_setup', 'data': {'phase': 'accepted', 'body': body,
            'signature': group_crypto.sign(self.member.seed, 'setup-accepted', body)}}
        self.net.now += 181
        self.owner.service.retry(rid)
        self.owner.service.reject(rid)
        self.assertFalse(self.owner.service.handle(self.member.id, receipt))
        self.assertNotIn(self.member.id, self.owner.service.state['groups'][self.gid]['members'])


if __name__ == '__main__':
    unittest.main()
