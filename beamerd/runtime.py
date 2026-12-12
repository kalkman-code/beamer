import copy
import json
import os
from pathlib import Path
import socket
import stat
import struct
import sys
import threading

from core import pairing, protocol
from core.receiver import LinkResponder, PeerBook
from core.server_actions import ActionError, ActionRegistry, ServerEndpoint, _read_private


def _control_peer_uid(connection):
    if hasattr(connection, 'getpeereid'):
        return connection.getpeereid()[0]
    if sys.platform == 'darwin':
        import ctypes

        # CPython does not expose macOS getpeereid on socket objects.
        getpeereid = ctypes.CDLL(None, use_errno=True).getpeereid
        getpeereid.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        getpeereid.restype = ctypes.c_int
        uid, gid = ctypes.c_uint(), ctypes.c_uint()
        if getpeereid(connection.fileno(), ctypes.byref(uid), ctypes.byref(gid)) != 0:
            raise OSError(ctypes.get_errno(), 'Local peer credentials unavailable')
        return uid.value
    if hasattr(socket, 'SO_PEERCRED'):
        return struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
    raise ActionError('Local peer credentials unavailable')


class ServerState:
    def __init__(self, directory):
        self.directory = Path(directory)
        info = self.directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077):
            raise ActionError('Server state directory must be private and owned by this account')
        self.path = self.directory / 'state.json'
        self.lock = threading.RLock()
        self.data = json.loads(_read_private(self.path).decode('utf-8'))
        if (set(self.data) != {'id', 'name', 'peers'} or protocol.read_id(self.data['id']) is None
                or type(self.data['name']) is not str or not 1 <= len(self.data['name']) <= 64
                or any(ord(c) < 32 for c in self.data['name'])
                or type(self.data['peers']) is not list or len(self.data['peers']) > pairing.MAX_PEERS):
            raise ActionError('Invalid server state')
        for entry in self.data['peers']:
            if (type(entry) is not dict or entry.get('platform') not in ('ios', 'android')
                    or entry.get('port') != 0 or protocol.read_id(entry.get('id')) is None
                    or type(entry.get('token')) is not str):
                raise ActionError('Invalid server pairing')
            protocol.key_id(entry['token'])
            pairing._server_key(entry.get('server_key'))

    @classmethod
    def initialise(cls, directory, name):
        if type(name) is not str or not 1 <= len(name) <= 64 or any(ord(c) < 32 for c in name):
            raise ActionError('Invalid server name')
        directory = Path(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        descriptor = os.open(directory / 'state.json', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'w') as target:
            json.dump(dict(id=protocol.id_text(os.urandom(16)), name=name, peers=[]), target)
            target.flush()
            os.fsync(target.fileno())
        cls._sync_directory(directory)
        return cls(directory)

    @staticmethod
    def _sync_directory(directory):
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def load(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def recover_pending(self):
        with self.lock:
            pending = self.directory / 'state.pending'
            try:
                info = pending.lstat()
            except FileNotFoundError:
                return
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_size > 262144):
                raise ActionError('Unsafe pending server state')
            pending.unlink()
            self._sync_directory(self.directory)

    def save(self, data):
        with self.lock:
            pending = self.directory / 'state.pending'
            fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, 'w') as target:
                    json.dump(data, target, sort_keys=True, separators=(',', ':'))
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(pending, self.path)
                self._sync_directory(self.directory)
            finally:
                if pending.exists():
                    pending.unlink()
            self.data = copy.deepcopy(data)

    def store(self, entry, replaced):
        if entry.get('platform') not in ('ios', 'android') or entry.get('port') != 0:
            raise ActionError('Only server-profile phones may pair')
        pairing._server_key(entry.get('server_key'))
        with self.lock:
            data = self.load()
            data['peers'] = [peer for peer in data['peers'] if peer != replaced]
            if any(peer['id'] == entry['id'] for peer in data['peers']):
                raise ActionError('Peer already enrolled')
            data['peers'].append(dict(entry, allow_drive=False, send=False))
            self.save(data)


