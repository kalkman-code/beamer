"""Encrypted transport exercises the real runtime and local-only consent boundary."""

import threading
import uuid

from core import protocol
from core.beam_consent import ReceiverConfirmation
from core.beam_link import BeamClient
from core.beam_runtime import BeamRuntime
from core.tests import made_up_time
from core.tests.beam_a_harness import AcceptanceCase, OWNER, SOURCES, request
from core.tests.responder_harness import B, Machine, entry, wait_for
from core.tests.test_beam_native import Backend


@made_up_time.each_test
class ConsentTransportTests(AcceptanceCase):
    def setUp(self):
        super().setUp()
        record = self.store.get_action(self.sets[0], self.actions[0])
        draft = self.store.local_put(self.sets[0], self.actions[0], 'circle',
            {'version': 1, 'name': 'Harmless synthetic key',
             'steps': [{'kind': 'key', 'key': 'b', 'app': 'target'}]},
            base_revision=record['revision'], base_collection_revision=self.store.collection_revision,
            bindings={'target': {'kind': 'app', 'identity': 'com.example.Editor', 'label': 'Editor'}})
        self.store.approve_draft(draft)
        record = self.store.get_action(self.sets[0], self.actions[0])
        self.store.set_peer_grants(protocol.id_text(B), self.sets[0], read=True, run=True,
                                   run_hashes=[record['content_hash']])
        self.shown = threading.Event(); self.choose = None
        def present(record, choose):
            self.choose = choose; self.shown.set()
        self.backend = Backend()
        self.runtime = BeamRuntime(self.store, lambda: self.backend,
            confirmation=ReceiverConfirmation(present, lambda closed: closed(), timeout=1))
        self.addCleanup(self.runtime.close)
        self.endpoint.runtime = self.runtime

    def machine(self):
        machine = Machine([entry(B, 'Source')], caps=['text', protocol.DESKTOP_ACTION_CAPABILITY])
        machine.responder.beam_endpoint = self.endpoint
        self.backend.inject_key = machine.injector.inject_key
        self.backend.inject_text = machine.injector.inject_text
        machine.start(); self.addCleanup(self.stop_machine, machine)
        return machine

    def start_pending(self):
        machine = self.machine()
        source, _ = self.connect(machine, 'windows', caps=['text', 'beam_v1', protocol.DESKTOP_ACTION_CAPABILITY])
        route = source.take()
        self.assertEqual(source.answer(route)[0], protocol.MSG_ACCEPT)
        message = self.invocation(self.menu(source), route_generation=route)
        source.send(message)
        self.assertTrue(self.shown.wait(.5))
        return machine, source, message

    def test_remote_keys_text_and_desktop_commands_cannot_answer_local_prompt(self):
        machine, source, message = self.start_pending()
        commands = []
        machine.responder._callbacks['desktop_action'] = lambda *args: commands.append(args)
        source.key('keydown', 'return'); source.key('keyup', 'return')
        seq = source.input(protocol.text_msg('remote input'))
        source.send(protocol.desktop_action_msg('next'))
        self.assertIsNotNone(source.acked(seq))
        self.assertIsNotNone(self.menu(source))
        self.assertEqual(machine.injected(), [])
        self.assertEqual(commands, [])
        self.assertFalse(self.runtime.local_approval(0))
        self.choose(True)
        result = source.expect('beam_invoke_result', where=lambda data: data['request_id'] == message['data']['request_id'])
        self.assertEqual(result['status'], 'success')
        self.assertEqual(machine.injected(), [('key', 'b', True), ('key', 'b', False)])

    def test_disconnect_cancels_the_pending_local_prompt_without_effect(self):
        machine, source, _ = self.start_pending()
        source.close()
        self.assertTrue(wait_for(lambda: not self.runtime.input_fenced
                                and self.runtime.audit_snapshot()[0]['status'] == 'cancelled'))
        self.assertEqual(machine.injected(), [])
        self.assertEqual(self.runtime.audit_snapshot()[0]['status'], 'cancelled')
        self.assertFalse(self.choose(True))

    def test_a_new_route_visit_cancels_consent_immediately(self):
        machine, source, message = self.start_pending()
        route = source.take()
        self.assertEqual(source.answer(route)[0], protocol.MSG_ACCEPT)
        self.assertTrue(wait_for(lambda: not self.runtime.input_fenced, timeout=.25))
        result = source.expect('beam_invoke_result', where=lambda data: data['request_id'] == message['data']['request_id'])
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(machine.injected(), [])
        self.assertFalse(self.choose(True))

    def test_authority_dialog_also_fences_ordinary_remote_input(self):
        machine = self.machine(); source, _ = self.connect(machine)
        route = source.take(); self.assertEqual(source.answer(route)[0], protocol.MSG_ACCEPT)
        with self.runtime.authority_review():
            source.key('keydown', 'return')
            seq = source.key('keyup', 'return')
            self.assertIsNotNone(source.acked(seq))
            self.assertEqual(machine.injected(), [])
        self.assertFalse(self.runtime.input_fenced)

    def test_full_flow_capability_is_negotiated_and_runs_on_each_source_role(self):
        record = self.store.get_action(self.sets[0], self.actions[0])
        draft = self.store.local_put(self.sets[0], self.actions[0], 'circle',
            {'version': 1, 'name': 'Two approved keys', 'steps': [
                {'kind': 'key', 'key': 'b', 'app': 'target'},
                {'kind': 'key', 'key': 'c', 'app': 'target'}]},
            base_revision=record['revision'], base_collection_revision=self.store.collection_revision,
            bindings=record['bindings'])
        self.store.approve_draft(draft)
        record = self.store.get_action(self.sets[0], self.actions[0])
        self.store.set_peer_grants(protocol.id_text(B), self.sets[0], read=True, run=True,
                                   run_hashes=[record['content_hash']])
        self.runtime.confirmation = ReceiverConfirmation(lambda summary, local_choose: local_choose(True),
                                                        lambda closed: closed())
        for platform in SOURCES:
            with self.subTest(platform=platform):
                machine = self.machine()
                source, welcome = self.connect(machine, platform, caps=['text', 'beam_flows_v1'])
                self.assertIn('beam_flows_v1', welcome['caps'])
                route = source.take(); self.assertEqual(source.answer(route)[0], protocol.MSG_ACCEPT)
                menu = self.menu(source)
                self.assertTrue(menu['entries'][0]['requires_flows'])
                self.assertEqual(self.invoke(source, menu, route_generation=route), 'success')
                self.assertEqual(machine.injected(), [('key', 'b', True), ('key', 'b', False),
                                                      ('key', 'c', True), ('key', 'c', False)])
                # An open source sends nothing more, so its link would time out two and a half
                # seconds on and cancel the run of a later source role that shares this runtime.
                source.close()
                self.assertTrue(wait_for(lambda: not machine.responder._connections))


