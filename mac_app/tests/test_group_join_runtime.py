"""Native join action through actual settings, runtime and signed service adapters."""

import copy
import hashlib
from pathlib import Path
import tempfile
import unittest

import AppKit

from group_controls import GroupControls
from core import group_runtime, protocol
from core.tests.test_group_pairing import Network
from mac_app.tests.test_group_restore_reinstall import RuntimeNode


class RuntimeNetwork(Network):
    def drain(self):
        for _ in range(1000):
            if not self.queue:
                return
            source, target, message = self.queue.pop(0)
            if source not in self.offline and target not in self.offline:
                if not self.nodes[target].runtime.handle(source, message):
                    self.errors = getattr(self, 'errors', []) + [(message['type'], message['data'].get('phase'))]
        self.fail_loop()

    def link(self, a, b):
        for one, other in ((a, b), (b, a)):
            one.runtime.connection(other.id, True, [group_runtime.CAPABILITY])
        self.drain()

    def pair(self, a, b):
        self.pair_generation += 1
        token = protocol.id_text(hashlib.sha256(str(self.pair_generation).encode()).digest())
        for one, other in ((a, b), (b, a)):
            from settings_store import PEER_DEFAULTS
            entry = {**PEER_DEFAULTS, **other.service.identity, 'token': token, 'send': True,
                     'allow_drive': True, 'host': '192.0.2.10', 'paired_at': self.now}
            one.peers = one.peers + [copy.deepcopy(entry)]
        self.link(a, b)


class GroupJoinRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def approve(self, node, kind):
        request = next(p for p in node.runtime.view()['pending'] if p['kind'] == kind)
        node.runtime.call('approve', request['id'])
        self.net.drain()

    def test_native_existing_pair_approvals_preserve_settings_and_complete_join(self):
        with tempfile.TemporaryDirectory(prefix='ENROL-', dir=Path(__file__).resolve().parents[2] / 'docs') as directory:
            self.net = RuntimeNetwork()
            nodes = []
            for n in range(3):
                path = Path(directory) / str(n) / 'settings.json'
                path.parent.mkdir()
                nodes.append(RuntimeNode(self.net, path, lambda ident, _: hashlib.sha256(ident.encode()).digest()))
            owner, target, member = nodes
            for a, b in ((owner, target), (owner, member), (member, target)):
                self.net.pair(a, b)
            gid = owner.runtime.call('create_group', 'Synthetic enrolment')
            owner.runtime.call('offer_group', gid, target.id)
            self.net.drain()
            self.approve(target, 'setup')
            before = [copy.deepcopy(next(p for p in node.peers if p['id'] == other.id))
                      for node, other in ((member, target), (target, member))]
            control = GroupControls(owner.runtime)
            control.group.value = gid
            control.refresh(force=True)
            control.member.value = member.id
            control._offer()
            self.net.drain()
            self.approve(member, 'setup')
            for node in (member, target):
                pending = next(p for p in node.runtime.view()['pending'] if p['kind'] == 'intro')
                self.assertIn('Keep its current permissions', pending['detail'])
                consent = GroupControls(node.runtime)
                consent._pending_buttons[0].target.fire_(None)
                self.net.drain()
            self.assertFalse(owner.runtime.view()['pending'])
            for old, (node, other) in zip(before, ((member, target), (target, member))):
                entry = next(p for p in node.peers if p['id'] == other.id)
                self.assertEqual(old, {k: v for k, v in entry.items() if not k.startswith('group_')})
                self.assertTrue(node.book.group_input_allowed(other.id))
            owner.runtime.call('remove', gid, member.id)
            self.net.drain()
            self.assertFalse(any(p['id'] == member.id for p in target.peers))

    def test_native_join_action_reaches_every_desktop_and_gates_input_until_reconciled(self):
        with tempfile.TemporaryDirectory(prefix='GROUPPAIR-', dir=Path(__file__).resolve().parents[2] / 'docs') as directory:
            self.net = RuntimeNetwork()
            nodes = []
            for n in range(4):
                path = Path(directory) / str(n) / 'settings.json'
                path.parent.mkdir()
                nodes.append(RuntimeNode(self.net, path, lambda ident, _: hashlib.sha256(ident.encode()).digest()))
            owner, first, second, member = nodes
            for node in (first, second, member):
                self.net.pair(owner, node)
            gid = owner.runtime.call('create_group', 'Synthetic group')
            for node in (first, second):
                owner.runtime.call('offer_group', gid, node.id)
                self.net.drain()
                self.approve(node, 'setup')
            control = GroupControls(owner.runtime)
            control.group.value = gid
            control.refresh(force=True)
            control.member.value = member.id
            self.assertEqual(gid, control.group.value)
            self.assertEqual(member.id, control.member.value, repr(control.member.choices))
            self.assertTrue(control._available(member.id), control.feedback.text)
            control._offer()
            self.assertTrue(owner.service.state['joins'], control.feedback.text)
            self.net.drain()
            self.approve(member, 'setup')
            for target in (first, second):
                self.approve(member, 'intro')
                self.approve(target, 'intro')
                entry = next(p for p in member.peers if p['id'] == target.id)
                reciprocal = next(p for p in target.peers if p['id'] == member.id)
                self.assertEqual(entry['token'], reciprocal['token'])
                self.assertNotIn(entry['token'], repr(owner.runtime.service.state))
                self.assertFalse(entry['files'])
                self.assertFalse(entry['ways']['edge'])
                self.assertFalse(member.book.group_input_allowed(target.id))
                self.net.link(member, target)
                self.assertTrue(member.book.group_input_allowed(target.id))
                self.assertFalse(member.book.group_payload_allowed(target.id, {'type': protocol.MSG_CLIPBOARD}))
            self.assertFalse(any(p['kind'] == 'progress' for p in owner.runtime.view()['pending']))
            old_id = member.id
            before = next(p['token'] for p in member.peers if p['id'] == second.id)
            member.store.path.rename(member.store.path.with_name('before-reinstall.json'))
            self.net.nodes.pop(old_id)
            replacement = RuntimeNode(self.net, member.store.path,
                                      lambda ident, _: hashlib.sha256(ident.encode()).digest())
            owner.peers = [p for p in owner.peers if p['id'] != old_id]
            self.net.pair(owner, replacement)
            self.assertIn(second.id, [p['id'] for p in replacement.peers], repr({
                'owner_pending': owner.runtime.view()['pending'], 'replacement_pending': replacement.runtime.view()['pending'],
                'errors': getattr(self.net, 'errors', [])}))
            restored = next(p for p in replacement.peers if p['id'] == second.id)
            self.assertNotEqual(before, restored['token'])
            self.assertFalse(any(p['kind'] == 'progress' for p in owner.runtime.view()['pending']))
            owner.runtime.call('remove', gid, replacement.id)
            self.net.drain()
            self.assertFalse(any(p['id'] in (old_id, replacement.id) for p in second.peers))
            self.assertFalse(second.book.group_input_allowed(replacement.id))
            self.assertNotIn(before, repr(owner.runtime.service.state))


if __name__ == '__main__':
    unittest.main()