class RefusingAdapter:
    """No lazy desktop imports, including cleanup after malformed input."""
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class ServerRuntime:
    def __init__(self, state_directory, config, *, bind='127.0.0.1', port=24830, pair_port=24831):
        self.state = ServerState(state_directory)
        self.config = Path(config)
        self.endpoint = ServerEndpoint(ActionRegistry.load(config),
            self.state.directory / 'execution.sqlite', self.state.data['id'])
        try:
            self.state.recover_pending()
        except Exception:
            self.endpoint.close()
            raise
        self.book = PeerBook(self.state.load, self.state.save, self.state.lock)
        self.bind, self.port, self.pair_port = bind, port, pair_port
        self.stop_event = threading.Event()
        self.responder = self.pairing = self.control = self.control_thread = None
        self.closed = False
        self.control_path_bound = False
        self.control_path = self.state.directory / 'control.sock'

    def identity(self):
        data = self.state.load()
        return dict(id=protocol.read_id(data['id']), name=data['name'], platform='linux',
            app='beamerd-1.6', caps=['server_v2'], accepts=False)

    def start(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((self.bind, self.port))
            self.port = listener.getsockname()[1]
            adapter = RefusingAdapter()
            self.responder = LinkResponder(self.book, self.identity, status_callback=lambda *_: None,
                injector=adapter, desktop=adapter, clipboard=adapter, listener=listener,
                server_endpoint=self.endpoint, media_keys_allowed=lambda: False,
                media_keys_send_allowed=lambda: False)
            self.pairing = pairing.PairingService(self.state.data['name'], protocol.read_id(self.state.data['id']),
                'linux', lambda: self.port, self.book.peers, self.state.store,
                on_paired=lambda _: self.responder.peers_changed(),
                bind_port=0, tcp_port=self.pair_port, announce_to=('127.0.0.1', 0),
                pairing_version=4, tcp_bind=self.bind)
            self.control = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            # The journal lease proves no live instance owns an old control socket.
            if self.control_path.exists():
                if not stat.S_ISSOCK(self.control_path.lstat().st_mode):
                    raise ActionError('Unexpected control path')
                self.control_path.unlink()
            self.control.bind(str(self.control_path))
            self.control_path_bound = True
            self.control_path.chmod(0o600)
            self.control.listen(4)
            self.control.settimeout(0.1)
            self.responder.start(self.port)
            self.control_thread = threading.Thread(target=self._control_loop, name='beamerd-control', daemon=False)
            self.control_thread.start()
        except Exception:
            listener.close()
            self.close()
            raise

    def control_request(self, request):
        if type(request) is not dict or type(request.get('command')) is not str:
            raise ActionError('Invalid local command')
        command = request['command']
        if command == 'status' and set(request) == {'command'}:
            return dict(id=self.state.data['id'], name=self.state.data['name'], port=self.port,
                pairing=self.pairing.code is not None, capability='server_v2')
        if command == 'peers' and set(request) == {'command'}:
            return {'peers': [dict(id=peer['id'], name=peer['name'],
                key_id=protocol.id_text(protocol.key_id(peer['token'])), in_use=peer.get('in_use', True))
                for peer in self.book.peers()]}
        if command == 'revoke' and set(request) == {'command', 'peer'}:
            with self.state.lock:
                data = self.state.load()
                before = len(data['peers'])
                data['peers'] = [peer for peer in data['peers'] if peer['id'] != request['peer']]
                if len(data['peers']) == before:
                    raise ActionError('Unknown server pairing')
                self.state.save(data)
            self.responder.peers_changed()
            return {'revoked': True}
        if command == 'reload' and set(request) == {'command'}:
            registry = ActionRegistry.load(self.config)
            self.endpoint.reload(registry)
            return {'reloaded': True}
        if command == 'pair' and set(request) == {'command', 'address'}:
            address = request['address']
            if type(address) is not str:
                raise ActionError('Invalid pairing address')
            socket.inet_pton(socket.AF_INET, address)
            code = self.pairing.begin_pairing()
            if self.pairing.tcp_error is not None:
                self.pairing.cancel_pairing()
                raise ActionError('Pairing listener unavailable')
            return dict(code=code, qr=self.pairing.qr_text(address), seconds=self.pairing.seconds_left)
        if command == 'cancel-pairing' and set(request) == {'command'}:
            self.pairing.cancel_pairing()
            return {'cancelled': True}
        raise ActionError('Unknown local command')

    def _control_loop(self):
        while not self.stop_event.is_set():
            try:
                connection, _ = self.control.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with connection:
                connection.settimeout(1)
                try:
                    uid = _control_peer_uid(connection)
                    if uid != os.geteuid():
                        raise ActionError('Wrong service account')
                    raw = bytearray()
                    while b'\n' not in raw and len(raw) <= 4096:
                        chunk = connection.recv(4097 - len(raw))
                        if not chunk:
                            break
                        raw.extend(chunk)
                    if len(raw) > 4096 or not raw.endswith(b'\n'):
                        raise ActionError('Invalid local request')
                    reply = self.control_request(json.loads(raw, object_pairs_hook=pairing._unique_keys))
                except (ValueError, OSError, ActionError, pairing.PairingError):
                    reply = {'error': 'Local command refused'}
                try:
                    connection.sendall(json.dumps(reply, separators=(',', ':')).encode() + b'\n')
                except OSError:
                    pass

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.stop_event.set()
        if self.control:
            self.control.close()
        if self.control_thread and self.control_thread is not threading.current_thread():
            self.control_thread.join(2)
        if self.pairing:
            self.pairing.stop()
        if self.responder:
            self.responder.stop()
        try:
            if self.control_path_bound:
                if self.control_path.exists():
                    if not stat.S_ISSOCK(self.control_path.lstat().st_mode):
                        raise ActionError('Unexpected control path during shutdown')
                    self.control_path.unlink()
        finally:
            self.control_path_bound = False
            self.endpoint.close()


def local_request(directory, request):
    if not hasattr(socket, 'AF_UNIX') or not hasattr(os, 'geteuid'):
        raise ActionError('Local control sockets require Unix account credentials')
    state = ServerState(directory)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(3)
        connection.connect(str(state.directory / 'control.sock'))
        connection.sendall(json.dumps(request, separators=(',', ':')).encode() + b'\n')
        raw = bytearray()
        while b'\n' not in raw and len(raw) <= 16384:
            chunk = connection.recv(16385 - len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        if len(raw) > 16384 or not raw.endswith(b'\n'):
            raise ActionError('Invalid local response')
        return json.loads(raw)
