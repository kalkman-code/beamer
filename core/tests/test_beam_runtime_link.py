"""Real encrypted transport with a fake native backend; no platform modules."""

import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid
from pathlib import Path

from core import beam_wire as wire, protocol
from core import feature_flags
from core.beam_link import BeamEndpoint
from core.beam_runtime import BeamRuntime
from core.beam_store import BeamStore
from core.tests import made_up_time
from core.tests.responder_harness import HERE, B, Machine, Initiator, entry, wait_for
from core.tests.test_beam_native import Backend, action

SET = '00000000-0000-4000-8000-000000000001'
ACTION = '00000000-0000-4000-8000-000000000002'


@made_up_time.each_test
class RuntimeLinkTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(feature_flags, "PHONE_FEATURES", True))
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.store = BeamStore(Path(self.temp.name) / 'beam.json', protocol.id_text(HERE))
        self.store.create_set(SET, 'Published'); self.store.pair_peer(protocol.id_text(B))
        draft = self.store.local_put(SET, ACTION, 'circle', action({'kind': 'beamer', 'action': 'show_action_list'}),
            base_revision=0, base_collection_revision=self.store.collection_revision)
        self.store.approve_draft(draft); self.record = self.store.get_action(SET, ACTION)
        self.store.set_peer_grants(protocol.id_text(B), SET, read=True, run=True, run_hashes=[self.record['content_hash']])
        self.store.set_default(protocol.id_text(B), SET)
        self.backend = Backend(); self.runtime = BeamRuntime(self.store, lambda: self.backend)
        self.addCleanup(self.runtime.close)
        self.machine = Machine([entry(B, 'Source', platform='ios', port=0)], caps=['beam_v1'])
        self.machine.responder.beam_endpoint = BeamEndpoint(self.store, self.runtime)
        self.machine.start(); self.addCleanup(self.machine.stop)
        self.source = Initiator(self.machine); self.addCleanup(self.source.close)
        self.source.handshake(self.source.hello(platform='ios', port=0, caps=['beam_v1']))
        self.assertTrue(wait_for(lambda: B in self.machine.responder.links()))

    def invoke(self, route):
        return wire.message('beam_invoke', dict(owner_id=self.store.owner_id, request_id=str(uuid.uuid4()),
            set_id=SET, action_id=ACTION, revision=self.record['revision'],
            collection_revision=self.store.collection_revision, content_hash=self.record['content_hash'],
            run_id=str(uuid.uuid4()), route_generation=route))

    def test_pairing_without_current_ownership_never_executes(self):
        self.source.send(self.invoke(0))
        self.assertEqual(self.source.expect('beam_invoke_result')['status'], 'unsupported_context')
        self.assertEqual(self.backend.events, [])

    def test_current_owner_and_exact_route_are_required(self):
        self.source.take(7)
        self.source.send(self.invoke(8))
        self.assertEqual(self.source.expect('beam_invoke_result')['status'], 'unsupported_context')
        self.assertEqual(self.backend.events, [])
        self.source.send(self.invoke(7))
        self.assertEqual(self.source.expect('beam_invoke_result')['status'], 'success')
        self.assertEqual(self.backend.events, [('beamer', 'show_action_list')])

    def test_reader_and_receiver_lock_remain_available_during_native_work(self):
        self.source.take(7); entered = threading.Event(); release = threading.Event()
        self.addCleanup(release.set)
        def perform(value):
            with self.machine.responder._lock:
                entered.set()
            release.wait(1)
        self.backend.beamer = perform
        self.source.send(self.invoke(7)); self.assertTrue(entered.wait(.5))
        self.source.send(wire.message('beam_menu_get', dict(owner_id=self.store.owner_id,
            request_id=str(uuid.uuid4()), set_id=SET)))
        self.assertEqual(self.source.expect('beam_menu')['set_id'], SET)
        release.set()
        self.assertEqual(self.source.expect('beam_invoke_result')['status'], 'success')


if __name__ == '__main__': unittest.main()
