
import copy
from pathlib import Path
import secrets
import shutil
import tempfile
import threading
import time
from unittest import mock

from core import group_runtime, pairing, peerlist, protocol, receiver

CAP = group_runtime.CAPABILITY


class Net:
    def __init__(self, case, timers=False):
        self.root = Path(tempfile.mkdtemp(prefix='beamer-group-net-'))
        case.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        if not timers:
            quiet = mock.patch.object(group_runtime.GroupRuntime, '_start_timer', lambda *_: None)
            quiet.start()
            case.addCleanup(quiet.stop)
        fast = mock.patch('core.group_store.os.fsync')
        fast.start()
        case.addCleanup(fast.stop)
        self.now = time.time()
        self.nodes, self.queue, self.links, self.log = {}, [], set(), []
        self.count = 0

    def node(self, name, seed=None):
        self.count += 1
        node = Node(self, self.count, name, seed)
        self.nodes[node.id] = node
        return node

    def drain(self):
        for _ in range(5000):
            if not self.queue:
                return
            source, target, message = self.queue.pop(0)
            if frozenset((source, target)) in self.links:
                self.log.append((source, target, message))
                self.nodes[target].runtime.handle(source, message)
        raise AssertionError('group messages did not settle')

    def up(self, a, b):
        self.links.add(frozenset((a.id, b.id)))
        for one, other in ((a, b), (b, a)):
            one.runtime.connection(other.id, True, caps=one.caps(other))
        self.drain()

    def down(self, a, b):
        self.links.discard(frozenset((a.id, b.id)))
        for one, other in ((a, b), (b, a)):
            one.runtime.connection(other.id, False)
        self.drain()

    def relink(self, *pairs):
        for a, b in pairs:
            self.down(a, b)
            self.up(a, b)

    def pair(self, a, b):
        self.down(a, b)
        token = secrets.token_urlsafe(32)
        for one, other in ((a, b), (b, a)):
            settings = copy.deepcopy(one.settings)
            held = next((peer for peer in settings['peers'] if peer['id'] == other.id), None)
            entry = pairing.peer_entry(protocol.read_id(other.id), other.name, 'macos', 24820, token,
                                       '192.168.1.%d' % other.number, int(time.time()))
            peerlist.add_peer(settings, entry, copy.deepcopy(held))
            one.save(settings)
        self.up(a, b)


class Node:
    def __init__(self, net, number, name, seed):
        self.net, self.number, self.name = net, number, name
        self.id = protocol.id_text(bytes([number]) * 16)
        self.seed = seed or bytes([number]) * 32
        self.skew = 0
        self.path = net.root / str(number) / 'group-state.json'
        self.path.parent.mkdir()
        self.settings = {'schema': 6, 'machine_id': self.id, 'peers': [], 'zones': []}
        self.start()

    def caps(self, other):
        return [CAP] if self.runtime.capability_available and other.runtime.capability_available else []

    def save(self, value):
        path = self.path.with_name('settings.json')
        group_runtime.remember_settings(path, value)
        self.settings = copy.deepcopy(value)
        group_runtime.remember_settings(path, value, committed=True)

    def start(self, provider=None):
        self.book = receiver.PeerBook(lambda: self.settings, self.save, threading.RLock())
        from core.group_pairing import GroupService

        def service(*arguments, **choices):
            return GroupService(*arguments, clock=self.clock, **choices)
        with mock.patch('core.group_pairing.GroupService', service):
            self.runtime = group_runtime.GroupRuntime(
                {'id': self.id, 'name': self.name, 'platform': 'macos', 'port': 24820},
                self.path, self.book, self.send, lambda: None,
                seed_provider=provider or (lambda *_: self.seed))

    def restart(self, provider=None):
        for link in [link for link in self.net.links if self.id in link]:
            self.net.down(*[self.net.nodes[ident] for ident in link])
        self.start(provider)

    def unlock(self):
        self.runtime._seed_provider = lambda *_: self.seed
        self.runtime.tick()
        self.net.drain()

    def clock(self):
        return self.net.now + self.skew

    def send(self, target, message):
        if frozenset((self.id, target)) not in self.net.links or not self.caps(self.net.nodes[target]):
            return False
        self.net.queue.append((self.id, target, copy.deepcopy(message)))
        return True

    def entry(self, other):
        return next((peer for peer in self.settings['peers'] if peer['id'] == other.id), None)

    def pending(self):
        return self.runtime.view()['pending']

    def call(self, *arguments, **choices):
        result = self.runtime.call(*arguments, **choices)
        self.net.drain()
        return result

    def approve_all(self):
        for request in list(self.pending()):
            if request['kind'] in ('setup', 'intro'):
                self.call('approve', request['id'])

    def forget(self, other):
        token = self.entry(other)['token']
        self.runtime.forget_pair(token)
        settings = copy.deepcopy(self.settings)
        peerlist.remove_peer(settings, token)
        self.save(settings)
        self.net.down(self, other)

    def can(self, other):
        return self.book.group_input_allowed(other.id)

    def shares(self, other):
        return self.book.group_payload_allowed(other.id, {'type': protocol.MSG_CLIPBOARD}, outgoing=True)


def three(case, by_hand=False, skews=(0, 0, 0)):
    net = Net(case)
    owner, bee, cee = [net.node(name) for name in ('Owner', 'Bee', 'Cee')]
    for node, skew in zip((owner, bee, cee), skews):
        node.skew = skew
    net.pair(owner, bee)
    net.pair(owner, cee)
    if by_hand:
        net.pair(bee, cee)
    group = owner.call('create_group', 'Desk')
    for member in (bee, cee):
        owner.call('join_group', group, member.id)
        member.approve_all()
    bee.approve_all()
    cee.approve_all()
    net.relink((bee, cee))
    return net, owner, bee, cee, group
