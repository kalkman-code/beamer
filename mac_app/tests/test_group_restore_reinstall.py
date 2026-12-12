"""Real settings/GroupRuntime adapters, with synthetic keys and in-memory network delivery."""

import copy
from pathlib import Path
import tempfile
import threading
import unittest

import settings_store
from core import group_crypto, group_runtime, protocol, receiver
from core.tests.test_group_pairing import Network, ident
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]


class RuntimeNode:
    def __init__(self, net, path, protected):
        self.net = net
        self.store = settings_store.SettingsStore(path)
        raw = self.store.current()
        self.id = raw['machine_id']
        self.descriptor = dict(id=self.id, name='Synthetic reinstall', platform='macos', port=24820)
        self.book = receiver.PeerBook(self.store.current, self.store.save_settings, self.store.lock)
        self.runtime = group_runtime.GroupRuntime(self.descriptor, path.with_name('group-state.json'), self.book,
            self.send, lambda: None, seed_provider=protected)
        self.service = self.runtime.service
        self.service.clock = lambda: net.now
        net.nodes[self.id] = self

    @property
    def peers(self):
        return self.store.current()['peers']

    @peers.setter
    def peers(self, entries):
        settings = copy.deepcopy(self.store.current())
        settings['peers'] = entries
        self.store.save_settings(settings)

    def send(self, target, message):
        if target in self.net.offline:
            return False
        self.net.queue.append((self.id, target, copy.deepcopy(message)))
        return True


