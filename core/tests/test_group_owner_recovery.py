"""Owner recovery datagrams: no real network, key store or settings."""

import base64
import copy
import socket
import unittest
from unittest import mock

from core import group_crypto, group_recovery, pairing
from core.tests.test_group_pairing import Network, ident


class OwnerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.net = Network()
        self.owner, *self.members = [self.net.node(n) for n in (1, 2, 3, 4)]
        self.permissions = {}
        for node in self.members:
            self.net.pair(self.owner, node)
        self.gid = self.owner.service.create_group('Synthetic desk')
        for node in self.members:
            self.owner.service.offer_group(self.gid, node.id)
            self.net.drain()
            node.service.approve(next(p['id'] for p in node.service.pending() if p['kind'] == 'setup'))
            self.net.drain()
        self.old_tokens = {node.id: next(p['token'] for p in node.peers if p['id'] == self.owner.id)
                           for node in self.members}
        for index, node in enumerate(self.members):
            owner_pair = next(p for p in self.owner.peers if p['id'] == node.id)
            member_pair = next(p for p in node.peers if p['id'] == self.owner.id)
            owner_pair.update(send=index != 1, allow_drive=index == 1)
            member_pair.update(send=index == 1, allow_drive=index != 1)
        for node in (self.owner, *self.members):
            self.permissions[node.n] = {p['id']: {'group': p.get('group_id'), 'key': p.get('group_key'),
                'send': p.get('send') is True, 'allow_drive': p.get('allow_drive') is True}
                for p in node.peers if p.get('group_id')}
            node.service.recovery_permissions = lambda node=node: copy.deepcopy(self.permissions[node.n])

    def reset_owner(self):
        self.previous_owner = self.owner.id
        self.owner.id = ident(5)
        self.owner.descriptor['id'] = self.owner.id
        self.owner.peers = []
        self.owner.restart()
        self.owner.service.recovery_permissions = lambda: copy.deepcopy(self.permissions[self.owner.n])
        self.net.nodes.pop(self.previous_owner)
        self.net.nodes[self.owner.id] = self.owner

    def first_approval(self):
        self.net.pair(self.owner, self.members[0])

    def datagram_round(self):
        nodes = [self.owner, *self.members]
        by_address = {f'192.0.2.{node.n}': node for node in nodes}
        packets = []
        for node in nodes:
            for packet, route in node.service.recovery.messages():
                recipients = [by_address[route[0]]] if route else [other for other in nodes if other is not node]
                packets.extend((node, other, copy.deepcopy(packet)) for other in recipients)
        for source, target, packet in packets:
            self.assertLessEqual(len(group_recovery.wire(packet)), pairing.MAX_DATAGRAM_BYTES)
            target.service.recovery.receive(packet, (f'192.0.2.{source.n}', 24822))
        self.net.drain()

    def hello_challenge(self):
        self.reset_owner()
        self.first_approval()
        target = self.members[1]
        hello = next(packet for packet, _ in self.owner.service.recovery.messages() if packet['b']['t'] == target.id)
        self.assertTrue(target.service.recovery.receive(hello, ('192.0.2.1', 24822)))
        challenge = target.service.recovery.messages()[0][0]
        return target, hello, challenge

    def test_owner_reset_recovers_three_surviving_links_after_one_pair_approval(self):
        self.reset_owner()
        self.assertEqual([], self.owner.service.recovery.messages())
        self.first_approval()
        for _ in range(6):
            self.datagram_round()
        self.assertEqual(3, len(self.owner.peers))
        for index, node in enumerate(self.members):
            own = next(p for p in self.owner.peers if p['id'] == node.id)
            remote = next(p for p in node.peers if p['id'] == self.owner.id)
            self.assertNotEqual(self.old_tokens[node.id], own['token'])
            self.assertEqual(index != 1, own['send'])
            self.assertEqual(index == 1, own['allow_drive'])
            self.assertEqual(index == 1, remote['send'])
            self.assertEqual(index != 1, remote['allow_drive'])
            if index:
                self.assertFalse(self.owner.service.allowed(node.id))
                self.assertFalse(node.service.allowed(self.owner.id))
            self.assertEqual(own['token'], remote['token'])
            self.assertFalse(any(p['id'] == self.previous_owner for p in node.peers))
            self.owner.service.on_link(node.id)
            node.service.on_link(self.owner.id)
            self.net.drain()
            self.assertTrue(self.owner.service.allowed(node.id))
            self.assertTrue(node.service.allowed(self.owner.id))
        self.assertEqual(0, self.owner.service.status()[0]['pending_reconnections'])
        for node in (self.owner, *self.members):
            for tx in node.saved['bootstraps'].values():
                if tx.get('stored'):
                    self.assertNotIn('secret', tx)
            for peer in node.peers:
                self.assertNotIn(peer['token'], repr(node.saved['bootstraps']))

    def test_forged_owner_or_changed_challenge_cannot_store_a_pair(self):
        target, hello, challenge = self.hello_challenge()
        forged = copy.deepcopy(hello)
        forged['b']['r'] = 'f' * 32
        forged['s'] = group_crypto.sign(b'z' * 32, 'recover-hello', forged['b'])
        self.assertFalse(target.service.recovery.receive(forged, ('192.0.2.1', 24822)))
        changed = copy.deepcopy(challenge)
        changed['b']['a'] = 3
        self.assertFalse(self.owner.service.recovery.receive(changed, ('192.0.2.3', 24822)))
        self.assertFalse(any(p['id'] == target.id for p in self.owner.peers))

    def _recipient_alias(self, target, challenge, alias):
        packet = copy.deepcopy(challenge)
        packet['b']['t'] = alias
        packet['s'] = group_crypto.sign(target.seed, 'recover-challenge', packet['b'])
        return packet

    def _recipient_receipt(self, target, hello, challenge):
        transcript = {'hello': hello['b'], 'answer': challenge['b']}
        tx = target.saved['bootstraps'][hello['b']['r']]
        _, _, key = group_crypto.derive(base64.b64decode(tx['secret']), hello['b']['x'], transcript)
        body = {'r': hello['b']['r'], 'h': group_crypto.digest(transcript),
                'tag': group_crypto.confirm(key, 'recover-recipient', transcript)}
        return {'type': group_recovery.TYPE, 'phase': 'stored', 'b': body,
                's': group_crypto.sign(target.seed, 'recover-stored', body)}

    def test_recovery_recipient_cannot_claim_self_or_an_independently_pinned_id(self):
        target, _, challenge = self.hello_challenge()
        for alias in (self.owner.id, self.members[2].id):
            with self.subTest(alias=alias):
                before = copy.deepcopy(self.owner.saved)
                packet = self._recipient_alias(target, challenge, alias)
                self.assertFalse(self.owner.service.recovery.receive(packet, ('192.0.2.3', 24822)))
                self.assertEqual(before, self.owner.saved)

    def test_recovery_owner_cannot_claim_self_or_an_independently_pinned_id(self):
        target, hello, _ = self.hello_challenge()
        other = self.members[2].service.identity
        target.service._commit(lambda state: state['pins'].__setitem__(other['id'], other))
        for alias in (target.id, other['id']):
            with self.subTest(alias=alias):
                packet = copy.deepcopy(hello)
                packet['b']['r'] = 'f' * 32
                packet['b']['o'] = alias
                packet['s'] = group_crypto.sign(self.owner.seed, 'recover-hello', packet['b'])
                before = copy.deepcopy(target.saved)
                self.assertFalse(target.service.recovery.receive(packet, ('192.0.2.1', 24822)))
                self.assertEqual(before, target.saved)

    def test_recovery_rechecks_a_new_identity_pin_before_installing(self):
        target, hello, challenge = self.hello_challenge()
        alias = ident(9)
        challenge = self._recipient_alias(target, challenge, alias)
        self.assertTrue(self.owner.service.recovery.receive(challenge, ('192.0.2.3', 24822)))
        independent = dict(self.members[2].service.identity, id=alias)
        self.owner.service._commit(lambda state: state['pins'].__setitem__(alias, independent))
        roster = copy.deepcopy(self.owner.saved['groups'][self.gid]['members'])
        receipt = self._recipient_receipt(target, hello, challenge)
        self.assertFalse(self.owner.service.recovery.receive(receipt, ('192.0.2.3', 24822)))
        self.assertEqual(independent, self.owner.saved['pins'][alias])
        self.assertEqual(roster, self.owner.saved['groups'][self.gid]['members'])
        self.assertFalse(any(peer['id'] == alias for peer in self.owner.peers))

    def test_committed_recovery_resume_cannot_replace_a_retained_identity_pin(self):
        target, hello, challenge = self.hello_challenge()
        alias = ident(9)
        challenge = self._recipient_alias(target, challenge, alias)
        self.assertTrue(self.owner.service.recovery.receive(challenge, ('192.0.2.3', 24822)))
        receipt = self._recipient_receipt(target, hello, challenge)
        rid = hello['b']['r']
        with mock.patch.object(self.owner.service, '_install', side_effect=OSError('Synthetic interrupted write')):
            with self.assertRaises(OSError):
                self.owner.service.recovery.receive(receipt, ('192.0.2.3', 24822))
        independent = dict(self.members[2].service.identity, id=alias)
        self.owner.saved['pins'][alias] = independent
        self.owner.saved['groups'][self.gid]['members'][alias] = independent
        self.assertTrue(self.owner.saved['bootstraps'][rid]['committed'])
        with self.assertRaisesRegex(ValueError, 'identity'):
            self.owner.restart()
        self.assertEqual(independent, self.owner.saved['pins'][alias])
        self.assertFalse(any(peer['id'] == alias for peer in self.owner.peers))

    def test_expired_nonce_and_prior_process_challenge_are_rejected(self):
        target, _, challenge = self.hello_challenge()
        self.owner.restart()
        self.owner.service.recovery_permissions = lambda: copy.deepcopy(self.permissions[self.owner.n])
        self.assertFalse(self.owner.service.recovery.receive(challenge, ('192.0.2.3', 24822)))
        self.net.now += 61
        self.assertFalse(self.owner.service.recovery.receive(challenge, ('192.0.2.3', 24822)))
        self.assertFalse(any(p['id'] == target.id for p in self.owner.peers))

    def test_cancelling_approval_or_removing_target_during_nonce_exchange_blocks_installation(self):
        target, _, challenge = self.hello_challenge()
        request = next(iter(self.owner.saved['restorations']))
        self.owner.service.reject(request)
        self.assertEqual([], self.owner.service.recovery.messages())
        self.assertFalse(self.owner.service.recovery.receive(challenge, ('192.0.2.3', 24822)))
        target.service.forget_pair(self.previous_owner)
        self.assertFalse(any(p['id'] == self.owner.id for p in target.peers))

    def test_group_removal_during_nonce_exchange_blocks_signed_recipient_receipt(self):
        target, _, challenge = self.hello_challenge()
        self.owner.service.remove(self.gid, target.id)
        self.net.drain()
        self.assertFalse(self.owner.service.recovery.receive(challenge, ('192.0.2.3', 24822)))
        self.assertFalse(any(p['id'] == target.id for p in self.owner.peers))

    def test_commit_interruption_retries_then_scrubs_ephemeral_material(self):
        target, _, challenge = self.hello_challenge()
        self.assertTrue(self.owner.service.recovery.receive(challenge, ('192.0.2.3', 24822)))
        confirm = next(packet for packet, _ in self.owner.service.recovery.messages()
                       if packet['phase'] == 'confirm' and packet['b']['r'] == challenge['b']['r'])
        with mock.patch.object(target.service, '_install', side_effect=OSError('Synthetic interrupted write')):
            with self.assertRaises(OSError):
                target.service.recovery.receive(confirm, ('192.0.2.1', 24822))
        target.restart()
        tx = target.saved['bootstraps'][challenge['b']['r']]
        self.assertTrue(tx['stored'])
        self.assertNotIn('secret', tx)
        self.assertTrue(any(p['id'] == self.owner.id for p in target.peers))

    def test_local_withdrawal_after_challenge_refuses_confirmation(self):
        target, _, challenge = self.hello_challenge()
        self.assertTrue(self.owner.service.recovery.receive(challenge, ('192.0.2.3', 24822)))
        confirm = next(packet for packet, _ in self.owner.service.recovery.messages()
                       if packet['phase'] == 'confirm' and packet['b']['r'] == challenge['b']['r'])
        target.service.forget_pair(self.previous_owner)
        self.assertFalse(target.service.recovery.receive(confirm, ('192.0.2.1', 24822)))

    def test_stored_replay_and_restart_cannot_rederive_lost_pair_credentials(self):
        self.reset_owner()
        self.first_approval()
        for _ in range(6):
            self.datagram_round()
        target = self.members[1]
        packet = target.service.recovery.messages()[0][0]
        self.owner.peers = [p for p in self.owner.peers if p['id'] != target.id]
        self.owner.restart()
        self.assertTrue(self.owner.service.recovery.receive(packet, ('192.0.2.3', 24822)))
        self.assertFalse(any(p['id'] == target.id for p in self.owner.peers))

    def test_existing_pairing_socket_ticks_recovery_while_code_is_closed(self):
        recovery = mock.Mock()
        recovery.recovery_messages.return_value = []
        service = pairing.PairingService('Synthetic desktop', bytes([1]) * 16, 'linux', lambda: 24820,
            lambda: [], lambda *_: None, group_recovery=recovery, clock=lambda: 1000)
        self.assertFalse(service.host.active)
        sock = mock.Mock()
        sock.getsockname.return_value = ('192.0.2.1', 24822)
        sock.recvfrom.side_effect = socket.timeout
        recovery.recovery_messages.side_effect = lambda: service._stop.set() or []
        with mock.patch.object(pairing, '_udp_socket', return_value=sock), \
                mock.patch.object(pairing, '_local_ipv4_addresses', return_value=['192.0.2.1']), \
                mock.patch.object(pairing, 'pairing_address', return_value='192.0.2.1'):
            service._run()
        recovery.recovery_messages.assert_called_once()
        packet = {'type': group_recovery.TYPE, 'phase': 'hello', 'b': {}, 's': ''}
        service._dispatch(mock.Mock(), packet, ('192.0.2.4', 24822), 1000, {}, {})
        recovery.recovery_receive.assert_called_once_with(packet, ('192.0.2.4', 24822))


if __name__ == '__main__':
    unittest.main()
