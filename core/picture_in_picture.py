"""Consent-bound still-image screen viewing over an admitted encrypted link."""

import base64
from dataclasses import dataclass, field
import hashlib
import logging
import math
from pathlib import Path
import secrets
import threading
import time

from core import feature_flags, protocol
from core.portal_peek import Frame
from core.portal_wire import _jpeg_dimensions

CAPABILITY = 'screen_stills_v1'
SHARP_CAPABILITY = 'screen_stills_v2'
MESSAGE = 'screen_stills'
MAX_SHARP_BYTES = 2 * 1024 * 1024
MAX_EDGE = 4096
MAX_PIXELS = 4096 * 2160
SHARP_INTERVAL = 1 / 30
STATIC_INTERVAL = .1
SHARP_TIMEOUT = 5
MAX_BYTES = 256 * 1024
INTERVAL = .5
TIMEOUT = 1.5
PENDING_TIMEOUT = 30
LOGGER = logging.getLogger(__name__)

TERMINAL = frozenset(("declined", "busy", "unavailable", "stopped"))


def terminal_message(status):
    from core.i18n import tr

    if status == "declined":
        return tr("The other computer did not approve screen sharing.")
    if status == "busy":
        return tr("The other computer is busy with another screen view.")
    if status == "unavailable":
        return tr("The other computer could not capture its screen.")
    return tr("The screen stream ended or the connection was lost.")


def approval_store(settings_path):
    from core.group_store import GroupStore

    path = Path(settings_path)
    return GroupStore(path.with_name(path.name + ".screen-approvals.json"))


def _approval_key(peer, pairing):
    return hashlib.sha256(pairing + peer.encode("utf-8")).hexdigest() if isinstance(pairing, bytes) else ""


def paired_name(entry, peer):
    from core import protocol
    entry = entry if isinstance(entry, dict) else {}
    name = entry.get('label') or entry.get('name') or 'Paired computer'
    if not protocol.valid_name(name):
        name = 'Paired computer'
    identifier = protocol.id_text(peer) if isinstance(peer, bytes) else peer
    return f'{name} ({identifier})'


def offer_capabilities(caps):
    from core.protocol import offer_capability
    return offer_capability(offer_capability(caps, CAPABILITY), SHARP_CAPABILITY)


