from contextlib import redirect_stderr
import errno
import io
import json
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from beamerd.runtime import ServerRuntime, ServerState, _control_peer_uid, local_request
from core import feature_flags
from core.server_actions import ActionError
from core.tests import waiting


@unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'Unix account credentials required')
class ControlSocketAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / 'state'
        ServerState.initialise(self.directory, 'Control fixture')
        self.config = self.root / 'actions.toml'
        self.config.write_text('[[action]]\nid="fixture"\nlabel="Fixture"\n'
                               'peers=["ungranted"]\nargv=["/usr/bin/true"]\n')
        self.config.chmod(0o600)
        self.runtime = ServerRuntime(self.directory, self.config, port=0, pair_port=0)
        self.addCleanup(self.runtime.close)
        self.runtime.start()

    def raw_request(self, payload):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            client.connect(str(self.runtime.control_path))
            if payload is not None:
                client.sendall(payload)
                try:
                    client.shutdown(socket.SHUT_WR)
                except OSError as exc:
                    if exc.errno != errno.ENOTCONN:
                        raise
            with client.makefile('rb') as reply:
                return json.loads(reply.readline())

    @patch.object(feature_flags, 'PHONE_FEATURES', False)
    def test_pairing_refused_without_phone_features_keeps_the_listener_running(self):
        for _attempt in range(2):
            self.assertEqual(local_request(self.directory, {'command': 'pair', 'address': '127.0.0.1'}),
                             {'error': 'Local command refused'})
        self.assertFalse(local_request(self.directory, {'command': 'status'})['pairing'])

    @patch.object(feature_flags, 'PHONE_FEATURES', True)
    def test_owner_can_read_status_and_manage_pairing_over_socket(self):
        status = local_request(self.directory, {'command': 'status'})
        self.assertEqual(status, dict(id=self.runtime.state.data['id'], name='Control fixture',
                                     port=self.runtime.port, pairing=False, capability='server_v2'))
        self.assertEqual(local_request(self.directory, {'command': 'peers'}), {'peers': []})
        offer = local_request(self.directory, {'command': 'pair', 'address': '127.0.0.1'})
        self.assertTrue(offer['qr'].startswith('beamer://server?v=4&'))
        self.assertTrue(local_request(self.directory, {'command': 'status'})['pairing'])
        self.assertEqual(local_request(self.directory, {'command': 'cancel-pairing'}), {'cancelled': True})
        self.assertFalse(local_request(self.directory, {'command': 'status'})['pairing'])

    def test_reload_refuses_bad_config_and_preserves_previous_registry(self):
        self.assertEqual(local_request(self.directory, {'command': 'reload'}), {'reloaded': True})
        self.config.write_text('[[action]\n')
        self.assertEqual(local_request(self.directory, {'command': 'reload'}), {'error': 'Local command refused'})
        self.assertEqual(list(self.runtime.endpoint.registry.actions), ['fixture'])
        self.assertEqual(local_request(self.directory, {'command': 'status'})['capability'], 'server_v2')

    def test_invalid_requests_are_refused_without_stopping_listener(self):
        for payload in (b'{"command":"status","command":"pair"}\n', b'[]\n',
                        b'{"command":"status","extra":true}\n', b'{"command":"unknown"}\n',
                        b'{"command":"revoke","peer":"missing"}\n', b'not-json\n',
                        b'{"command":"status"}', b'{}\n{}\n', b'x' * 4096 + b'\n'):
            with self.subTest(payload=payload[:80]):
                self.assertEqual(self.raw_request(payload), {'error': 'Local command refused'})
                self.assertEqual(local_request(self.directory, {'command': 'status'})['capability'], 'server_v2')

    def test_malformed_pair_address_does_not_stop_listener(self):
        self.assertEqual(self.raw_request(b'{"command":"pair","address":[]}\n'),
                         {'error': 'Local command refused'})
        self.assertFalse(local_request(self.directory, {'command': 'status'})['pairing'])

    def test_deeply_nested_json_does_not_stop_listener(self):
        self.assertEqual(self.raw_request(b'[' * 1100 + b']' * 1100 + b'\n'),
                         {'error': 'Local command refused'})
        self.assertEqual(local_request(self.directory, {'command': 'status'})['capability'], 'server_v2')

    def test_other_account_is_refused_before_pairing_changes(self):
        uid = os.geteuid()
        with patch('beamerd.runtime.os.geteuid', return_value=uid + 1):
            self.assertEqual(self.raw_request(None),
                             {'error': 'Local command refused'})
        self.assertFalse(local_request(self.directory, {'command': 'status'})['pairing'])

    def test_credential_lookup_failure_refuses_command_and_listener_recovers(self):
        with patch('beamerd.runtime._control_peer_uid', side_effect=OSError('credential lookup failed')):
            self.assertEqual(self.raw_request(None),
                             {'error': 'Local command refused'})
        self.assertFalse(local_request(self.directory, {'command': 'status'})['pairing'])

    def test_native_credential_lookup_rejects_closed_socket(self):
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.close()
        with self.assertRaises(OSError):
            _control_peer_uid(connection)

    def test_request_size_boundary_and_idle_client_do_not_stop_listener(self):
        payload = b'{"command":"status"}'
        self.assertEqual(self.raw_request(payload + b' ' * (4095 - len(payload)) + b'\n')['capability'], 'server_v2')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            client.connect(str(self.runtime.control_path))
            with client.makefile('rb') as reply:
                self.assertEqual(json.loads(reply.readline()), {'error': 'Local command refused'})
        self.assertEqual(local_request(self.directory, {'command': 'status'})['capability'], 'server_v2')

    def test_socket_is_private_and_removed_when_runtime_closes(self):
        info = self.runtime.control_path.lstat()
        self.assertTrue(stat.S_ISSOCK(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.runtime.close()
        self.assertFalse(self.runtime.control_path.exists())
        self.assertFalse(self.runtime.control_thread.is_alive())
        with self.assertRaises(OSError):
            local_request(self.directory, {'command': 'status'})


@unittest.skipUnless(sys.platform == 'win32', 'Windows has no Unix peer account credentials')
class WindowsControlSocketTests(unittest.TestCase):
    def test_local_client_explicitly_refuses_unsupported_windows_host(self):
        with self.assertRaises(ActionError):
            local_request('unused', {'command': 'status'})

    def test_service_cli_explicitly_refuses_unsupported_windows_host(self):
        from beamerd.__main__ import main

        error = io.StringIO()
        with redirect_stderr(error):
            self.assertEqual(main(['--state', 'unused', 'serve', '--config', 'unused']), 1)
        self.assertIn('service package targets Linux', error.getvalue())

    def test_local_client_cli_refuses_without_reading_state(self):
        from beamerd.__main__ import main

        error = io.StringIO()
        with redirect_stderr(error):
            self.assertEqual(main(['--state', 'unused', 'status']), 1)
        self.assertIn('Unix account credentials', error.getvalue())

    def test_missing_account_credentials_refuse_connections_before_reading(self):
        # Windows Python may also lack AF_UNIX; exercise credential refusal on private loopback.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(0.1)
            runtime = ServerRuntime.__new__(ServerRuntime)
            runtime.control = listener
            runtime.stop_event = threading.Event()
            runtime.control_request = lambda _: self.fail('Unauthenticated command reached the dispatcher')
            worker = threading.Thread(target=runtime._control_loop)
            worker.start()
            try:
                with socket.create_connection(listener.getsockname(), timeout=3) as client:
                    with client.makefile('rb') as reply:
                        self.assertEqual(json.loads(reply.readline()), {'error': 'Local command refused'})
            finally:
                runtime.stop_event.set()
                waiting.ended(worker)
                self.assertFalse(worker.is_alive())