class GroupRestoreReinstallTests(unittest.TestCase):
    def pair(self, a, b):
        for one, other in ((a, b), (b, a)):
            entry = dict(other.service.identity, token=protocol.id_text(bytes([len(one.peers) + 40]) * 32),
                         send=True, allow_drive=True, host='192.0.2.10', paired_at=self.net.now)
            if isinstance(one, RuntimeNode):
                entry = {**settings_store.PEER_DEFAULTS, **entry}
            one.peers = one.peers + [entry]
            if isinstance(one, RuntimeNode) and one.service.state['groups']:
                self.assertFalse(one.book.group_input_allowed(other.id))
        a.service.on_link(b.id)
        b.service.on_link(a.id)
        self.net.drain()

    def test_missing_settings_reuses_protected_key_and_pair_approval_restores_group(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'docs', prefix='group-reinstall-') as directory:
            path = Path(directory) / 'settings.json'
            self.net = Network()
            owner, target = self.net.node(1), self.net.node(2)
            seeds, lookups = {}, []

            def protected(machine_id, _path):
                lookups.append(machine_id)
                return seeds.setdefault(machine_id, bytes([37 + len(seeds)]) * 32)

            member = RuntimeNode(self.net, path, protected)
            old_id, old_key = member.id, member.service.identity['key']
            self.pair(owner, member)
            self.pair(owner, target)
            gid = owner.service.create_group('Synthetic desk')
            for node in (member, target):
                owner.service.offer_group(gid, node.id)
                self.net.drain()
                pending = node.service.pending()
                self.assertTrue(pending, (node.id, len(node.service.state['pins']),
                                         sorted(node.service.state['offers'])))
                node.service.approve(next(p['id'] for p in pending if p['kind'] == 'setup'))
                self.net.drain()
            owner.service.introduce(gid, member.id, target.id, forward=True, reverse=False)
            self.net.drain()
            for node in (member, target):
                node.service.approve(next(p['id'] for p in node.service.pending() if p['kind'] == 'intro'))
                self.net.drain()
            target_snapshot = {p['id']: {'group': p.get('group_id'), 'key': p.get('group_key'),
                'send': p.get('send') is True, 'allow_drive': p.get('allow_drive') is True}
                for p in target.peers if p.get('group_id')}
            target.service.recovery_permissions = lambda: copy.deepcopy(target_snapshot)
            old_token = next(p['token'] for p in member.peers if p['id'] == target.id)
            bootstrap = next(p for p in member.peers if p['id'] == owner.id)
            member.store.set_peer(bootstrap['token'], allow_drive=False)
            path.rename(path.with_name('before-reinstall.json'))
            replacement = RuntimeNode(self.net, path, protected)
            self.assertNotEqual(old_id, replacement.id)
            self.assertEqual(old_id, lookups[-1])
            self.assertEqual(old_key, replacement.service.identity['key'])
            self.assertEqual(old_key, group_crypto.public_key(seeds[old_id]))
            owner.peers = [p for p in owner.peers if p['id'] != old_id]
            self.pair(owner, replacement)
            restored = next(p for p in replacement.peers if p['id'] == target.id)
            reciprocal = next(p for p in target.peers if p['id'] == replacement.id)
            self.assertEqual(restored['token'], reciprocal['token'])
            self.assertNotEqual(old_token, restored['token'])
            self.assertTrue(restored['send'])
            self.assertFalse(restored['allow_drive'])
            self.assertFalse(reciprocal['send'])
            self.assertTrue(reciprocal['allow_drive'])
            self.assertFalse(any(p['id'] == old_id for p in target.peers))
            self.assertFalse(next(p for p in replacement.peers if p['id'] == owner.id)['allow_drive'])
            self.assertEqual([], replacement.service.pending())
            restarted = RuntimeNode(self.net, path, protected)
            self.assertEqual(old_id, lookups[-1])
            self.assertEqual(old_key, restarted.service.identity['key'])

    def recovery_fixture(self, directory):
        self.net = Network()
        owner, member = self.net.node(1), self.net.node(2)
        target = RuntimeNode(self.net, Path(directory) / 'settings.json', lambda *_: b't' * 32)
        for node in (member, target):
            self.pair(owner, node)
        gid = owner.service.create_group('Synthetic desk')
        for node in (member, target):
            owner.service.offer_group(gid, node.id)
            self.net.drain()
            node.service.approve(next(p['id'] for p in node.service.pending() if p['kind'] == 'setup'))
            self.net.drain()
        archives = {}
        for node in (owner, member):
            archives[node.n] = {p['id']: {'group': p.get('group_id'), 'key': p.get('group_key'),
                'send': p.get('send') is True, 'allow_drive': p.get('allow_drive') is True}
                for p in node.peers if p.get('group_id')}
            node.service.recovery_permissions = lambda node=node: copy.deepcopy(archives[node.n])
        return owner, member, target, gid, archives

    def test_owner_challenge_then_permission_toggle_is_capped_under_the_settings_write_lock(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'docs', prefix='group-owner-race-') as directory:
            owner, member, target, gid, archives = self.recovery_fixture(directory)
            old_owner = owner.id
            previous = next(p for p in target.peers if p['id'] == old_owner)
            owner.id = ident(5)
            owner.descriptor['id'] = owner.id
            owner.peers = []
            owner.restart()
            owner.service.recovery_permissions = lambda: copy.deepcopy(archives[owner.n])
            self.net.nodes.pop(old_owner)
            self.net.nodes[owner.id] = owner
            self.pair(owner, member)
            hello = next(packet for packet, _ in owner.service.recovery.messages() if packet['b']['t'] == target.id)
            self.assertTrue(target.runtime.recovery_receive(hello, ('192.0.2.1', 24822)))
            challenge = target.runtime.recovery_messages()[0][0]
            self.assertTrue(challenge['b']['a'] & 2)
            target.store.set_peer(previous['token'], allow_drive=False)
            self.assertTrue(owner.service.recovery.receive(challenge, ('192.0.2.3', 24822)))
            confirm = next(packet for packet, _ in owner.service.recovery.messages() if packet['phase'] == 'confirm')
            load = target.runtime.permissions.load
            def locked_load():
                self.assertTrue(target.book.lock._is_owned())
                return load()
            with mock.patch.object(target.runtime.permissions, 'load', side_effect=locked_load):
                self.assertTrue(target.runtime.recovery_receive(confirm, ('192.0.2.1', 24822)))
            installed = next(p for p in target.peers if p['id'] == owner.id)
            self.assertNotEqual(previous['token'], installed['token'])
            self.assertFalse(installed['allow_drive'])
            self.assertFalse(target.book.group_input_allowed(owner.id))

    def test_member_restore_grant_cannot_reenable_a_late_local_permission_reduction(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'docs', prefix='group-member-race-') as directory:
            owner, member, target, gid, archives = self.recovery_fixture(directory)
            owner.service.introduce(gid, member.id, target.id, forward=True, reverse=False)
            self.net.drain()
            for node in (member, target):
                node.service.approve(next(p['id'] for p in node.service.pending() if p['kind'] == 'intro'))
                self.net.drain()
            archives[member.n] = {p['id']: {'group': p.get('group_id'), 'key': p.get('group_key'),
                'send': p.get('send') is True, 'allow_drive': p.get('allow_drive') is True}
                for p in member.peers if p.get('group_id')}
            previous = next(p for p in target.peers if p['id'] == member.id)
            original = target.service._receive_intro
            def receive(peer, data):
                if data['grant'].get('recovery'):
                    target.store.set_peer(previous['token'], allow_drive=False)
                return original(peer, data)
            member.peers = []
            member.restart()
            member.service.recovery_permissions = lambda: copy.deepcopy(archives[member.n])
            owner.peers = [p for p in owner.peers if p['id'] != member.id]
            with mock.patch.object(target.service, '_receive_intro', side_effect=receive):
                self.pair(owner, member)
            installed = next(p for p in target.peers if p['id'] == member.id)
            self.assertNotEqual(previous['token'], installed['token'])
            self.assertFalse(installed['allow_drive'])

    def test_expected_absence_rejects_a_fresh_pair_created_after_recovery_acceptance(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'docs', prefix='group-fresh-pair-race-') as directory:
            owner, member, target, gid, _ = self.recovery_fixture(directory)
            self.pair(target, member)
            fresh = copy.deepcopy(next(p for p in target.peers if p['id'] == member.id))
            recovery = dict(fresh, token=protocol.id_text(b'r' * 32), group_id=gid,
                group_key=member.service.identity['key'], group_generation=1, group_sponsor=owner.id,
                group_recovery_consent={'previous': member.id, 'old_token': ''})
            with self.assertRaisesRegex(ValueError, 'pairing changed'):
                target.runtime._install(recovery)
            self.assertEqual(fresh, next(p for p in target.peers if p['id'] == member.id))


if __name__ == '__main__':
    unittest.main()
