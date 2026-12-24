"""Approved local execution and transport admission, with no native imports."""

import importlib
import tempfile
import threading
import unittest
import uuid
from pathlib import Path

from core.beam_link import BeamEndpoint
from core.beam_store import BeamStore
from core.tests import made_up_time
from core.tests.test_beam_native import Backend, action
from core import beam_wire as wire, protocol
from core.beam_gestures import CaptureContext, CaptureResult, GateEvent

OWNER = protocol.id_text(bytes(range(1, 17)))
PEER = protocol.id_text(bytes(range(17, 33)))
SET = '00000000-0000-4000-8000-000000000001'
ACTION = '00000000-0000-4000-8000-000000000002'


@made_up_time.each_test
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.store = BeamStore(Path(self.temp.name) / 'beam.json', OWNER)
        self.store.create_set(SET, 'Local')
        self.backend = Backend()

    def publish(self, body, **kwargs):
        draft = self.store.local_put(SET, ACTION, 'circle', body, base_revision=0,
                                    base_collection_revision=self.store.collection_revision, **kwargs)
        self.store.approve_draft(draft)
        return self.store.get_action(SET, ACTION)

    def runtime(self):
        cls = importlib.import_module('core.beam_runtime').BeamRuntime
        result = cls(self.store, lambda: self.backend)
        self.addCleanup(result.close)
        return result

    def test_local_approved_action_runs_on_worker_and_draft_cannot_run(self):
        draft = self.store.local_put(SET, ACTION, 'circle', action({'kind': 'beamer', 'action': 'show_action_list'}),
            base_revision=0, base_collection_revision=self.store.collection_revision)
        runtime = self.runtime(); completed = threading.Event(); results = []
        self.assertEqual(runtime.invoke_local(SET, ACTION), 'not_found')
        self.store.approve_draft(draft)
        caller = threading.get_ident(); workers = []
        self.backend.beamer = lambda value: workers.append((threading.get_ident(), value))
        self.assertEqual(runtime.invoke_local(SET, ACTION,
            complete=lambda result: (results.append(result), completed.set())), 'accepted')
        self.assertTrue(completed.wait(1)); self.assertEqual(results[0].status, 'success')
        self.assertNotEqual(workers[0][0], caller)

    def test_trusted_context_is_rechecked_before_following_effect(self):
        self.publish(action({'kind': 'wait', 'milliseconds': 100},
                            {'kind': 'beamer', 'action': 'show_action_list'}))
        runtime = self.runtime(); permitted = threading.Event(); permitted.set()
        completed = threading.Event(); results = []
        runtime.invoke_local(SET, ACTION, context=permitted.is_set,
            complete=lambda result: (results.append(result), completed.set()))
        permitted.clear()
        self.assertTrue(completed.wait(1)); self.assertNotEqual(results[0].status, 'success')
        self.assertEqual(self.backend.events, [])

    def test_stop_all_cancels_wait_without_later_action(self):
        self.publish(action({'kind': 'wait', 'milliseconds': 5000},
                            {'kind': 'beamer', 'action': 'show_action_list'}))
        runtime = self.runtime(); completed = threading.Event(); results = []
        runtime.invoke_local(SET, ACTION, complete=lambda result: (results.append(result), completed.set()))
        self.assertEqual(runtime.invoke_local(SET, ACTION), 'busy')
        self.assertTrue(runtime.stop_all()); self.assertTrue(completed.wait(.5))
        self.assertEqual(results[0].status, 'cancelled'); self.assertEqual(self.backend.events, [])

    def test_remote_input_stays_confirmation_required_and_never_injects(self):
        record = self.publish(action({'kind': 'key', 'key': 'z', 'app': 'editor'}))
        self.store.pair_peer(PEER)
        self.store.set_peer_grants(PEER, SET, read=True, run=True, run_hashes=[record['content_hash']])
        runtime = self.runtime()
        self.assertEqual(runtime.invoke_remote(PEER, record, {}, lambda: True, lambda _: None), 'confirmation_required')
        self.assertEqual(self.backend.events, [])

    def test_endpoint_queues_approved_ui_action_and_completes_off_reader(self):
        record = self.publish(action({'kind': 'beamer', 'action': 'show_action_list'}))
        self.store.pair_peer(PEER)
        self.store.set_peer_grants(PEER, SET, read=True, run=True, run_hashes=[record['content_hash']])
        runtime = self.runtime(); endpoint = BeamEndpoint(self.store, runtime)
        completed = threading.Event(); replies = []; caller = threading.get_ident()
        data = dict(owner_id=OWNER, request_id=str(uuid.uuid4()), set_id=SET, action_id=ACTION,
            revision=record['revision'], collection_revision=self.store.collection_revision,
            content_hash=record['content_hash'], run_id=str(uuid.uuid4()), route_generation=7)
        immediate = endpoint.receive(PEER, wire.message('beam_invoke', data), capability=wire.CAPABILITY,
            allow_drive=True, context=lambda: True,
            respond=lambda reply: (replies.append((threading.get_ident(), reply)), completed.set()))
        self.assertIsNone(immediate)
        self.assertTrue(completed.wait(1)); self.assertNotEqual(replies[0][0], caller)
        self.assertEqual(replies[0][1]['data']['status'], 'success')

    def test_standalone_capture_dispatch_uses_frozen_route_and_ignores_later_pointer_position(self):
        self.publish(action({'kind': 'beamer', 'action': 'show_action_list'}))
        runtime = self.runtime(); completed = threading.Event()
        frozen = CaptureContext(OWNER, OWNER, 0, self.store.collection_revision, (50, 60))
        current = CaptureContext(OWNER, OWNER, 0, self.store.collection_revision, (80, 90))
        result = CaptureResult(GateEvent.RECOGNISED, 'circle', frozen,
                               intervention_epoch=runtime.capture_epoch())
        self.assertEqual(runtime.dispatch_capture(result, lambda: current,
            complete=lambda _: completed.set()), 'accepted')
        self.assertTrue(completed.wait(1))
        self.assertEqual(self.backend.events, [('beamer', 'show_action_list')])
        moved = CaptureContext(OWNER, PEER, 1, self.store.collection_revision, (50, 60))
        self.assertEqual(runtime.dispatch_capture(result, lambda: moved), 'unsupported_context')

    def test_capture_click_uses_release_anchor_after_recognition_delay(self):
        self.publish(action({'kind': 'click', 'at': 'anchor', 'button': 'left', 'app': 'editor'}),
            bindings={'editor': {'kind': 'app', 'identity': 'com.example.Editor', 'label': 'Editor'}})
        runtime = self.runtime(); done = threading.Event(); results = []
        frozen = CaptureContext(OWNER, OWNER, 0, self.store.collection_revision, (50, 60))
        result = CaptureResult(GateEvent.RECOGNISED, 'circle', frozen,
                               intervention_epoch=runtime.capture_epoch())
        self.assertEqual(runtime.dispatch_capture(result, lambda: frozen,
            complete=lambda result: (results.append(result), done.set())), 'accepted')
        self.assertTrue(done.wait(1)); self.assertEqual(results[0].status, 'success')
        self.assertEqual(self.backend.events[0], ('move', 50, 60))

    def test_pending_capture_is_invalidated_by_physical_input_or_stop(self):
        self.publish(action({'kind': 'beamer', 'action': 'show_action_list'}))
        runtime = self.runtime()
        frozen = CaptureContext(OWNER, OWNER, 0, self.store.collection_revision, (50, 60))
        for intervene in (runtime.physical_input, runtime.stop_all):
            result = CaptureResult(GateEvent.RECOGNISED, 'circle', frozen,
                                   intervention_epoch=runtime.capture_epoch())
            intervene()
            self.assertEqual(runtime.dispatch_capture(result, lambda: frozen), 'unsupported_context')
        self.assertEqual(self.backend.events, [])

    def test_capture_epoch_is_rechecked_when_admitted_worker_starts(self):
        self.publish(action({'kind': 'beamer', 'action': 'show_action_list'}))
        runtime = self.runtime(); entered = threading.Event(); release = threading.Event()
        done = threading.Event(); results = []
        def backend():
            entered.set(); release.wait(1); return self.backend
        runtime.backend_factory = backend
        frozen = CaptureContext(OWNER, OWNER, 0, self.store.collection_revision, (50, 60))
        result = CaptureResult(GateEvent.RECOGNISED, 'circle', frozen,
                               intervention_epoch=runtime.capture_epoch())
        self.assertEqual(runtime.dispatch_capture(result, lambda: frozen,
            complete=lambda result: (results.append(result), done.set())), 'accepted')
        self.assertTrue(entered.wait(1)); runtime.physical_input(); release.set()
        self.assertTrue(done.wait(1)); self.assertNotEqual(results[0].status, 'success')
        self.assertEqual(self.backend.events, [])

    def test_remote_cancel_is_bound_to_source_and_run(self):
        record = self.publish(action({'kind': 'wait', 'milliseconds': 5000}))
        # Grant the peer the run so the worker stays in its wait instead of aborting before cancel.
        self.store.pair_peer(PEER)
        self.store.set_peer_grants(PEER, SET, read=True, run=True, run_hashes=[record['content_hash']])
        runtime = self.runtime(); done = threading.Event()
        run_id = str(uuid.uuid4())
        self.assertEqual(runtime._start(record, lambda: True, lambda _: done.set(), peer=PEER,
                                        run_id=run_id), 'accepted')
        self.assertFalse(runtime.cancel_source(OWNER, run_id))
        self.assertFalse(runtime.cancel_source(PEER, str(uuid.uuid4())))
        self.assertTrue(runtime.cancel_source(PEER, run_id))
        self.assertTrue(done.wait(.5))

    def test_reviewed_snapshot_cannot_silently_run_a_newly_reapproved_body(self):
        record = self.publish(action({'kind': 'beamer', 'action': 'show_action_list'}))
        expected = {key: record[key] for key in ('set_id', 'action_id', 'revision', 'content_hash')}
        expected['collection_revision'] = self.store.collection_revision
        draft = self.store.local_put(SET, ACTION, 'circle',
            action({'kind': 'beamer', 'action': 'pause_crossing_feedback'}),
            base_revision=record['revision'], base_collection_revision=self.store.collection_revision)
        self.store.approve_draft(draft)
        self.assertEqual(self.runtime().invoke_local(SET, ACTION, expected_review=expected), 'stale_action')
        self.assertEqual(self.backend.events, [])

    def test_v1_peer_cannot_invoke_a_multistep_ui_flow(self):
        record = self.publish(action({'kind': 'beamer', 'action': 'pause_crossing_feedback'},
                                     {'kind': 'beamer', 'action': 'resume_crossing_feedback'}))
        self.store.pair_peer(PEER)
        self.store.set_peer_grants(PEER, SET, read=True, run=True, run_hashes=[record['content_hash']])
        endpoint = BeamEndpoint(self.store, self.runtime())
        data = dict(owner_id=OWNER, request_id=str(uuid.uuid4()), set_id=SET, action_id=ACTION,
            revision=record['revision'], collection_revision=self.store.collection_revision,
            content_hash=record['content_hash'], run_id=str(uuid.uuid4()), route_generation=7)
        reply = endpoint.receive(PEER, wire.message('beam_invoke', data), capability=wire.CAPABILITY,
                                 allow_drive=True, context=lambda: True, respond=lambda _: None)
        self.assertIsNotNone(reply)
        self.assertEqual(reply['data']['status'], 'unsupported_context')
        self.assertEqual(self.backend.events, [])


if __name__ == '__main__': unittest.main()
