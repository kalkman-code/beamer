"""The local-instance listener sleeps until a request or explicit shutdown wake."""

import importlib.util
import json
from pathlib import Path
import selectors
import socket
import socketserver
import tempfile
import threading
import time
import unittest
from unittest import mock
from core.tests import waiting


# mac_app/instance_signal.py is the Mac app's AF_UNIX listener and subclasses this class at
# import; Windows Python has no Unix stream server, and the Windows app never loads the module.
# The skip sits on the class, not the module: a module-level SkipTest stops a by-name load
# (the Windows build's per-module loop) with exit 1 instead of reporting a skip.
_UNIX_SERVER = hasattr(socketserver, 'ThreadingUnixStreamServer')
if _UNIX_SERVER:
    _PATH = Path(__file__).resolve().parents[2] / 'mac_app' / 'instance_signal.py'
    _SPEC = importlib.util.spec_from_file_location('idle_instance_signal', _PATH)
    instance_signal = importlib.util.module_from_spec(_SPEC)
    _SPEC.loader.exec_module(instance_signal)


@unittest.skipUnless(_UNIX_SERVER, 'mac_app instance signal needs socketserver.ThreadingUnixStreamServer')
class InstanceSignalIdleTests(unittest.TestCase):
    def setUp(self):
        # AF_UNIX paths are limited to 104 bytes on macOS.
        self.folder = tempfile.TemporaryDirectory(prefix='.bi-', dir=Path.cwd())
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name).relative_to(Path.cwd()) / 's'
        self.selecting = threading.Event()
        self.timeouts = []
        owner = self

        class ObservedSelector(selectors.SelectSelector):
            def select(self, timeout=None):
                owner.timeouts.append(timeout)
                owner.selecting.set()
                return super().select(timeout)

        self.enterContext(mock.patch.object(socketserver, '_ServerSelector', ObservedSelector))
        self.enterContext(mock.patch.object(selectors, 'DefaultSelector', ObservedSelector))

    def start_server(self, callback=None):
        activated = threading.Event()
        server = instance_signal.InstanceSignalServer(self.path, activated.set, callback)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        self.addCleanup(server.close)
        self.assertTrue(waiting.happened(self.selecting), 'instance listener did not start')
        return server, thread, activated

    def test_idle_listener_has_zero_timed_select_wakeups(self):
        server, thread, _activated = self.start_server()
        self.assertEqual(self.timeouts, [None], 'idle select must have no polling deadline')
        server.close()
        waiting.ended(thread)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.path.exists())

    def test_request_wakes_idle_listener_without_changing_activation(self):
        _server, _thread, activated = self.start_server()
        self.assertTrue(instance_signal.request_running_instance(self.path, timeout=waiting.HANG_SECONDS))
        self.assertTrue(waiting.happened(activated), 'activation request did not wake idle listener')

    def test_shell_request_response_and_socket_permissions_stay_unchanged(self):
        requests = []

        def handle(request):
            requests.append(request)
            return {'ok': True, 'peers': []}

        _server, _thread, activated = self.start_server(handle)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(waiting.HANG_SECONDS)
            client.connect(str(self.path))
            client.sendall(b'{"version":1,"op":"peers"}\n')
            with client.makefile('rb') as stream:
                self.assertEqual(json.loads(stream.readline()), {'ok': True, 'peers': []})
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]['op'], 'peers')
        self.assertFalse(activated.is_set())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_shutdown_wakes_idle_listener_and_close_is_idempotent(self):
        server, thread, activated = self.start_server()
        server.shutdown()
        waiting.ended(thread)
        self.assertFalse(thread.is_alive(), 'shutdown did not wake idle select')
        self.assertFalse(activated.is_set(), 'shutdown must not look like a second launch')
        server.close()
        server.close()
        self.assertFalse(self.path.exists())

    def test_close_before_worker_starts_does_not_wait_for_that_worker(self):
        server = instance_signal.InstanceSignalServer(self.path, lambda: None)
        closed = threading.Event()
        closer = threading.Thread(target=lambda: (server.close(), closed.set()), daemon=True)
        closer.start()
        # Start the worker in cleanup too: this releases the old implementation's
        # shutdown wait even when the regression assertion fails.
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        try:
            self.assertTrue(waiting.happened(closed), 'close before serve_forever deadlocked')
        finally:
            worker.start()
            waiting.ended(worker)
            closer.join(waiting.HANG_SECONDS)
        self.assertFalse(closer.is_alive())
        self.assertFalse(worker.is_alive())
        self.assertFalse(self.path.exists())

    def test_concurrent_requests_keep_the_eight_handler_bound(self):
        server, _thread, _activated = self.start_server()
        entered = threading.Condition()
        release = threading.Event()
        active = []

        def activate():
            with entered:
                active.append(True)
                entered.notify_all()
            release.wait()

        server.activate = activate
        clients = []
        try:
            deadline = time.monotonic() + waiting.HANG_SECONDS
            for expected in range(1, 9):
                client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                clients.append(client)
                client.settimeout(waiting.HANG_SECONDS)
                client.connect(str(self.path))
                client.sendall(b'activate\n')
                # Exercise the handler bound without overflowing the smaller kernel backlog.
                with entered:
                    self.assertTrue(entered.wait_for(lambda: len(active) == expected,
                                    timeout=max(0, deadline - time.monotonic())),
                                    'eight handlers did not enter')
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as ninth:
                ninth.settimeout(1)
                ninth.connect(str(self.path))
                try:
                    self.assertEqual(ninth.recv(1), b'', 'ninth request was not rejected')
                except ConnectionResetError:
                    pass
            self.assertEqual(len(active), 8)
        finally:
            release.set()
            for client in clients:
                client.close()


if __name__ == '__main__':
    unittest.main()
