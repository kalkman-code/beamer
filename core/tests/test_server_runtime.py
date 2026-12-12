import json
import socket
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from beamerd.runtime import ServerRuntime, ServerState, local_request
from core import pairing, protocol
from core import feature_flags
from core.tests.responder_harness import Initiator, wait_for
from core.tests.test_pairing_service import read_frame, send_frame


@unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'Server runtime requires Unix account credentials')
@patch.object(feature_flags, "PHONE_FEATURES", True)
class ServerRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / 'state'
        ServerState.initialise(self.directory, 'Fixture server')
        self.config = self.root / 'actions.toml'
        self.configure('ungranted')
        self.runtime = ServerRuntime(self.directory, self.config, port=0, pair_port=0)
        self.addCleanup(self.runtime.close)
        self.runtime.start()
        self.assertTrue(wait_for(lambda: self.runtime.responder.listening_port is not None))
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.phone = bytes(range(17, 33))

    def configure(self, peer):
        self.config.write_text('[[action]]\nid="fixture"\nlabel="Fixture status"\npeers=["'
            + peer + '"]\nargv=["/usr/bin/true"]\ncooldown=0.1\n')
        self.config.chmod(0o600)

    def pair(self):
        offer = local_request(self.directory, {'command': 'pair', 'address': '127.0.0.1'})
        self.assertTrue(offer['qr'].startswith('beamer://server?v=4&'))
        public = self.key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        with socket.create_connection(('127.0.0.1', self.runtime.pairing.tcp_port), timeout=3) as sock:
            beacon = read_frame(sock)
            self.assertEqual(beacon['pairing'], 4)
            client = pairing.PairingClient(beacon['pair'], offer['code'], 'Fixture phone', self.phone,
                version=4, platform='ios', port=0, server_key=public)
            send_frame(sock, client.start())
            send_frame(sock, client.accept(read_frame(sock)))
            token = client.finish(read_frame(sock))
        return token

    def connect(self, token, caps=('server_v2',)):
        client = Initiator(self.runtime, peer=self.phone, key=token)
        self.addCleanup(client.close)
        welcome = client.handshake(client.hello(platform='ios', port=0, caps=list(caps)))
        self.assertFalse(welcome['accepts'])
        self.assertTrue(wait_for(lambda: self.phone in self.runtime.responder.links()))
        return client

    def request(self, client, kind, **data):
        client.send({'type': kind, 'data': data})

    def test_real_pair_encrypted_menu_proof_run_history_and_revocation(self):
        token = self.pair()
        principal = protocol.id_text(protocol.key_id(token))
        self.configure(principal)
        self.assertEqual(local_request(self.directory, {'command': 'reload'}), {'reloaded': True})
        client = self.connect(token)
        self.request(client, 'server_menu_get', request_id='menu')
        menu = client.expect('server_menu')
        self.assertEqual(menu['machine_id'], self.runtime.state.data['id'])
        action = menu['actions'][0]
        self.request(client, 'server_action_prepare', request_id='run', action_id=action['id'], action_hash=action['hash'])
        challenge = client.expect('server_action_challenge')
        self.assertIsNotNone(challenge)
        signature = pairing._b64(self.key.sign(pairing._unb64(challenge['challenge']), ec.ECDSA(hashes.SHA256())))
        self.request(client, 'server_action_run', request_id='run', signature=signature)
        result = client.expect('server_action_result')
        self.assertEqual(result['status'], 'success')
        self.request(client, 'server_history_get', request_id='history')
        self.assertEqual(client.expect('server_history')['runs'][0]['request_id'], 'run')
        peers = local_request(self.directory, {'command': 'peers'})['peers']
        self.assertEqual(peers[0]['key_id'], principal)
        self.assertNotIn('token', peers[0])
        self.assertEqual(local_request(self.directory, {'command': 'revoke', 'peer': protocol.id_text(self.phone)}),
                         {'revoked': True})
        self.assertTrue(wait_for(lambda: self.phone not in self.runtime.responder.links()))
        self.assertEqual(ServerState(self.directory).data['peers'], [])

    def test_re_enrolment_after_a_lost_pair_done_starts_without_the_old_grants(self):
        first = self.pair()
        old_principal = protocol.id_text(protocol.key_id(first))
        self.configure(old_principal)
        local_request(self.directory, {'command': 'reload'})
        # The phone never linked, so the second pairing replaces the first as a lost pair_done.
        second = self.pair()
        peers = local_request(self.directory, {'command': 'peers'})['peers']
        self.assertEqual(len(peers), 1)
        self.assertNotEqual(peers[0]['key_id'], old_principal)
        client = self.connect(second)
        self.request(client, 'server_menu_get', request_id='menu')
        self.assertEqual(client.expect('server_menu')['actions'], [])

    def test_no_input_clipboard_file_or_settings_even_with_hostile_caps(self):
        token = self.pair()
        client = self.connect(token, ('server_v2', 'text', 'clipboard', 'settings', 'files'))
        inbound = self.runtime.responder._links[self.phone]
        self.assertFalse(inbound.allow_drive)
        with patch.object(self.runtime.responder, '_on_input', side_effect=AssertionError('input reached')):
            client.key(protocol.MSG_KEYDOWN, 'a')
            self.request(client, 'settings', anything=True)
            self.request(client, 'server_menu_get', request_id='after-input')
            self.assertIsNotNone(client.expect('server_menu'))
        self.assertIsNone(self.runtime.responder.owner)
        # A saved drive grant cannot alter the separate service's authority.
        data = self.runtime.state.load()
        data['peers'][0]['allow_drive'] = True
        self.runtime.state.save(data)
        self.runtime.responder.peers_changed()
        self.assertFalse(inbound.allow_drive)

    def test_wrong_capability_and_duplicate_plaintext_refuse_menu(self):
        token = self.pair()
        client = self.connect(token, ('server_v1',))
        self.request(client, 'server_menu_get', request_id='legacy')
        self.assertIsNone(client.expect('server_menu', timeout=0.1))
        client.close()
        client = self.connect(token)
        with client.session.send_lock:
            client.sock.sendall(client.session.seal_raw(b'{"type":"server_menu_get","data":{"request_id":"a","request_id":"b"}}'))
        self.assertIsNone(client.expect('server_menu', timeout=0.1))
        self.request(client, 'server_menu_get', request_id='valid')
        self.assertIsNotNone(client.expect('server_menu'))

    def test_local_control_socket(self):
        self.assertEqual(local_request(self.directory, {'command': 'status'})['capability'], 'server_v2')
        self.assertEqual(local_request(self.directory, {'command': 'reload'}), {'reloaded': True})

    def test_private_state_and_nonterminal_pairing_cli(self):
        from beamerd.__main__ import main
        with patch('sys.stdout.isatty', return_value=False):
            self.assertEqual(main(['--state', str(self.directory), 'pair', '--address', '127.0.0.1']), 1)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.directory / 'state.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(local_request(self.directory, {'command': 'status'})['capability'], 'server_v2')

    def test_abandoned_state_write_is_removed_after_runtime_lease(self):
        pending = self.directory / 'state.pending'
        pending.write_text('{"incomplete":')
        pending.chmod(0o600)
        self.runtime.close()
        self.runtime = ServerRuntime(self.directory, self.config, port=0, pair_port=0)
        self.addCleanup(self.runtime.close)
        self.assertFalse(pending.exists())
        self.assertEqual(ServerState(self.directory).data['name'], 'Fixture server')
        self.runtime.start()

    def test_shutdown_unlinks_control_before_releasing_lease_and_is_idempotent(self):
        path = self.runtime.control_path
        self.assertTrue(path.exists())
        release_observations = []
        close_endpoint = self.runtime.endpoint.close

        def close_endpoint_after_socket_cleanup():
            release_observations.append(path.exists())
            close_endpoint()

        with patch.object(self.runtime.endpoint, 'close', side_effect=close_endpoint_after_socket_cleanup):
            self.runtime.close()
        self.assertEqual(release_observations, [False])
        replacement = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(replacement.close)
        replacement.bind(str(path))
        self.runtime.close()
        self.assertTrue(path.exists())
        path.unlink()