def wire_limit(own_caps, peer_caps):
    limit = MAX_SHARP_BYTES if SHARP_CAPABILITY in own_caps and SHARP_CAPABILITY in peer_caps else MAX_BYTES
    return 4 * ((limit + 2) // 3) + 1024


def jpeg_qualities(quality, *, sharp):
    return tuple(dict.fromkeys((quality, max(10, min(quality - 10, 50)), 20, 10))) if sharp else (quality,)


def valid_size(width, height):
    return (type(width) is int and type(height) is int
            and 0 < width <= MAX_EDGE and 0 < height <= MAX_EDGE
            and width * height <= MAX_PIXELS)


def fit_size(width, height, viewport):
    target_width, target_height = viewport
    scale = min(1, target_width / width, target_height / height,
                MAX_EDGE / max(width, height), math.sqrt(MAX_PIXELS / (width * height)))
    return max(1, int(width * scale)), max(1, int(height * scale))


def byte_limit(width, height):
    return min(MAX_SHARP_BYTES, max(64 * 1024, width * height // 3))


def frame_dimensions(encoded, *, sharp=False):
    if type(encoded) is not bytes or not 0 < len(encoded) <= (MAX_SHARP_BYTES if sharp else MAX_BYTES):
        return None
    try:
        size = _jpeg_dimensions(encoded)
        if size is None:
            return None
        width, height = size
        if sharp:
            return size if valid_size(width, height) and len(encoded) <= byte_limit(width, height) else None
        return size if 0 < min(size) <= 540 and max(size) <= 960 else None
    except (ValueError, IndexError):
        return None


def read(message):
    if not isinstance(message, dict) or message.get('type') != MESSAGE:
        return None
    request, action = message.get('request'), message.get('action')
    if (not isinstance(request, str) or len(request) != 32
            or any(c not in '0123456789abcdef' for c in request)):
        return None
    keys = {'type', 'action', 'request'}
    sharp = 'version' in message
    if sharp:
        if type(message['version']) is not int or message['version'] != 2:
            return None
        keys.add('version')
    if action in ('request', 'resize') and sharp:
        return message if set(message) == keys | {'width', 'height'} and valid_size(
            message['width'], message['height']) else None
    if action in ('request', 'stop') and not sharp:
        return message if set(message) == keys else None
    if action == 'status' and not sharp:
        return message if set(message) == keys | {'status'} and message['status'] in (
            'waiting', 'live', 'declined', 'busy', 'unavailable', 'stopped') else None
    if sharp:
        serial = message.get('serial')
        if type(serial) is not int or not 0 < serial < 2**32:
            return None
        keys.add('serial')
        if action == 'ack':
            return message if set(message) == keys else None
    if action != 'frame' or set(message) != keys | {'data', 'width', 'height'}:
        return None
    width, height, data = message['width'], message['height'], message['data']
    if not valid_size(width, height):
        return None
    limit = byte_limit(width, height) if sharp else MAX_BYTES
    if not isinstance(data, str) or not 0 < len(data) <= (limit + 2) // 3 * 4:
        return None
    try:
        encoded = base64.b64decode(data, validate=True)
    except (ValueError, TypeError):
        return None
    if frame_dimensions(encoded, sharp=sharp) != (width, height):
        return None
    return dict(message, frame=Frame(encoded, width, height, 'jpeg'))


@dataclass
class _Peer:
    key: object
    peer: str
    name: str
    send: object
    allow_capture: bool = True
    sharp_capable: bool = False
    setup_capable: bool = False
    pairing: str = ""
    viewport: tuple = ()
    serial: int = 0
    pending_since: float = 0
    pending_ack: bool = False
    quality: int = 82
    digest: bytes = b''
    unchanged: int = 0
    heartbeat: float = 0
    request: str = ''
    role: str = ''
    status: str = ''
    expires: float = 0
    sequence: int = 0
    last_capture: float = float('-inf')
    seen: dict = field(default_factory=dict)
    last_terminal: str = ''
    prompt_after: float = float('-inf')


class Service:
    def __init__(self, capture=None, on_state=None, *, clock=time.monotonic, approvals=None):
        self.capture, self.on_state = capture, on_state or (lambda *_: None)
        self._clock = clock
        self._approvals = approvals
        self._peers = {}
        self._lock = threading.RLock()
        self._worker = None
        self._closed = False
        self.consent_pending = threading.Event()
        self._consent_callback = None

    def set_consent_callback(self, callback):
        self._consent_callback = callback

    def attach(self, key, peer, name, caps, send, *, allow_capture=True, pairing=None):
        if CAPABILITY not in caps or not callable(send):
            return False
        with self._lock:
            if self._closed:
                return False
            scope = _approval_key(peer, pairing)
            self._peers[key] = _Peer(key, peer, name, send, allow_capture=allow_capture is True,
                                     setup_capable=protocol.SETUP_ONCE_CAPABILITY in caps,
                                     sharp_capable=SHARP_CAPABILITY in caps, pairing=scope)
        return True

    def detach(self, key):
        with self._lock:
            item = self._peers.pop(key, None)
            if item is not None:
                self._stop(item, notify=False)

    def _remembered(self, item, display=None):
        if self._approvals is None or not item.pairing:
            return None
        try:
            with self._approvals.lock:
                records = self._approvals.load()
                if isinstance(display, str) and display:
                    records[item.pairing] = display
                    self._approvals.save(records)
                saved = records.get(item.pairing)
                if not saved and item.setup_capable and feature_flags.PAIRED_SETUP_ENABLED:
                    saved = records.get("setup:" + item.pairing)
                return saved if isinstance(saved, str) and saved else None
        except (OSError, ValueError):
            LOGGER.warning("Could not access saved screen viewing approval")
            return None

    def _publish(self, item, status, frame=None, request=None):
        self.on_state(item.peer, status, frame, item.request if request is None else request)

    def _send(self, item, action, **extra):
        try:
            return item.send(dict(type=MESSAGE, action=action, request=item.request, **extra)) is True
        except Exception:
            return False

    def _stop(self, item, *, notify=True, status='stopped'):
        item.last_terminal = item.request
        if notify and item.request:
            self._send(item, 'status' if item.role == 'source' else 'stop',
                       **({'status': status} if item.role == 'source' else {}))
        active = bool(item.request)
        source = item.role == 'source'
        request = item.request
        item.request, item.role, item.status = '', '', ''
        item.sequence += 1
        item.viewport, item.serial, item.pending_ack = (), 0, False
        item.quality, item.digest, item.heartbeat, item.unchanged = 82, b'', 0, 0
        item.last_capture = float('-inf')
        if source:
            self.consent_pending.clear()
            if self.capture is not None:
                self.capture.stop()
        if active:
            self._publish(item, status, request=request)

    def request(self, peer, viewport=None):
        with self._lock:
            if any(p.role == 'source' for p in self._peers.values()):
                return None
            item = next((p for p in self._peers.values() if p.peer == peer), None)
            if item is None or item.request or sum(p.role == 'viewer' for p in self._peers.values()) >= 3:
                return None
            item.request, item.role, item.status = secrets.token_hex(16), 'viewer', 'waiting'
            item.expires = self._clock() + PENDING_TIMEOUT
            extra = {}
            if item.sharp_capable and viewport is not None:
                item.viewport = fit_size(*viewport, viewport)
                extra = dict(version=2, width=item.viewport[0], height=item.viewport[1])
            if not self._send(item, 'request', **extra):
                self._stop(item, notify=False)
                return None
            self._publish(item, 'waiting')
            return item.request

    def resize(self, peer, request, viewport):
        if request is None:
            return
        size = fit_size(*viewport, viewport)
        with self._lock:
            item = next((p for p in self._peers.values()
                         if p.peer == peer and p.role == 'viewer' and p.request == request), None)
            if item is not None and item.viewport and item.viewport != size:
                if self._send(item, 'resize', version=2, width=size[0], height=size[1]):
                    item.viewport = size

    def cancel(self, peer):
        with self._lock:
            for item in self._peers.values():
                if item.peer == peer:
                    self._stop(item)

    def setup_display(self, peer, pairing, *, revoke=False):
        """Keep setup grants out of the manual viewer's 1.6.1 approval namespace."""
        if not revoke and not feature_flags.PAIRED_SETUP_ENABLED:
            return False
        scope = _approval_key(peer, pairing)
        if not scope or self._approvals is None:
            return False
        setup_scope = "setup:" + scope
        try:
            # A new request must not restore the record between stopping
            # capture and removing the approval.
            with self._lock, self._approvals.lock:
                if revoke:
                    self.stop_source(peer)
                records = self._approvals.load()
                if revoke:
                    records.pop(scope, None)
                    records.pop(setup_scope, None)
                else:
                    if records.get(scope) or records.get(setup_scope):
                        return True
                    binding = self.capture.main_display_binding()
                    if not binding:
                        return False
                    records[setup_scope] = binding
                self._approvals.save(records)
                return True
        except (OSError, ValueError):
            LOGGER.warning("Could not change saved screen viewing approval")
            return False

    def stop_source(self, peer):
        with self._lock:
            for item in self._peers.values():
                if item.peer == peer and item.role == 'source':
                    self._stop(item)

    def viewing(self, peer):
        with self._lock:
            return any(p.peer == peer and p.role == 'viewer' for p in self._peers.values())

    def current(self, peer, request):
        if not request:
            return False
        with self._lock:
            return any(p.peer == peer and p.role == 'viewer' and p.request == request for p in self._peers.values())

    def available(self, peer):
        with self._lock:
            return any(p.peer == peer for p in self._peers.values())

    def needs_tick(self):
        with self._lock:
            return any(p.request for p in self._peers.values())

    def may_send(self, key, message):
        clean = read(message)
        if clean is None:
            return False
        with self._lock:
            item = self._peers.get(key)
            if item is None:
                return False
            action, request = clean['action'], clean['request']
            sharp = clean.get('version') == 2
            if sharp and not item.sharp_capable:
                return False
            if action == 'stop' or action == 'status' and clean['status'] in ('declined', 'busy', 'unavailable', 'stopped'):
                return request == item.last_terminal or request in item.seen
            if request != item.request:
                return False
            if action == 'request':
                return item.role == 'viewer' and item.status == 'waiting'
            if action in ('resize', 'ack'):
                return item.role == 'viewer' and bool(item.viewport)
            if action == 'status':
                return item.role == 'source' and item.status == clean['status']
            return (sharp == bool(item.viewport) and item.role == 'source'
                    and item.status == 'live' and self.capture.safe() is True)

    def handle(self, key, message):
        clean = read(message)
        if clean is None:
            return False
        with self._lock:
            item = self._peers.get(key)
            if item is None:
                return False
            action, request = clean['action'], clean['request']
            sharp = clean.get('version') == 2
            if sharp and not item.sharp_capable:
                return False
            if action == 'request':
                if not item.allow_capture:
                    return False
                if request in item.seen:
                    return False
                while len(item.seen) >= 128:
                    del item.seen[next(iter(item.seen))]
                item.seen[request] = None
                if item.request or any(p.request for p in self._peers.values()) or self._clock() < item.prompt_after:
                    item.send(dict(type=MESSAGE, action='status', request=request, status='busy'))
                    return False
                item.prompt_after = self._clock() + PENDING_TIMEOUT
                item.request, item.role, item.status = request, 'source', 'waiting'
                if sharp:
                    item.viewport = (clean['width'], clean['height'])
                item.expires = self._clock() + PENDING_TIMEOUT
                LOGGER.info("Screen viewing request received")
                if self.capture is None:
                    self._stop(item, status='unavailable')
                    return False
                self.consent_pending.set()
                try:
                    if self._consent_callback is not None:
                        self._consent_callback(True)
                except Exception:
                    self._stop(item, status='unavailable')
                    return False
                self._send(item, 'status', status='waiting')
                self._publish(item, 'waiting')
                sequence = item.sequence
            else:
                if request != item.request:
                    return False
                if action == 'stop':
                    self._stop(item, notify=False)
                    return True
                if action == 'resize' and item.role == 'source' and item.viewport:
                    item.viewport = (clean['width'], clean['height'])
                    item.digest, item.unchanged = b'', 0
                    return True
                if action == 'ack' and item.role == 'source' and item.pending_ack:
                    if clean['serial'] != item.serial:
                        return False
                    elapsed = self._clock() - item.pending_since
                    if elapsed > .08:
                        item.quality = max(30, item.quality - 8)
                    elif elapsed < .04:
                        item.quality = min(82, item.quality + 2)
                    item.pending_ack = False
                    return True
                if item.role != 'viewer':
                    return False
                if action == 'status':
                    status = clean['status']
                    if status in ('declined', 'busy', 'unavailable', 'stopped'):
                        self._stop(item, notify=False, status=status)
                    elif item.viewport and status == 'live' and item.status == 'live':
                        item.expires = self._clock() + SHARP_TIMEOUT
                    elif item.status != 'live':
                        item.status = status
                        item.expires = self._clock() + ((SHARP_TIMEOUT if item.viewport else TIMEOUT)
                                                      if status == 'live' else PENDING_TIMEOUT)
                        self._publish(item, status)
                    return True
                if action == 'frame' and item.status == 'live' and sharp == bool(item.viewport):
                    if sharp:
                        if clean['serial'] <= item.serial:
                            return False
                        item.serial = clean['serial']
                        self._send(item, 'ack', version=2, serial=item.serial)
                    item.expires = self._clock() + (SHARP_TIMEOUT if sharp else TIMEOUT)
                    self._publish(item, 'frame', clean['frame'])
                    return True
                return False
        # Native consent may dispatch to Main; never hold the service lock during that handoff.
        def approved(allow, display=None):
            with self._lock:
                if (self._peers.get(key) is not item or item.request != request
                        or item.sequence != sequence or item.role != 'source'):
                    return
                if not self.consent_pending.is_set():
                    self._stop(item, status='declined')
                    return
                self.consent_pending.clear()
                if allow is not True or self._clock() >= item.expires:
                    self._stop(item, status='unavailable' if allow is None else 'declined')
                else:
                    if display is not None:
                        self._remembered(item, display)
                    # A completed approval has already satisfied the prompt throttle.
                    item.prompt_after = float("-inf")
                    LOGGER.info("Screen viewing capture approved")
                    item.status = 'live'
                    item.expires = float('inf')
                    self._send(item, 'status', status='live')
        try:
            request_for_pair = getattr(self.capture, "request_for_pair", None)
            if item.pairing and self._approvals is not None and request_for_pair is not None:
                request_for_pair(item.name, approved, self._remembered(item))
            else:
                self.capture.request(item.name, approved)
        except Exception:
            LOGGER.exception("Could not start screen viewing capture")
            approved(None)
        return True

    def tick(self):
        with self._lock:
            now = self._clock()
            for item in tuple(self._peers.values()):
                if item.role == 'source' and item.status == 'waiting' and not self.consent_pending.is_set():
                    self._stop(item, status='declined')
                elif item.request and now >= item.expires:
                    LOGGER.info("Screen viewing timed out while %s", item.status)
                    self._stop(item)
            item = next((p for p in self._peers.values() if p.role == 'source' and p.status == 'live'), None)
            if item is not None and item.pending_ack and now - item.pending_since >= SHARP_TIMEOUT:
                self._stop(item)
                return
            if item is not None and item.pending_ack and self.capture.safe() is not True:
                self._stop(item)
                return
            if item is None or item.pending_ack:
                return
            interval = INTERVAL
            if item.viewport:
                interval = STATIC_INTERVAL if item.unchanged >= 2 else SHARP_INTERVAL
            if (now - item.last_capture < interval
                    or self._worker is not None and self._worker.is_alive()):
                return
            item.last_capture = now
            sequence = item.sequence
            self._worker = threading.Thread(target=self._capture, args=(item, sequence, item.viewport, item.quality),
                                            name='Beamer-screen-still', daemon=True)
            self._worker.start()

    def _capture(self, item, sequence, viewport=(), quality=82):
        try:
            safe = self.capture.safe() is True
            frame = None
            if safe:
                frame = self.capture.capture(viewport, quality) if viewport else self.capture.capture()
            safe = safe and self.capture.safe() is True
            valid = (isinstance(frame, Frame)
                     and frame_dimensions(frame.data, sharp=bool(viewport)) == (frame.width, frame.height))
            digest = hashlib.blake2b(frame.data, digest_size=16).digest() if valid and viewport else b''
        except Exception:
            safe, valid = False, False
        with self._lock:
            if (self._peers.get(item.key) is not item or item.sequence != sequence
                    or item.role != 'source' or item.status != 'live'):
                return
            if viewport != item.viewport:
                return
            if not safe or not valid:
                LOGGER.info("Screen viewing capture ended: %s", "invalid or missing frame" if safe else "unsafe session")
                self._stop(item, status="unavailable" if safe else "stopped")
                return
            now = self._clock()
            extra = {}
            if viewport:
                if digest == item.digest:
                    item.unchanged += 1
                    if now - item.heartbeat >= 1:
                        item.heartbeat = now
                        self._send(item, 'status', status='live')
                    return
                item.serial += 1
                item.pending_ack, item.pending_since = True, now
                item.digest, item.heartbeat, item.unchanged = digest, now, 0
                extra = dict(version=2, serial=item.serial)
            if not self._send(item, 'frame', width=frame.width, height=frame.height,
                              data=base64.b64encode(frame.data).decode('ascii'), **extra):
                self._stop(item, status="unavailable")

    def close(self):
        with self._lock:
            self._closed = True
            for item in tuple(self._peers.values()):
                self._stop(item)
            self._peers.clear()
