import copy
import unittest
import uuid

from core import protocol
from core.beam_link import BeamClient
from core.tests.test_beam_link import OWNER, SET, ACTION, request


class BeamClientTests(unittest.TestCase):
    def setUp(self):
        self.client = BeamClient(OWNER)
        self.get = request(set_id=SET)
        self.menu = {'type': 'beam_menu', 'data': dict(owner_id=OWNER,
            request_id=self.get['data']['request_id'], set_id=SET, collection_revision=8,
            entries=[dict(action_id=ACTION, revision=2, content_hash='a' * 64,
                shape='circle', label='Actions', available=True,
                confirmation_required=False, requires_flows=False)], deleted=[], next_offset=None)}

    def test_unsolicited_wrong_owner_and_unexpected_response_are_dropped(self):
        self.assertIsNone(self.client.receive(self.menu))
        self.assertIsNotNone(self.client.prepare(self.get))
        bad = copy.deepcopy(self.menu)
        bad['data']['owner_id'] = protocol.id_text(bytes(range(1, 17)))
        self.assertIsNone(self.client.receive(bad))
        self.assertIsNotNone(self.client.receive(self.menu))
        self.assertEqual(self.client.menu['entries'][0]['label'], 'Actions')
        self.assertIsNone(self.client.receive(self.menu))

    def test_changed_and_disconnect_prevent_late_cache_resurrection(self):
        self.client.prepare(self.get)
        self.client.receive(self.menu)
        self.get['data']['request_id'] = str(uuid.uuid4())
        self.client.prepare(self.get)
        self.menu['data']['request_id'] = self.get['data']['request_id']
        self.client.receive({'type': 'beam_changed', 'data': dict(owner_id=OWNER, set_id=SET, collection_revision=9)})
        self.assertIsNone(self.client.menu)
        self.assertIsNone(self.client.receive(self.menu))
        self.get['data']['request_id'] = str(uuid.uuid4())
        self.menu['data']['request_id'] = self.get['data']['request_id']
        self.client.prepare(self.get)
        self.assertIsNone(self.client.receive(self.menu))
        self.menu['data']['collection_revision'] = 9
        self.client.prepare(self.get)
        self.client.invalidate()
        self.assertIsNone(self.client.receive(self.menu))

    def test_pending_capacity_and_reused_request_ids_do_not_overwrite(self):
        self.assertIsNotNone(self.client.prepare(self.get))
        self.assertIsNone(self.client.prepare(self.get))
        for _ in range(63):
            self.assertIsNotNone(self.client.prepare(request(set_id=SET)))
        self.assertIsNone(self.client.prepare(request(set_id=SET)))

    def test_newer_edit_and_partial_snapshot_invalidate_old_menu(self):
        for partial in (False, True):
            self.setUp()
            self.client.prepare(self.get)
            self.client.receive(self.menu)
            newer = request('beam_edit_get', set_id=SET, action_id=ACTION) if not partial else request(set_id=SET)
            self.client.prepare(newer)
            if partial:
                response = copy.deepcopy(self.menu)
                response['data'].update(request_id=newer['data']['request_id'], collection_revision=9, next_offset=1)
            else:
                response = dict(type='beam_edit', data=dict(owner_id=OWNER,
                    request_id=newer['data']['request_id'], set_id=SET, action_id=ACTION,
                    revision=2, collection_revision=9, shape='circle', content_hash='a' * 64,
                    action={'version': 1, 'name': 'Actions', 'steps': [{'kind': 'beamer', 'action': 'show_action_list'}]}))
            self.client.receive(response)
            self.assertIsNone(self.client.menu)
            self.assertIsNone(self.client.prepare(request('beam_invoke', set_id=SET, action_id=ACTION,
                revision=2, collection_revision=8, content_hash='a' * 64,
                run_id=str(uuid.uuid4()), route_generation=0)))

    def test_invalidated_queued_request_cannot_rejoin_new_generation(self):
        old = self.client.prepare(self.get)
        self.assertTrue(self.client.pending(old))
        self.client.invalidate()
        current = self.client.prepare(self.get)
        self.assertFalse(self.client.pending(old))
        self.assertTrue(self.client.pending(current))

    def test_expired_requests_and_correlation_fields_never_authorise(self):
        now = [0.0]
        self.client = BeamClient(OWNER, clock=lambda: now[0])
        self.client.prepare(self.get)
        self.menu['data']['set_id'] = str(uuid.uuid4())
        self.assertIsNone(self.client.receive(self.menu))
        self.menu['data']['set_id'] = SET
        now[0] = 30
        self.assertIsNone(self.client.receive(self.menu))

    def test_full_flow_references_require_the_actual_negotiated_flow_capability(self):
        self.menu['data']['entries'][0]['requires_flows'] = True
        for capability in ('beam_v1', 'beam_flows_v1'):
            with self.subTest(capability=capability):
                client = BeamClient(OWNER, capability=capability)
                client.prepare(self.get)
                self.assertIsNotNone(client.receive(self.menu))
                invocation = request('beam_invoke', set_id=SET, action_id=ACTION,
                    revision=2, collection_revision=8, content_hash='a' * 64,
                    run_id=str(uuid.uuid4()), route_generation=0)
                prepared = client.prepare(invocation)
                self.assertEqual(prepared is not None, capability == 'beam_flows_v1')

    def test_newer_edit_invalidates_already_queued_invocation(self):
        self.client.prepare(self.get)
        self.client.receive(self.menu)
        queued = self.client.prepare(request('beam_invoke', set_id=SET, action_id=ACTION,
            revision=2, collection_revision=8, content_hash='a' * 64,
            run_id=str(uuid.uuid4()), route_generation=0))
        edit = request('beam_edit_get', set_id=SET, action_id=ACTION)
        self.client.prepare(edit)
        self.client.receive(dict(type='beam_edit', data=dict(owner_id=OWNER,
            request_id=edit['data']['request_id'], set_id=SET, action_id=ACTION,
            revision=2, collection_revision=9, shape='circle', content_hash='a' * 64,
            action={'version': 1, 'name': 'Actions', 'steps': [{'kind': 'beamer', 'action': 'show_action_list'}]})))
        self.assertFalse(self.client.pending(queued))
