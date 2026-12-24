"""Production runtime, receiver-local fake consent and durable effects; no native imports."""

import threading
import uuid

from core import beam_wire as wire
from core.beam_consent import ReceiverConfirmation
from core.beam_link import BeamEndpoint
from core.tests import made_up_time, test_beam_runtime as runtime_tests
from core.tests.test_beam_runtime import OWNER, PEER, SET, ACTION
from core.tests.test_beam_native import action


@made_up_time.each_test
class RuntimeSecurityTests(runtime_tests.RuntimeTests):
    def prepare_remote(self):
        record = self.publish(action({'kind': 'key', 'key': 'b', 'app': 'editor'}),
            bindings={'editor': {'kind': 'app', 'identity': 'com.example.Editor', 'label': 'Editor'}})
        self.store.pair_peer(PEER)
        self.store.set_peer_grants(PEER, SET, read=True, run=True, run_hashes=[record['content_hash']])
        self.runtime_instance = self.runtime()
        self.shown = threading.Event(); self.done = threading.Event(); self.replies = []
        self.choose = None
        def present(summary, choose):
            self.choose = choose; self.shown.set()
        self.runtime_instance.confirmation = ReceiverConfirmation(present, lambda closed: closed(), timeout=.5)
        self.endpoint = BeamEndpoint(self.store, self.runtime_instance)
        self.data = dict(owner_id=OWNER, request_id=str(uuid.uuid4()), set_id=SET, action_id=ACTION,
            revision=record['revision'], content_hash=record['content_hash'],
            collection_revision=self.store.collection_revision, run_id=str(uuid.uuid4()), route_generation=7)
        self.permitted = True

    def submit(self, data=None):
        return self.endpoint.receive(PEER, wire.message('beam_invoke', data or self.data),
            capability=wire.CAPABILITY, allow_drive=True, context=lambda: self.permitted,
            respond=lambda reply: (self.replies.append(reply), self.done.set()))

    def test_receiver_approval_precedes_one_durable_native_transaction(self):
        self.prepare_remote()
        self.assertIsNone(self.submit())
        self.assertTrue(self.shown.wait(.5)); self.assertEqual(self.replies, [])
        self.assertEqual(self.backend.events, [])
        self.assertTrue(self.runtime_instance.input_fenced)
        self.choose(True)
        self.assertTrue(self.done.wait(.5))
        self.assertEqual(self.replies[0]['data']['status'], 'success')
        self.assertEqual(self.backend.events, [('key', 'b', True), ('key', 'b', False)])
        self.assertEqual(self.runtime_instance.audit_snapshot()[0]['status'], 'success')
        replay = self.submit()
        self.assertEqual(replay['data']['status'], 'success')
        self.assertEqual(len(self.backend.events), 2)

    def test_locked_target_refuses_the_run_and_unlock_cannot_replay_it(self):
        self.prepare_remote()
        self.backend.ready = False
        self.assertIsNone(self.submit())
        self.assertTrue(self.done.wait(.5))
        self.assertFalse(self.shown.is_set())
        self.assertEqual(self.replies[0]['data']['status'], 'permission_denied')
        self.backend.ready = True
        self.assertEqual(self.submit()['data']['status'], 'permission_denied')
        self.assertFalse(self.shown.is_set())
        self.assertEqual(self.backend.events, [])

    def test_revocation_during_prompt_prevents_all_effects(self):
        self.prepare_remote(); self.submit(); self.assertTrue(self.shown.wait(.5))
        self.store.set_peer_grants(PEER, SET, read=True, run=False)
        self.choose(True)
        self.assertTrue(self.done.wait(.5))
        self.assertNotEqual(self.replies[0]['data']['status'], 'success')
        self.assertEqual(self.backend.events, [])

    def test_focus_changed_while_local_prompt_was_visible_is_not_assumed_restored(self):
        self.prepare_remote(); self.submit(); self.assertTrue(self.shown.wait(.5))
        self.backend.focus = 'com.example.Other'
        self.choose(True)
        self.assertTrue(self.done.wait(.5))
        self.assertEqual(self.replies[0]['data']['status'], 'unsupported_context')
        self.assertEqual(self.backend.events, [])

    def test_local_motion_can_answer_prompt_but_escape_always_cancels(self):
        self.prepare_remote(); self.submit(); self.assertTrue(self.shown.wait(.5))
        self.runtime_instance.physical_input()
        self.assertEqual(self.replies, [])
        self.runtime_instance.physical_input('key', 'escape', True)
        self.assertTrue(self.done.wait(.5))
        self.assertEqual(self.replies[0]['data']['status'], 'cancelled')
        self.assertEqual(self.backend.events, [])

    def test_route_loss_while_pending_cannot_execute_after_approval(self):
        self.prepare_remote(); self.submit(); self.assertTrue(self.shown.wait(.5))
        self.permitted = False; self.choose(True)
        self.assertTrue(self.done.wait(.5))
        self.assertNotEqual(self.replies[0]['data']['status'], 'success')
        self.assertEqual(self.backend.events, [])

    def test_injected_held_enter_cannot_present_a_new_consent_prompt(self):
        self.prepare_remote()
        self.backend.injected_inputs = lambda: {('key', 'return')}
        self.assertIsNone(self.submit())
        self.assertTrue(self.done.wait(.5))
        self.assertEqual(self.replies[0]['data']['status'], 'unsupported_context')
        self.assertFalse(self.shown.is_set())
        self.assertEqual(self.backend.events, [])

    def test_only_a_new_unheld_physical_release_can_approve_once(self):
        runtime = self.runtime()
        with runtime.authority_review():
            serial = runtime.physical_serial()
            self.assertFalse(runtime.local_approval(serial))
            runtime.physical_input('key', 'space', True)
            self.assertFalse(runtime.local_approval(serial))
            runtime.physical_input('key', 'space', False)
            self.assertTrue(runtime.local_approval(serial))
            self.assertFalse(runtime.local_approval(serial))

    def test_a_completed_remote_run_survives_runtime_restart_without_reexecution(self):
        self.prepare_remote(); self.submit(); self.assertTrue(self.shown.wait(.5))
        self.choose(True); self.assertTrue(self.done.wait(.5))
        self.runtime_instance.close()
        restarted = self.runtime()
        restarted.confirmation = self.runtime_instance.confirmation
        self.endpoint.runtime = restarted
        replay = self.submit()
        self.assertEqual(replay['data']['status'], 'success')
        self.assertEqual(self.backend.events, [('key', 'b', True), ('key', 'b', False)])

    def test_authority_dialog_refuses_injected_held_keys_without_releasing_anything(self):
        runtime = self.runtime()
        self.backend.injected_inputs = lambda: {('key', 'return')}
        from core.beam_runner import RunAbort
        with self.assertRaises(RunAbort):
            with runtime.authority_review():
                self.fail('A held injected key must prevent authority UI presentation')
        self.assertFalse(runtime.input_fenced)
        self.assertEqual(self.backend.events, [])