@made_up_time.each_test
class SourceLifetimeTests(AcceptanceCase):
    def client_and_invocation(self):
        self.now = 0
        client = BeamClient(OWNER, clock=lambda: self.now)
        get = request(set_id=self.sets[0]); client.prepare(get)
        reply = self.endpoint.receive(protocol.id_text(B), get, capability='beam_v1')
        client.receive(reply)
        invoke = client.prepare(self.invocation(reply['data']))
        result = request('beam_invoke_result', run_id=invoke['data']['run_id'], status='success')
        result['data']['request_id'] = invoke['data']['request_id']
        return client, invoke, result

    def test_invocation_result_survives_confirmation_and_active_run_budget(self):
        client, invoke, reply = self.client_and_invocation()
        self.now = 64.9
        self.assertTrue(client.pending(invoke))
        self.assertIsNotNone(client.receive(reply))

    def test_invocation_expires_at_sixty_five_seconds_without_retry(self):
        client, invoke, reply = self.client_and_invocation()
        self.now = 65
        self.assertFalse(client.pending(invoke))
        self.assertIsNone(client.receive(reply))

    def test_other_control_requests_keep_their_thirty_second_limit(self):
        client = BeamClient(OWNER, clock=lambda: self.now)
        self.now = 0
        prepared = client.prepare(request(set_id=self.sets[0]))
        self.now = 30
        self.assertFalse(client.pending(prepared))

    def test_invalidation_discards_delayed_final_result(self):
        client, invoke, reply = self.client_and_invocation()
        client.invalidate(); self.now = 40
        self.assertFalse(client.pending(invoke))
        self.assertIsNone(client.receive(reply))

    def test_cancel_discards_the_original_pending_final_result(self):
        client, invoke, reply = self.client_and_invocation()
        cancel = client.prepare(request('beam_cancel', run_id=invoke['data']['run_id']))
        self.assertIsNotNone(cancel)
        self.assertFalse(client.pending(invoke))
        self.assertIsNone(client.receive(reply))
