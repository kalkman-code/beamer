"""Validate the local Node mode record and proposed parent policy revisions."""

from __future__ import annotations

import base64
import binascii
import copy
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time

from . import protocol
from .i18n import N_
from .session_front import SessionFront


FULL_RECORD = {"schema": 1, "role": "full"}
_NODE_FIELDS = frozenset(("schema", "role", "parent_id", "generation", "revision",
                          "consent", "paused", "policy"))


STARTUP_READ_DELAYS = (0.05, 0.1, 0.25, 0.5, 1.0)


class RecoveryRequired(ValueError):
    """The saved role is not safe to load as either runtime."""


class PolicyRejected(ValueError):
    """An incoming policy does not belong to the active local membership."""


def _machine_id(value):
    if not isinstance(value, str) or len(value) != 22:
        return False
    try:
        raw = base64.urlsafe_b64decode(value + "==")
    except (binascii.Error, ValueError):
        return False
    return len(raw) == 16 and any(raw) and base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") == value


def _policy(value, supported):
    if (not isinstance(supported, (list, tuple, set, frozenset))
            or any(not isinstance(name, str) or not name for name in supported)):
        raise ValueError("The supported capabilities are invalid")
    if not isinstance(value, dict) or set(value) != {"capabilities"}:
        raise ValueError("The parent policy is incomplete")
    capabilities = value["capabilities"]
    if (not isinstance(capabilities, list)
            or any(not isinstance(name, str) or not name for name in capabilities)
            or len(capabilities) != len(set(capabilities))):
        raise ValueError("The parent policy capabilities are invalid")
    if not set(capabilities) <= set(supported):
        raise ValueError("The parent policy requests an unsupported capability")
    return {"capabilities": sorted(capabilities)}


def load_record(settings, supported=()):
    """Load the runtime role; legacy settings remain Full, malformed Node data requires recovery."""
    if not isinstance(settings, dict):
        raise RecoveryRequired("The settings document is invalid")
    if "node_mode" not in settings:
        return copy.deepcopy(FULL_RECORD)
    record = settings["node_mode"]
    if record == FULL_RECORD and type(record.get("schema")) is int:
        return copy.deepcopy(FULL_RECORD)
    if not isinstance(record, dict) or set(record) != _NODE_FIELDS:
        raise RecoveryRequired("The saved Node mode record is incomplete")
    if (type(record.get("schema")) is not int or record["schema"] != 1
            or record.get("role") != "node"
            or not _machine_id(record.get("parent_id"))
            or type(record.get("generation")) is not int or record["generation"] < 1
            or type(record.get("revision")) is not int or record["revision"] < 0
            or type(record.get("consent")) is not bool or not record["consent"]
            or type(record.get("paused")) is not bool):
        raise RecoveryRequired("The saved Node mode record cannot be trusted")
    try:
        result = copy.deepcopy(record)
        result["policy"] = _policy(record.get("policy"), supported)
        if result["paused"]:
            result["policy"]["capabilities"] = []
    except (TypeError, ValueError) as exc:
        raise RecoveryRequired("The saved Node mode policy is invalid") from exc
    return result


def accept_policy(record, envelope, supported):
    """Return a staged record only for a newer policy from the locally approved parent."""
    try:
        current = load_record({"node_mode": record}, supported)
    except RecoveryRequired as exc:
        raise PolicyRejected("The local Node mode record requires recovery") from exc
    if current["paused"] or not current["consent"]:
        raise PolicyRejected("Node mode is paused locally")
    if not isinstance(envelope, dict) or set(envelope) != {
            "parent_id", "generation", "revision", "policy"}:
        raise PolicyRejected("The parent policy envelope is incomplete")
    if (envelope.get("parent_id") != current["parent_id"]
            or type(envelope.get("generation")) is not int
            or envelope["generation"] != current["generation"]
            or type(envelope.get("revision")) is not int
            or envelope["revision"] <= current["revision"]):
        raise PolicyRejected("The parent policy is stale or belongs to another membership")
    try:
        policy = _policy(envelope.get("policy"), supported)
    except (TypeError, ValueError) as exc:
        raise PolicyRejected(str(exc)) from exc
    current["revision"] = envelope["revision"]
    current["policy"] = policy
    return current


