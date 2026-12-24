"""Restricted input lifecycle over the same paired transports as Full Beamer."""

import copy
import threading

from . import node_mode, node_storage, protocol, receiver
from .session_front import SessionFront


class GuardedInjector:
    def __init__(self, runtime, injector):
        self._runtime, self._injector = runtime, injector

    def __getattr__(self, name):
        target = getattr(self._injector, name)
        if not name.startswith('inject_') or not callable(target):
            return target

        def inject(*args, **kwargs):
            if self._runtime.input_ready():
                return target(*args, **kwargs)
            self._injector.release_all()
            return None

        return inject


class GuardedDesktop:
    def __init__(self, runtime, desktop):
        self._runtime, self._desktop = runtime, desktop

    def __getattr__(self, name):
        target = getattr(self._desktop, name)
        if name not in ('set_cursor_position', 'set_cursor_position_with_callback'):
            return target

        def place(*args, **kwargs):
            if self._runtime.input_ready():
                if name == 'set_cursor_position_with_callback':
                    current = kwargs.get('place_if_current')

                    def guarded(place):
                        if not self._runtime.input_ready():
                            return None
                        return current(place) if current is not None else place()

                    kwargs['place_if_current'] = guarded
                return target(*args, **kwargs)
            return None

        return place


class _Book(receiver.PeerBook):
    def __init__(self, runtime, *, management=False):
        self.runtime = runtime
        super().__init__(lambda: runtime.settings(management=management), runtime.save_transport_facts, runtime.session.lock)
        self.node_session = runtime.session

    def group_input_allowed(self, peer):
        return self.runtime.input_ready() and super().group_input_allowed(peer)

    def group_payload_allowed(self, peer, message, *, outgoing=False):
        kind = message.get('type') if isinstance(message, dict) else None
        if (kind not in ('node_mode', protocol.MSG_PING, protocol.MSG_ACK, 'bye')
                and not self.release_payload_allowed(peer, message, outgoing=outgoing)
                and not self.runtime.input_ready()):
            return False
        return super().group_payload_allowed(peer, message, outgoing=outgoing)


class Runtime:
    def __init__(self, session, backend_factory, *, session_front=None):
        self.session = session
        self.session_front = session_front or SessionFront()
        self._backend_factory = backend_factory
        self.backend = None
        self._signature = None
        self._closed = False
        self._lock = threading.RLock()
        self.book = _Book(self)
        self.transport_book = _Book(self, management=True)
        original_release = session._release

        def release():
            self.release()
            original_release()

        session._release = release
        session.input_runtime = self

    def input_ready(self):
        if self._closed or self.backend is None or not self.session_front():
            return False
        try:
            settings = self.session._read()
            record = node_mode.load_record(settings)
            return (record['role'] == 'node' and record['status'] == 'active'
                    and not record['paused'] and 'input' in record['policy']['permissions']
                    and node_mode.runtime_status(settings, supported=self.session.supported,
                        permissions=self.session._permissions(), displays=self.session._displays(),
                        connected=self.session.link_ready(record['parent_id']))['can_arm'])
        except (OSError, ValueError, TypeError, AttributeError):
            return False

    def settings(self, *, management=False):
        with self.session.lock:
            saved = copy.deepcopy(self.session._read())
        record = node_mode.load_record(saved)
        if record['role'] != 'node':
            raise node_mode.PolicyRejected('The Node input services have no active membership')
        targets = {target['peer'] for target in record['policy']['targets']}
        peers = []
        for item in saved.get('peers', []):
            if item.get('id') not in targets | {record['parent_id']}:
                continue
            peer = copy.deepcopy(item)
            # The parent link stays up for acknowledgements while input is paused.
            peer['send'] = (item.get('send') is True and item.get('id') in targets
                            or management and item.get('id') == record['parent_id'])
            peers.append(peer)
        saved['peers'] = peers
        saved.update(same_on_both=False, same_groups=[], design_follow_peer='', virtual_desktops=[],
            key_routes={}, key_route_sources={}, independent_sources=False,
            keyboard_source='', pointer_source='', beam_capture_enabled=False,
            headless_viewer_enabled=False, headless_session={}, portal_peek_enabled=False,
            files_receive=False, files_auto_accept=False)
        if not self.input_ready():
            saved['zones'] = []
            saved['shortcut'] = False
        return saved

    def identity(self, platform, app='1.6.1'):
        saved = self.settings()
        return dict(id=protocol.read_id(saved['machine_id']), name=(saved.get('name') or 'Beamer Node')[:48],
            platform=platform, app=app, port=saved.get('port', protocol.DEFAULT_PORT),
            caps=[node_mode.CAPABILITY, 'ping_rtt', 'text', 'gestures', 'media_keys', 'displays',
                  'clipboard', 'clipboard_image', 'clipboard_v2'])

    def save_transport_facts(self, proposed):
        """Discovery can update endpoints, never pairing grants or managed preferences."""
        def apply(current):
            updates = {peer.get('id'): peer for peer in proposed.get('peers', [])}
            for peer in current.get('peers', []):
                offered = updates.get(peer.get('id'), {})
                for key in ('host', 'port', 'name', 'platform', 'hw', 'paired_with'):
                    if key in offered:
                        peer[key] = copy.deepcopy(offered[key])
            return current
        # PeerBook calls save while holding the store lock. Engine refresh takes its own
        # lock first, so refreshing here would invert locks with the shell timer.
        with self.session.lock:
            writer = getattr(self.session, '_writer', None)
            return (writer(apply) if writer is not None
                    else node_storage.transaction(self.session.path, apply))

    def start(self):
        self.refresh()
        return self

    def refresh(self):
        with self._lock:
            if self._closed:
                return
            if not self.session_front():
                if self.backend is not None:
                    self.backend.release()
                    self.backend.server.session_left()
                    self.backend.close()
                    self.backend = None
                self._signature = None
                return
            try:
                settings = self.settings()
                ready = self.input_ready()
                signature = (settings, ready, tuple(self.session._permissions()), tuple(self.session._displays()))
            except (OSError, ValueError, TypeError):
                self.release()
                if self.backend is not None:
                    self.backend.close()
                    self.backend = None
                self._signature = None
                return
            if self.backend is None:
                self.backend = self._backend_factory(self)
                try:
                    self.backend.start(settings, ready)
                except Exception:
                    self.backend.close()
                    self.backend = None
                    self._signature = None
                    raise
            elif signature != self._signature:
                self.release()
                self.backend.update(settings, ready)
            self._signature = copy.deepcopy(signature)

    def release(self):
        if self.backend is not None:
            self.backend.release()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self.backend is not None:
                self.backend.release()
                self.backend.close()
                self.backend = None
