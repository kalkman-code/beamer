"""Synthetic destination libraries exercised through encrypted paired links."""

import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from core import beam_wire as wire, protocol
from core import feature_flags
from core.beam_link import BeamEndpoint
from core.beam_store import BeamStore
from core.tests import made_up_time
from core.tests.test_link import Side
from core.tests.responder_harness import HERE, B, C, Machine, Initiator, entry, wait_for

OWNER = protocol.id_text(HERE)
PEER = protocol.id_text(B)
SET = '00000000-0000-4000-8000-000000000001'
ACTION = '00000000-0000-4000-8000-000000000002'
BODY = {'version': 1, 'name': 'Show actions', 'steps': [{'kind': 'beamer', 'action': 'show_action_list'}]}


def request(kind='beam_menu_get', **data):
    return wire.message(kind, dict(owner_id=OWNER, request_id=str(uuid.uuid4()), **data))


@made_up_time.each_test
@patch.object(feature_flags, "PHONE_FEATURES", True)
class BeamLinkTests(unittest.TestCase):
    def test_oversized_namespace_is_classified_without_decoding_body(self):
        padding = b'x' * 65536
        for raw in (b'{"type":"beam_put","data":"' + padding + b'"}',
                    b'{"data":"' + padding + b'","ty\\u0070e":"\\u0062eam_put"}',
                    b'{"type":"clipboard","data":"' + padding + b'","type":"beam_put"}'):
            self.assertTrue(wire.oversized_namespace(raw))
        self.assertFalse(wire.oversized_namespace(b'{"type":"clipboard","data":{"type":"beam_put","text":"' + padding + b'"}}'))
        self.assertFalse(wire.oversized_namespace(b'{"type":"file","data":"' + padding + b'"}'))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = BeamStore(Path(self.temp.name) / 'beam.json', OWNER)
        self.store.create_set(SET, 'Published')
        self.store.pair_peer(PEER)
        draft = self.store.local_put(SET, ACTION, 'circle', BODY, base_revision=0,
                                     base_collection_revision=self.store.collection_revision)
        self.store.approve_draft(draft)
        self.record = self.store.get_action(SET, ACTION)
        self.store.set_peer_grants(PEER, SET, read=True, run=True, edit=True,
                                   run_hashes=[self.record['content_hash']])
        self.store.set_default(PEER, SET)
        self.endpoint = BeamEndpoint(self.store)

    def _stop_machine(self, machine):
        machine.stop()
        self.assertTrue(wait_for(lambda: not machine.responder._connections),
                        "Beam readers must finish before their temporary store is removed")

    def connect(self, platform='ios', caps=None, allow_drive=True):
        machine = Machine([entry(B, 'Source', allow_drive=allow_drive, platform=platform,
                                 port=0 if platform in ('ios', 'android') else 24820)],
                          caps=['text', 'phone_layout_v1', 'settings'])
        machine.responder.beam_endpoint = self.endpoint
        machine.start()
        self.addCleanup(self._stop_machine, machine)
        phone = Initiator(machine)
        self.addCleanup(phone.close)
        welcome = phone.handshake(phone.hello(platform=platform, port=0 if platform in ('ios', 'android') else 24820,
                                               caps=caps if caps is not None else ['beam_v1', 'text']))
        self.assertTrue(wait_for(lambda: B in machine.responder.links()))
        return machine, phone, welcome

    def test_real_authenticated_menu_on_each_source_role(self):
        for platform in ('ios', 'android', 'windows', 'linux', 'macos'):
            with self.subTest(platform=platform):
                machine, phone, welcome = self.connect(platform)
                self.assertIn('beam_v1', welcome['caps'])
                phone.send(request(set_id=None))
                menu = phone.expect('beam_menu')
                self.assertEqual(menu['entries'][0]['label'], 'Show actions')
                self.assertNotIn('action', menu['entries'][0])
                self.assertEqual(menu['owner_id'], OWNER)
                phone.close()
                self._stop_machine(machine)

    def test_legacy_offer_is_unchanged(self):
        _, _, welcome = self.connect(caps=['text'])
        self.assertEqual(welcome['caps'], ['text', 'phone_layout_v1', 'settings'])

    def test_held_desktop_beam_is_unreachable_from_paired_phones(self):
        for platform in ('ios', 'android'):
            with self.subTest(platform=platform):
                machine = Machine([entry(B, 'Pocket', platform=platform, port=0)],
                    caps=feature_flags.headless_capabilities([
                        'text', 'phone_layout_v1', 'desktop_actions_v1']))
                machine.start()
                self.addCleanup(self._stop_machine, machine)
                phone = Initiator(machine)
                self.addCleanup(phone.close)
                welcome = phone.handshake(phone.hello(platform=platform, port=0,
                    caps=['beam_v1', 'beam_flows_v1', 'desktop_actions_v1', 'text']))
                self.assertIn('phone_layout_v1', welcome['caps'])
                self.assertTrue({'beam_v1', 'beam_flows_v1', 'desktop_actions_v1'}.isdisjoint(welcome['caps']))
                self.assertTrue(wait_for(lambda: B in machine.responder.links()))
                self.assertFalse(machine.responder._beam_allowed(machine.responder._links[B]))
                phone.send(request(set_id=None))
                self.assertIsNone(phone.expect('beam_menu', timeout=.2))
                phone.close()
                self._stop_machine(machine)

    def test_remote_edit_conflict_and_exact_edit_revocation(self):
        _, phone, _ = self.connect()
        def put(base):
            return request('beam_put', operation_id=str(uuid.uuid4()), set_id=SET, action_id=ACTION,
                           base_revision=self.record['revision'], base_collection_revision=base,
                           shape='circle', action=BODY)
        phone.send(put(self.store.collection_revision - 1))
        self.assertEqual(phone.expect('beam_result')['status'], 'conflict')
        self.assertTrue(self.store.authorise_run(PEER, SET, ACTION, self.record['content_hash']))
        phone.send(put(self.store.collection_revision))
        self.assertEqual(phone.expect('beam_result')['status'], 'draft_saved')
        self.assertFalse(self.store.authorise_run(PEER, SET, ACTION, self.record['content_hash']))

    def test_run_stale_revoked_and_valid_fail_closed_without_runner(self):
        _, phone, _ = self.connect()
        def invoke(**changes):
            data = dict(set_id=SET, action_id=ACTION, revision=self.record['revision'],
                        collection_revision=self.store.collection_revision, content_hash=self.record['content_hash'],
                        run_id=str(uuid.uuid4()), route_generation=0)
            data.update(changes)
            phone.send(request('beam_invoke', **data))
            return phone.expect('beam_invoke_result')['status']
        self.assertEqual(invoke(revision=self.record['revision'] + 1), 'stale_action')
        self.assertEqual(invoke(), 'unsupported_context')
        self.store.set_peer_grants(PEER, SET)
        self.assertEqual(invoke(), 'permission_denied')

    def test_malformed_and_spoofed_frames_do_not_reach_store(self):
        machine, phone, _ = self.connect()
        revision = self.store.collection_revision
        bad = request(set_id=None)
        bad['data']['peer_id'] = protocol.id_text(C)
        phone.send(bad)
        bad = request(set_id=None)
        bad['data']['owner_id'] = PEER
        phone.send(bad)
        duplicate = protocol.parse_message(('{"type":"beam_menu_get","data":{"owner_id":"' + OWNER + '","request_id":"' + str(uuid.uuid4()) + '","set_id":null,"set_id":null}}').encode())
        self.assertIsNone(wire.read(duplicate))
        count = len(machine.paired)
        phone.send(protocol.paired_msg([]))
        self.assertTrue(wait_for(lambda: len(machine.paired) > count))
        self.assertEqual(self.store.collection_revision, revision)
        self.assertEqual(machine.injector.seen(), [])

    def test_revoked_pairing_and_replaced_link_are_rejected(self):
        machine, phone, _ = self.connect()
        # Link publication precedes startup notifications; a reply proves that startup finished.
        phone.send(request(set_id=None))
        menu = phone.expect('beam_menu')
        self.assertIsNotNone(menu)
        self.assertEqual(menu['set_id'], SET)
        link = machine.responder._links[B]
        peers = list(machine.settings.data['peers'])
        machine.settings.data['peers'].clear()
        with patch.object(self.endpoint, 'receive', wraps=self.endpoint.receive) as receive, \
                patch.object(machine.responder, 'send', wraps=machine.responder.send) as send:
            machine.responder._dispatch(link, request(set_id=None))
            receive.assert_not_called()
            send.assert_not_called()
            machine.settings.data['peers'].extend(peers)
            with machine.responder._lock:
                machine.responder._links[B] = object()
                try:
                    machine.responder._dispatch(link, request(set_id=None))
                    receive.assert_not_called()
                    send.assert_not_called()
                finally:
                    machine.responder._links[B] = link

    def test_real_outbound_bootstrap_full_budget_and_source_cache(self):
        caps = ['text', 'phone_layout_v1', 'profiles', 'layout'] + [f'feature{i}' for i in range(12)]
        machine = Machine([entry(B, 'Source')], caps=caps)
        machine.responder.beam_endpoint = self.endpoint
        machine.start()
        self.addCleanup(self._stop_machine, machine)
        side = Side(machine)
        identity = side.identity
        side.identity = lambda: identity(caps=caps)
        source = BeamEndpoint(BeamStore(Path(self.temp.name) / 'source.json', PEER))
        link = side.link(beam_endpoint=source)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(link.live))
        self.assertIn('beam_v1', link.caps)
        self.assertEqual(len(link._own_caps), len(caps) + 1)
        self.assertTrue(set(caps) <= link._own_caps)
        self.assertTrue({'text', 'layout', 'profiles'} <= link._own_caps)
        self.assertTrue(wait_for(lambda: link.beam_client.menu is not None, timeout=.5),
                        'The real desktop source must fetch its owner menu on connection')
        mutation = request('beam_put', operation_id=str(uuid.uuid4()), set_id=SET, action_id=ACTION,
            base_revision=self.record['revision'], base_collection_revision=self.store.collection_revision,
            shape='circle', action=BODY)
        self.assertTrue(link.post(mutation))
        self.assertTrue(wait_for(lambda: any(msg['type'] == 'beam_result' for msg in side.messages)))
        self.assertEqual(next(msg['data']['status'] for msg in side.messages if msg['type'] == 'beam_result'), 'draft_saved')
        self.store.set_peer_grants(PEER, SET)
        self.assertTrue(wait_for(lambda: link.beam_client.menu is None))
        self.assertFalse(link.post(request('beam_invoke', set_id=SET, action_id=ACTION,
            revision=self.record['revision'], collection_revision=self.store.collection_revision,
            content_hash=self.record['content_hash'], run_id=str(uuid.uuid4()), route_generation=0)))

    def test_menu_edit_privacy_rechecked_after_queue_and_grant_revocation(self):
        menu = self.endpoint.receive(PEER, request(set_id=SET), capability='beam_v1')
        edit = self.endpoint.receive(PEER, request('beam_edit_get', set_id=SET, action_id=ACTION), capability='beam_v1')
        self.assertTrue(self.endpoint.response_current(PEER, menu))
        self.assertTrue(self.endpoint.response_current(PEER, edit))
        self.store.set_peer_grants(PEER, SET)
        self.assertFalse(self.endpoint.response_current(PEER, menu))
        self.assertFalse(self.endpoint.response_current(PEER, edit))

    def test_flow_offer_negotiates_a_only_and_preserves_macro_budget(self):
        for platform in ('ios', 'android'):
            machine = Machine([entry(B, 'Source', platform=platform, port=0)],
                              caps=['phone_layout_v1', 'profiles', 'settings'] + [f'feature{i}' for i in range(13)])
            machine.responder.beam_endpoint = self.endpoint
            machine.start()
            self.addCleanup(self._stop_machine, machine)
            phone = Initiator(machine)
            self.addCleanup(phone.close)
            welcome = phone.handshake(phone.hello(platform=platform, port=0,
                caps=['phone_layout_v1', 'phone_layout_macros_v1', 'beam_flows_v1']))
            self.assertEqual(len(welcome['caps']), 17)
            self.assertIn('phone_layout_macros_v1', welcome['caps'])
            self.assertIn('phone_layout_v1', welcome['caps'])
            self.assertIn('beam_v1', welcome['caps'])
            phone.send(request(set_id=SET))
            self.assertEqual(phone.expect('beam_menu')['set_id'], SET)
            phone.close()
            self._stop_machine(machine)

    def test_unpair_purges_persisted_grants_even_without_connected_peer(self):
        machine, phone, _ = self.connect()
        phone.close()
        machine.settings.data['peers'].clear()
        machine.responder.peers_changed()
        self.store.pair_peer(PEER)
        self.assertIsNone(self.store.menu_snapshot(PEER, SET))

    def test_unauthorised_mutations_do_not_consume_durable_receipt_capacity(self):
        self.store.set_peer_grants(PEER, SET, read=True)
        before = self.store.path.read_bytes()
        for _ in range(260):
            result = self.endpoint.receive(PEER, request('beam_put', operation_id=str(uuid.uuid4()),
                set_id=SET, action_id=ACTION, base_revision=self.record['revision'],
                base_collection_revision=self.store.collection_revision, shape='circle', action=BODY), capability='beam_v1')
            self.assertIsNotNone(result)
            self.assertEqual(result['data']['status'], 'permission_denied')
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_mutation_wire_status_survives_draft_review_and_reopen(self):
        for stale in (False, True):
            message = request('beam_put', operation_id=str(uuid.uuid4()),
                set_id=SET, action_id=ACTION, base_revision=self.record['revision'],
                base_collection_revision=self.store.collection_revision - int(stale), shape='circle', action=BODY)
            first = self.endpoint.receive(PEER, message, capability='beam_v1')
            # Review may remove the draft; durable operation results cannot depend on its survival.
            for draft_id in list(self.store._data['drafts']):
                self.store.review_draft(draft_id, accept=False)
            self.store = BeamStore(self.store.path, OWNER)
            self.endpoint = BeamEndpoint(self.store)
            retry = self.endpoint.receive(PEER, message, capability='beam_v1')
            self.assertEqual(retry, first)
            self.assertEqual(first['data']['status'], 'conflict' if stale else 'draft_saved')

    def test_private_or_missing_menu_are_indistinguishable(self):
        self.store.set_peer_grants(PEER, SET)
        self.assertIsNone(self.endpoint.receive(PEER, request(set_id=SET), capability='beam_v1'))
        self.assertIsNone(self.endpoint.receive(PEER, request(set_id=str(uuid.uuid4())), capability='beam_v1'))

    def test_authenticated_raw_duplicate_unknown_and_oversized_frames_are_ignored(self):
        machine, phone, _ = self.connect()
        route = phone.take()
        self.assertEqual(phone.answer(route)[0], protocol.MSG_ACCEPT)
        base = ('{"type":"beam_menu_get","data":{"owner_id":"' + OWNER + '","request_id":"' + str(uuid.uuid4()) + '","set_id":null')
        raw_cases = [(base + ',"set_id":null}}').encode(),
                     (base.replace('beam_menu_get', 'beam_hidden') + '}}').encode(),
                     (base + ',"unknown":NaN}}').encode(),
                     (base + ',"unknown":"' + 'x' * 65536 + '"}}').encode()]
        revision = self.store.collection_revision
        with patch.object(protocol, 'parse_message', wraps=protocol.parse_message) as parsed:
            for raw in raw_cases:
                phone.sock.sendall(phone.session.seal_raw(raw))
            phone.send(request(set_id=SET))
            self.assertEqual(phone.expect('beam_menu')['set_id'], SET)
            self.assertTrue(all(len(call.args[0]) <= 65536 for call in parsed.call_args_list))
        self.assertEqual(self.store.collection_revision, revision)
        self.assertEqual(machine.injected(), [])