MESSAGE = 'node_mode_v1'
STATE = 'node_state_v1'
SUPPORTED = frozenset(('input', 'clipboard'))
LOCAL_DEFAULTS = {'pointer_speed': 1.0, 'scroll_speed': 1.0, 'reverse_scroll': False}
PREFERENCES = 'node_preferences_v1'


def _check_preferences(values):
    for key, value in values.items():
        if key == 'reverse_scroll':
            valid = type(value) is bool
        else:
            valid = type(value) in (int, float) and math.isfinite(value) and 0.25 <= value <= 4.0
        if not valid:
            raise ValueError('The local pointer or scroll preference is invalid')
    return values


def parent_preferences(settings):
    """The parent's own pointer and scroll values, which its Node follows while Node mode is on."""
    values = {}
    for key, default in LOCAL_DEFAULTS.items():
        value = settings.get(key, default)
        if key == 'reverse_scroll':
            values[key] = value if type(value) is bool else default
        else:
            # A Full parent may hold a speed outside the receiver's range; the receiver clamps it the same way.
            number = float(value) if type(value) in (int, float) and math.isfinite(value) else default
            values[key] = min(4.0, max(0.25, number))
    return {PREFERENCES: values}


def _node_policy(value):
    policy = _policy(value, SUPPORTED)
    if 'clipboard' in policy['capabilities'] and 'input' not in policy['capabilities']:
        raise ValueError('Clipboard transfer requires the parent\'s input ownership')
    return policy


def _read(path):
    path = Path(path)
    try:
        with path.open('r', encoding='utf-8') as stream:
            raw = stream.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise RecoveryRequired('The settings document is too large')
        settings = json.loads(raw)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, ValueError) as exc:
        raise RecoveryRequired('The saved runtime role cannot be read safely') from exc
    if not isinstance(settings, dict):
        raise RecoveryRequired('The settings document is invalid')
    record = settings.get('node_mode')
    if isinstance(record, dict) and set(record) == _NODE_FIELDS:
        from . import node_storage
        if (node_storage.authority_path(path).exists()
                or node_storage._recovery_path(path).exists()):
            raise RecoveryRequired('Managed Node authority requires local recovery')
    return settings


def _parent(settings, parent_id):
    peers = settings.get('peers')
    if not isinstance(peers, list):
        return None
    return next((peer for peer in peers
                 if isinstance(peer, dict) and peer.get('id') == parent_id
                 and peer.get('platform') in ('macos', 'windows', 'linux')
                 and type(peer.get('port')) is int and 1 <= peer['port'] <= 65535
                 and protocol.linkable(peer) and peer.get('in_use', True)), None)


def preflight(path):
    """Inspect role before Full constructors, migration, services or permission prompts."""
    return _role(_read(path))


def _read_when_free(path):
    for delay in STARTUP_READ_DELAYS:
        try:
            return _read(path)
        except RecoveryRequired as exc:
            if not isinstance(exc.__cause__, OSError):
                raise
        time.sleep(delay)
    return _read(path)


def startup_role(path):
    """Select the receiver-only schema; managed and damaged records use managed recovery."""
    from . import node_storage
    if (node_storage.authority_path(path).exists()
            or node_storage._recovery_path(path).exists()):
        return copy.deepcopy(FULL_RECORD)
    try:
        settings = _read_when_free(path)
        record = settings.get('node_mode')
        if isinstance(record, dict) and set(record) == _NODE_FIELDS:
            return _role(settings)
    except RecoveryRequired:
        if node_storage.startup_role(path) != 'recovery':
            raise
    return copy.deepcopy(FULL_RECORD)


