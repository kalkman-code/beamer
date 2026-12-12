"""Offscreen Qt controls through real settings, PeerBook and signed group runtime."""

import copy
import hashlib
from pathlib import Path
import tempfile
import threading
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import app_config
from group_controls import GroupControls
from core import group_runtime, protocol, receiver
from core.tests.test_group_pairing import Network


class RuntimeNetwork(Network):
    def drain(self):
        for _ in range(1000):
            if not self.queue:
                return
            source, target, message = self.queue.pop(0)
            if source not in self.offline and target not in self.offline:
                self.nodes[target].runtime.handle(source, message)
        self.fail_loop()

    def pair(self, a, b):
        self.pair_generation += 1
        token = protocol.id_text(hashlib.sha256(str(self.pair_generation).encode()).digest())
        for one, other in ((a, b), (b, a)):
            settings = one.load()
            settings['peers'].append(dict(other.service.identity, token=token, send=True, allow_drive=True,
                clipboard_send=True, clipboard_receive=True, files=True, side='left', host='192.0.2.10'))
            one.save(settings)
            one.runtime.connection(other.id, True, [group_runtime.CAPABILITY])
        self.drain()


class RuntimeNode:
    def __init__(self, net, path):
        self.path = path
        settings = self.load()
        self.id = settings['machine_id']
        self.book = receiver.PeerBook(self.load, self.save, threading.RLock())
        descriptor = dict(id=self.id, name='Synthetic Qt desktop', platform='windows', port=24820)
        def send(target, message):
            if target in net.offline:
                return False
            net.queue.append((self.id, target, copy.deepcopy(message)))
            return True
        self.runtime = group_runtime.GroupRuntime(descriptor, path.with_name('group-state.json'), self.book,
            send, lambda: None, seed_provider=lambda ident, _: hashlib.sha256(ident.encode()).digest())
        self.service = self.runtime.service
        self.service.clock = lambda: net.now
        net.nodes[self.id] = self

    def load(self):
        return app_config.load_settings(self.path)

    def save(self, settings):
        app_config.write_settings(self.path, settings)


class GroupJoinRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_qt_join_approves_existing_pair_without_changing_any_permission(self):
        with tempfile.TemporaryDirectory(prefix='ENROL-', dir=Path(__file__).resolve().parents[2] / 'docs') as directory:
            net = RuntimeNetwork()
            owner, target, member = [RuntimeNode(net, Path(directory) / str(n) / 'settings.json') for n in range(3)]
            for a, b in ((owner, target), (owner, member), (member, target)):
                net.pair(a, b)
            gid = owner.runtime.call('create_group', 'Synthetic enrolment')
            owner.runtime.call('offer_group', gid, target.id)
            net.drain()
            target.runtime.call('approve', target.runtime.view()['pending'][0]['id'])
            net.drain()
            before = [copy.deepcopy(next(p for p in node.load()['peers'] if p['id'] == other.id))
                      for node, other in ((member, target), (target, member))]
            control = GroupControls(owner.runtime)
            self.addCleanup(control.deleteLater)
            control.group.setCurrentIndex(control.group.findData(gid))
            control.member.setCurrentIndex(control.member.findData(member.id))
            QTest.mouseClick(control.actions[0], Qt.MouseButton.LeftButton)
            net.drain()
            member.runtime.call('approve', member.runtime.view()['pending'][0]['id'])
            net.drain()
            for node in (member, target):
                self.assertIn('Keep its current permissions', node.runtime.view()['pending'][0]['detail'])
                consent = GroupControls(node.runtime)
                self.addCleanup(consent.deleteLater)
                QTest.mouseClick(consent.pending.itemAt(1).widget(), Qt.MouseButton.LeftButton)
                net.drain()
            self.assertFalse(owner.runtime.view()['pending'])
            for old, (node, other) in zip(before, ((member, target), (target, member))):
                entry = next(p for p in node.load()['peers'] if p['id'] == other.id)
                self.assertEqual(old, {k: v for k, v in entry.items() if not k.startswith('group_')})
                self.assertTrue(node.book.group_input_allowed(other.id))
                self.assertTrue(node.book.group_payload_allowed(other.id, {'type': protocol.MSG_CLIPBOARD}))
            owner.runtime.call('remove', gid, member.id)
            net.drain()
            self.assertFalse(any(p['id'] == member.id for p in target.load()['peers']))
