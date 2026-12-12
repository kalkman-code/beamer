"""Real owner libraries and encrypted loopback links for the Beam A gates."""

import tempfile
import unittest
from unittest.mock import patch
import uuid
from pathlib import Path

from core import beam_wire as wire, feature_flags, protocol
from core.beam_link import BeamEndpoint
from core.beam_store import BeamStore
from core.tests.responder_harness import B, C, HERE, Initiator, Machine, entry, wait_for

OWNER = protocol.id_text(HERE)
SOURCES = ('macos', 'windows', 'linux', 'ios', 'android')
CIRCLE = ((450, 304), (472, 322), (476, 350), (459, 372), (430, 378),
          (406, 361), (399, 333), (410, 309), (435, 300), (450, 304))


def request(kind='beam_menu_get', **data):
    return wire.message(kind, dict(owner_id=OWNER, request_id=str(uuid.uuid4()), **data))


class AcceptanceCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(feature_flags, "PHONE_FEATURES", True))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = BeamStore(Path(self.temp.name) / 'owner.json', OWNER)
        self.sets = ('00000000-0000-4000-8000-000000000001',
                     '00000000-0000-4000-8000-000000000002')
        self.actions = ('00000000-0000-4000-8000-000000000003',
                        '00000000-0000-4000-8000-000000000004')
        for peer, set_id, action_id, name in zip((B, C), self.sets, self.actions,
                                                ('First phone actions', 'Second phone actions')):
            peer_id = protocol.id_text(peer)
            self.store.create_set(set_id, name, private=True)
            self.store.pair_peer(peer_id)
            draft = self.store.local_put(set_id, action_id, 'circle',
                {'version': 1, 'name': name, 'steps': [{'kind': 'beamer', 'action': 'show_action_list'}]},
                base_revision=0, base_collection_revision=self.store.collection_revision)
            self.store.approve_draft(draft)
            record = self.store.get_action(set_id, action_id)
            self.store.set_peer_grants(peer_id, set_id, read=True, run=True, edit=True,
                                       run_hashes=[record['content_hash']])
            self.store.set_default(peer_id, set_id)
        self.endpoint = BeamEndpoint(self.store)

    def machine(self):
        machine = Machine([entry(B, 'First source'), entry(C, 'Second source')],
                          caps=['text', 'phone_layout_v1', 'settings'])
        machine.responder.beam_endpoint = self.endpoint
        machine.start()
        self.addCleanup(self.stop_machine, machine)
        return machine

    def stop_machine(self, machine):
        machine.stop()
        self.assertTrue(wait_for(lambda: not machine.responder._connections),
                        'Encrypted readers must stop before removing their owner library')

    def connect(self, machine, platform='ios', peer=B, caps=None):
        machine.settings.peer(protocol.id_text(peer)).update(
            platform=platform, port=0 if platform in ('ios', 'android') else 24820)
        source = Initiator(machine, peer)
        self.addCleanup(source.close)
        welcome = source.handshake(source.hello(platform=platform,
            port=0 if platform in ('ios', 'android') else 24820,
            caps=['text', 'beam_v1'] if caps is None else caps))
        self.assertTrue(wait_for(lambda: peer in machine.responder.links()))
        return source, welcome

    def menu(self, source, set_id=None):
        message = request(set_id=set_id)
        source.send(message)
        menu = source.expect('beam_menu', where=lambda data: data['request_id'] == message['data']['request_id'])
        self.assertIsNotNone(menu)
        return menu

    def invocation(self, menu, **changes):
        row = menu['entries'][0]
        data = dict(set_id=menu['set_id'], action_id=row['action_id'], revision=row['revision'],
                    collection_revision=menu['collection_revision'], content_hash=row['content_hash'],
                    run_id=str(uuid.uuid4()), route_generation=0)
        data.update(changes)
        return request('beam_invoke', **data)

    def invoke(self, source, menu, **changes):
        message = self.invocation(menu, **changes)
        source.send(message)
        result = source.expect('beam_invoke_result',
            where=lambda data: data['request_id'] == message['data']['request_id'])
        self.assertIsNotNone(result)
        return result['status']

    def ordinary_input(self, machine, source):
        route = source.take()
        self.assertEqual(source.answer(route)[0], protocol.MSG_ACCEPT)
        source.key('keydown', 'a')
        seq = source.key('keyup', 'a')
        self.assertIsNotNone(source.acked(seq))
        self.assertEqual(machine.injected(), [('key', 'a', True), ('key', 'a', False)])
