import base64
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from core import pairing, protocol
from core.server_actions import ActionError, ActionRegistry, ServerEndpoint
from core.tests import waiting


@unittest.skipUnless(os.name == 'posix', 'Server actions require Unix private files and executors')
class ServerActionsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / 'actions.toml'
        self.config.write_text('[[action]]\nid="fixture"\nlabel="Fixture"\npeers=["'
            + protocol.id_text(bytes([2]) * 16) + '"]\nargv=["/usr/bin/true"]\n')
        self.config.chmod(0o600)
        self.registry = ActionRegistry.load(self.config)
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.peer = protocol.id_text(bytes([2]) * 16)
        self.machine = protocol.id_text(bytes([1]) * 16)
        self.entry = {'server_key': pairing._b64(self.key.public_key().public_bytes(
            Encoding.X962, PublicFormat.UncompressedPoint))}
        self.live = True
        self.replies = []
        self.endpoint = ServerEndpoint(self.registry, self.root / 'execution.sqlite', self.machine)
        self.addCleanup(self.endpoint.close)

    def receive(self, kind, **data):
        return self.endpoint.receive(self.peer, 'epoch1', self.entry, {'type': kind, 'data': data},
            live=lambda: self.live, post=self.replies.append)

    def prepare(self, ident='run1'):
        action = self.registry.menu(self.peer)[0]
        reply = self.receive('server_action_prepare', request_id=ident,
            action_id=action['id'], action_hash=action['hash'])
        return reply['data']

    def sign(self, challenge):
        raw = pairing._unb64(challenge['challenge'])
        return pairing._b64(self.key.sign(raw, ec.ECDSA(hashes.SHA256())))

    def wait(self):
        self.assertTrue(waiting.happened(self.endpoint))
        self.assertTrue(self.replies)
        return self.replies[-1]['data']

    def test_proof_runs_fixed_command_and_history_survives_restart(self):
        challenge = self.prepare()
        self.assertEqual(len(pairing._unb64(challenge['challenge']).split(b'\n')), 10)
        self.receive('server_action_run', request_id='run1', signature=self.sign(challenge))
        self.assertEqual(self.wait()['status'], 'success')
        self.endpoint.close()
        self.endpoint = ServerEndpoint(self.registry, self.root / 'execution.sqlite', self.machine)
        history = self.receive('server_history_get', request_id='history')['data']['runs']
        self.assertEqual((history[0]['request_id'], history[0]['status']), ('run1', 'success'))
        repeated = self.prepare()
        result = self.receive('server_action_run', request_id='run1', signature=self.sign(repeated))
        self.assertEqual(result['data']['status'], 'permission_denied')

    def test_legacy_unproved_and_forged_proof_cannot_launch(self):
        self.assertIsNone(self.receive('server_action_run', request_id='legacy', action_id='fixture'))
        challenge = self.prepare()
        wrong = ec.generate_private_key(ec.SECP256R1())
        signature = pairing._b64(wrong.sign(pairing._unb64(challenge['challenge']), ec.ECDSA(hashes.SHA256())))
        reply = self.receive('server_action_run', request_id='run1', signature=signature)
        self.assertEqual(reply['data']['status'], 'permission_denied')
        self.assertEqual(self.receive('server_history_get', request_id='h')['data']['runs'], [])

    def test_revocation_epoch_expiry_and_stale_registry_refuse_run(self):
        challenge = self.prepare()
        self.live = False
        self.assertIsNone(self.receive('server_action_run', request_id='run1', signature=self.sign(challenge)))
        self.live = True
        reply = self.endpoint.receive(self.peer, 'epoch2', self.entry,
            {'type': 'server_action_run', 'data': {'request_id': 'run1', 'signature': self.sign(challenge)}},
            live=lambda: True, post=self.replies.append)
        self.assertEqual(reply['data']['status'], 'permission_denied')
        self.endpoint.clock = lambda: time.time() + 60
        reply = self.receive('server_action_run', request_id='run1', signature=self.sign(challenge))
        self.assertEqual(reply['data']['status'], 'permission_denied')

    def test_cancel_before_confirmation_and_unlisted_peer(self):
        challenge = self.prepare()
        self.receive('server_action_cancel', request_id='run1')
        self.assertEqual(self.receive('server_action_run', request_id='run1',
            signature=self.sign(challenge))['data']['status'], 'permission_denied')
        self.assertEqual(self.registry.menu('unknown'), [])

    def test_config_rejects_symlink_unknown_fields_and_writable_files(self):
        link = self.root / 'link.toml'
        link.symlink_to(self.config)
        with self.assertRaises(ActionError):
            ActionRegistry.load(link)
        self.config.chmod(0o666)
        with self.assertRaises(ActionError):
            ActionRegistry.load(self.config)
        self.config.chmod(0o600)
        self.config.write_text(self.config.read_text() + 'unknown=true\n')
        with self.assertRaises(ActionError):
            ActionRegistry.load(self.config)

    def test_single_instance_and_missing_execution_database_fail_closed(self):
        with self.assertRaises(ValueError):
            ServerEndpoint(self.registry, self.root / 'execution.sqlite', self.machine)
        self.endpoint.close()
        (self.root / 'execution.sqlite').unlink()
        with self.assertRaises(ValueError):
            ServerEndpoint(self.registry, self.root / 'execution.sqlite', self.machine)