def _role(settings):
    record = load_record(settings, SUPPORTED)
    if record['role'] == 'node':
        try:
            _node_policy(settings['node_mode']['policy'])
        except ValueError as exc:
            raise RecoveryRequired(str(exc)) from exc
        if (not _machine_id(settings.get('machine_id'))
                or type(settings.get('port')) is not int
                or not 1 <= settings['port'] <= 65535
                or _parent(settings, record['parent_id']) is None):
            raise RecoveryRequired('Node mode requires its locally approved paired parent')
    return record


class NodeRuntime:
    """A receiver-only runtime; Full capture, sharing, pairing and navigation are never built."""

    def __init__(self, path, *, platform, app_version, server_factory=None, parts=None, session_front=None):
        from .receiver import LinkResponder, PeerBook
        self.path = Path(path)
        self.platform = platform
        self.app_version = app_version
        self.lock = threading.RLock()
        self.server = None
        self.session_front = session_front or SessionFront()
        self._session_away = False
        self.parts = parts
        self.server_factory = server_factory or LinkResponder
        self.detail = 'Not listening'
        self.parent_values = None
        self.book = PeerBook(self._book_settings, self._book_save, self.lock)
        self._cached_settings = _read(self.path)
        _role(self._cached_settings)

    def _write(self, settings):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix='.node-', suffix='.json', dir=self.path.parent)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                json.dump(settings, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            self._cached_settings = copy.deepcopy(settings)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _book_settings(self):
        settings = self._cached_settings
        record = load_record(settings, SUPPORTED)
        if record['role'] != 'node':
            return dict(settings, peers=[], zones=[])
        parent = _parent(settings, record['parent_id'])
        peers = [] if parent is None else [dict(parent, send=False,
                 allow_drive='input' in record['policy']['capabilities'])]
        # This validated receiver has its own parent/capability gate. Its older wire
        # schema must not be interpreted as damaged managed-Node authority.
        return dict(settings, node_mode=copy.deepcopy(FULL_RECORD), peers=peers, zones=[])

    def _book_save(self, changed):
        with self.lock:
            settings = _read(self.path)
            parent = load_record(settings, SUPPORTED).get('parent_id')
            updates = {peer.get('id'): peer for peer in changed.get('peers', ())}
            for peer in settings.get('peers', ()):
                update = updates.get(peer.get('id'))
                if peer.get('id') == parent and update:
                    for key in ('host', 'port', 'name', 'hw', 'paired_with', 'linked'):
                        if key in update:
                            peer[key] = update[key]
            self._write(settings)

    def state(self):
        with self.lock:
            return _role(self._cached_settings)

    def parent_name(self):
        settings = self._cached_settings
        parent = _parent(settings, self.state().get('parent_id'))
        return (parent or {}).get('name') or 'Approved parent'

    def enrol(self, parent_id, *, consent=False):
        with self.lock:
            settings = _read(self.path)
            if consent is not True or _parent(settings, parent_id) is None:
                raise ValueError('Choose a paired desktop and approve its control locally')
            if load_record(settings, SUPPORTED)['role'] != 'full':
                raise ValueError('Leave the current Node membership before choosing a new parent')
            if not _machine_id(settings.get('machine_id')):
                raise ValueError('Pair this computer before using Node mode')
            generation = max(time.time_ns(), int(settings.get('node_generation', 0)) + 1)
            settings['node_generation'] = generation
            settings['node_mode'] = {'schema': 1, 'role': 'node', 'parent_id': parent_id,
                    'generation': generation, 'revision': 0, 'consent': True, 'paused': False,
                    'policy': {'capabilities': []}}
            preflight_record = load_record(settings, SUPPORTED)
            self._write(settings)
            return preflight_record

    def local_settings(self):
        settings = self._cached_settings
        return {key: settings.get(key, default) for key, default in LOCAL_DEFAULTS.items()}

    def set_local(self, **changes):
        if not changes or set(changes) - set(LOCAL_DEFAULTS):
            raise ValueError('Only this computer\'s pointer and scroll preferences are local')
        _check_preferences(changes)
        with self.lock:
            settings = _read(self.path)
            settings.update(changes)
            self._write(settings)
        self.refresh()

    def pause(self, paused):
        if type(paused) is not bool:
            raise ValueError('Pause must be on or off')
        with self.lock:
            settings = _read(self.path)
            preflight(self.path)
            settings['node_mode']['paused'] = paused
            self._write(settings)
        self.refresh()

    def leave(self):
        self.stop()
        with self.lock:
            settings = _read(self.path)
            settings.pop('node_mode', None)
            self._write(settings)

    def receive(self, peer, data):
        """Called only by LinkResponder after its paired, encrypted peer authentication."""
        peer = protocol.peer_id_text(peer)
        if isinstance(data, dict) and set(data) == {PREFERENCES}:
            return self._follow(peer, data[PREFERENCES])
        if not isinstance(data, dict) or set(data) != {MESSAGE}:
            return False
        with self.lock:
            settings = _read(self.path)
            record = preflight(self.path)
            if record['role'] != 'node' or peer != record['parent_id']:
                return False
            try:
                settings['node_mode'] = accept_policy(settings['node_mode'], data[MESSAGE], SUPPORTED)
                _node_policy(settings['node_mode']['policy'])
            except (PolicyRejected, ValueError):
                return False
            self._write(settings)
        self.refresh()
        if self.server is not None:
            self.server.send(protocol.read_id(peer), protocol.settings_msg(self.announcement()))
        return True

    def _follow(self, peer, values):
        # Held in memory only: after a restart the Node waits for its parent again rather than
        # showing values the parent may since have changed.
        try:
            if not isinstance(values, dict) or set(values) != set(LOCAL_DEFAULTS):
                return False
            values = dict(_check_preferences(values))
            with self.lock:
                record = preflight(self.path)
                if record['role'] != 'node' or peer != record['parent_id']:
                    return False
                self.parent_values = values
        except ValueError:
            return False
        self.refresh()
        return True

    def announcement(self):
        settings = self._cached_settings
        self.state()
        return {STATE: copy.deepcopy(settings['node_mode'])}

    def identity(self):
        settings = self._cached_settings
        return {'id': protocol.read_id(settings['machine_id']), 'name': settings.get('name') or 'Node',
                'platform': self.platform, 'app': self.app_version, 'port': settings['port'],
                'caps': ['settings', MESSAGE, 'clipboard', 'clipboard_image', 'text']}

    def clipboard_settings(self):
        allowed = 'clipboard' in self.state().get('policy', {}).get('capabilities', ())
        return {'send_enabled': False, 'receive_enabled': allowed, 'excluded_apps': []}

    def refresh(self):
        try:
            settings = _read(self.path)
            state = _role(settings)
            self._cached_settings = settings
            if state['role'] != 'node':
                self.stop()
                return
        except RecoveryRequired:
            self.stop()
            self.detail = N_('Node membership needs local recovery')
            return
        if self._session_away and self.session_front():
            self._session_away = False
            self.start()
            return
        if self.server is None:
            return
        if not self.session_front():
            self._session_away = True
            self.server.session_left()
            self.stop()
            return
        from .receiver import InputScale
        values = self.parent_values or self.local_settings()
        self.server.input_scale = InputScale(values['pointer_speed'], values['scroll_speed'], values['reverse_scroll'])
        self.server.peers_changed()

    def start(self):
        if self.state()['role'] != 'node':
            raise RecoveryRequired('A Full computer cannot start the Node receiver')
        if self.server is not None:
            return
        if self.parts is None:
            raise ValueError('Node mode requires the platform receiver adapters')
        self.server = self.server_factory(self.book, self.identity,
                injector=self.parts.injector, desktop=self.parts.desktop, clipboard=self.parts.clipboard,
                unlock=self.parts.unlock, status_callback=lambda state, detail: setattr(self, 'detail', detail),
                clipboard_settings=self.clipboard_settings, settings_callback=self.receive,
                announce=lambda peer: [protocol.settings_msg(self.announcement())],
                media_keys_allowed=lambda: 'input' in self.state()['policy']['capabilities'],
                available=lambda: self.state()['role'] == 'node',
                session_front=self.session_front)
        self.refresh()
        self.server.start(self._cached_settings['port'])

    def stop(self):
        # A stopped receiver no longer hears its parent, so it waits again instead of showing old values.
        self.parent_values = None
        server, self.server = self.server, None
        if server is not None:
            server.stop()


class ParentState:
    def __init__(self, own_id):
        if not _machine_id(own_id):
            raise ValueError('The parent identity is invalid')
        self.own_id = own_id
        self.nodes = {}

    def receive(self, peer, data):
        if not isinstance(data, dict) or set(data) != {STATE}:
            return False
        peer = protocol.peer_id_text(peer)
        self.nodes.pop(peer, None)
        try:
            state = load_record({'node_mode': data[STATE]}, SUPPORTED)
            if state['role'] != 'node':
                return True
            _node_policy(data[STATE]['policy'])
        except (RecoveryRequired, ValueError):
            return True
        if state['parent_id'] == self.own_id:
            self.nodes[peer] = copy.deepcopy(data[STATE])
        return True

    def policy(self, peer, capabilities):
        state = self.nodes.get(protocol.peer_id_text(peer))
        if state is None:
            raise ValueError('This computer has not approved this parent in Node mode')
        policy = _node_policy({'capabilities': list(capabilities)})
        return {MESSAGE: {'parent_id': self.own_id, 'generation': state['generation'],
                         'revision': state['revision'] + 1, 'policy': policy}}


def launch_again(path, *, wait=True):
    """A local confirmed mode change launches only this app and the same settings path."""
    import os
    import subprocess
    import sys
    command = [sys.executable]
    environment = dict(os.environ)
    if getattr(sys, 'frozen', False):
        environment['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    if sys.platform == 'darwin' and getattr(sys, 'frozen', False):
        from Foundation import NSBundle
        command = [str(NSBundle.mainBundle().executablePath())]
    if not getattr(sys, 'frozen', False):
        command.append(str(Path(sys.argv[0]).resolve()))
    command.extend(['--config', str(Path(path).resolve())])
    if wait:
        command.append('--node-relaunch')
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, env=environment,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def wait_for_claim(claim, *, seconds=10):
    deadline = time.monotonic() + seconds
    while True:
        result = claim()
        if result is not None or time.monotonic() >= deadline:
            return result
        time.sleep(0.1)


def claim_instance():
    """Use the same session lease as Full without importing any Full shell or capture module."""
    import sys
    if sys.platform == 'darwin':
        import fcntl
        path = Path.home() / 'Library/Application Support/Beamer/Beamer.lock'
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open('a')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return None
        return handle.close
    if sys.platform == 'win32':
        import ctypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handles = []
        for name in ('Local\\Beamer.Receiver', 'Local\\Beamer.InputController'):
            handle = kernel.CreateMutexW(None, False, name)
            error = ctypes.get_last_error()
            if not handle or error == 183:
                if handle:
                    kernel.CloseHandle(handle)
                for held in handles:
                    kernel.CloseHandle(held)
                return None
            handles.append(handle)
        return lambda: [kernel.CloseHandle(handle) for handle in handles]
    from PySide6.QtCore import QLockFile
    lock = QLockFile(str(Path(tempfile.gettempdir()) / f'Beamer.Receiver.{os.getuid()}.lock'))
    lock.setStaleLockTime(0)
    return lock.unlock if lock.tryLock(0) else None
