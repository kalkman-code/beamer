"""Real receiver setup starts from the authenticated pairing book, with no Beam grants."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from core import feature_flags, protocol, receiver
from core.beam_link import BeamEndpoint
from core.beam_store import BeamStore, StoreError
from core.tests import made_up_time
from core.tests.beam_a_harness import OWNER, request
from core.tests.responder_harness import B, C, D, Initiator, Machine, entry, wait_for
from core.tests.test_link import Side


@made_up_time.each_test
class BeamSetupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = BeamStore(Path(directory.name) / 'owner.json', OWNER)
        self.set_id = str(uuid.uuid4())
        self.store.create_set(self.set_id, 'Private owner set', private=True)
        self.endpoint = BeamEndpoint(self.store)

    def machine(self):
        machine = Machine([entry(B, 'Direct source', paired_with=[protocol.id_text(C)]),
                           entry(D, 'Legacy token', from_1_4=True)])
        machine.responder.beam_endpoint = self.endpoint
        machine.start()
        self.addCleanup(machine.stop)
        return machine

    def test_pairing_book_initialises_controls_without_inferred_authority(self):
        self.machine()
        self.assertEqual([{'peer_id': protocol.id_text(B), 'sets': {}, 'menu_default': None}],
                         self.store.owner_peer_grants())
        self.assertIsNone(self.store.menu_snapshot(protocol.id_text(B)))
        self.assertIsNone(self.store.menu_snapshot(protocol.id_text(B), self.set_id))

    def test_constructor_endpoint_also_reconciles_existing_pairings(self):
        machine = Machine([entry(B, 'Direct source')])
        responder = receiver.LinkResponder(machine.book, lambda: {}, beam_endpoint=self.endpoint,
                                           status_callback=lambda *_: None)
        self.assertEqual([protocol.id_text(B)],
                         [row['peer_id'] for row in self.store.owner_peer_grants()])
        self.assertIs(responder.beam_endpoint, self.endpoint)

    @patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_owner_chooses_readable_default_before_real_encrypted_menu_request(self):
        machine = self.machine()
        machine.settings.peer(protocol.id_text(B)).update(platform='ios', port=0)
        peer_id = protocol.id_text(B)
        self.assertIsNone(self.store.peer_default(peer_id))
        self.store.set_peer_grants(peer_id, self.set_id, read=True, menu_default=True)
        source = Initiator(machine, B)
        self.addCleanup(source.close)
        source.handshake(source.hello(platform='ios', port=0, caps=['text', 'beam_v1']))
        self.assertTrue(wait_for(lambda: B in machine.responder.links()))
        get = request(set_id=None)
        source.send(get)
        menu = source.expect('beam_menu', where=lambda data: data['request_id'] == get['data']['request_id'])
        self.assertIsNotNone(menu)
        self.assertEqual(self.set_id, menu['set_id'])
        self.assertEqual([], menu['entries'])
        self.assertFalse(self.store.owner_peer_grants()[0]['sets'][self.set_id]['run'])

    def test_reconcile_preserves_existing_grants_and_default_until_actual_removal(self):
        machine = self.machine()
        peer_id = protocol.id_text(B)
        self.store.set_peer_grants(peer_id, self.set_id, read=True, edit=True, menu_default=True)
        before = self.store.owner_peer_grants()
        revision = self.store.collection_revision
        machine.responder.peers_changed()
        self.assertEqual(before, self.store.owner_peer_grants())
        self.assertEqual(revision, self.store.collection_revision)
        machine.settings.data['peers'] = [entry(C, 'New direct source')]
        machine.responder.peers_changed()
        self.assertEqual([{'peer_id': protocol.id_text(C), 'sets': {}, 'menu_default': None}],
                         self.store.owner_peer_grants())
        self.assertIsNone(self.store.menu_snapshot(peer_id))
        machine.settings.data['peers'].append(entry(B, 'Paired again'))
        machine.responder.peers_changed()
        restored = next(row for row in self.store.owner_peer_grants() if row['peer_id'] == peer_id)
        self.assertEqual({}, restored['sets'])
        self.assertIsNone(restored['menu_default'])

    def test_menu_default_requires_read_and_can_be_explicitly_cleared(self):
        self.machine()
        peer_id = protocol.id_text(B)
        before = self.store.owner_peer_grants()
        with self.assertRaises(StoreError):
            self.store.set_peer_grants(peer_id, self.set_id, read=False, menu_default=True)
        self.assertEqual(before, self.store.owner_peer_grants())
        self.store.set_peer_grants(peer_id, self.set_id, read=True, menu_default=True)
        self.assertEqual(self.set_id, self.store.peer_default(peer_id))
        self.store.set_peer_grants(peer_id, self.set_id, read=True, menu_default=False)
        self.assertIsNone(self.store.peer_default(peer_id))
        self.assertIsNone(self.store.menu_snapshot(peer_id))
        self.assertIsNotNone(self.store.menu_snapshot(peer_id, self.set_id))
        self.store.set_peer_grants(peer_id, self.set_id, read=True, menu_default=True)
        self.store.set_peer_grants(peer_id, self.set_id, read=False)
        self.assertIsNone(self.store.peer_default(peer_id))
        self.assertIsNone(self.store.menu_snapshot(peer_id, self.set_id))

    def test_grant_dialog_cannot_save_over_a_changed_owner_review(self):
        self.machine()
        revision = self.store.collection_revision
        self.store.create_set(str(uuid.uuid4()), 'Changed while reviewing')
        with self.assertRaises(StoreError):
            self.store.set_peer_grants(protocol.id_text(B), self.set_id, read=True, menu_default=True,
                                       expected_collection_revision=revision)
        self.assertEqual({}, self.store.owner_peer_grants()[0]['sets'])
        self.assertIsNone(self.store.peer_default(protocol.id_text(B)))

    def test_a_connected_source_fetches_first_explicitly_granted_default(self):
        machine = self.machine()
        side = Side(machine)
        source_store = BeamStore(self.store.path.with_name('source.json'), protocol.id_text(B))
        link = side.link(beam_endpoint=BeamEndpoint(source_store))
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(link.live))
        self.assertIsNone(link.beam_client.menu)
        self.store.set_peer_grants(protocol.id_text(B), self.set_id, read=True, menu_default=True)
        self.assertTrue(wait_for(lambda: link.beam_client.menu is not None, timeout=.5),
                        'First explicit menu grant must reach an already connected desktop source')
        self.assertEqual(self.set_id, link.beam_client.menu['set_id'])
