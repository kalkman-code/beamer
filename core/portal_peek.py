"""Portal-peek lease model; native capture and transport belong to the desktop adapters.

Adapters must supply truthful encoded dimensions, decode within these same bounds, resolve
arrival descriptors against local display geometry and refresh consent/session observations.
This module cannot establish screen-recording permission or native capture safety itself.
"""

import base64
import secrets
import threading
import time
from dataclasses import dataclass, field


LEASE_SECONDS = 0.6
FRAME_INTERVAL = 1 / 3
MAX_BYTES = 12 * 1024
MAX_WIDTH, MAX_HEIGHT = 160, 96
MAX_CROP_WIDTH, MAX_CROP_HEIGHT = 640, 384
MAX_PEERS = 32
_EDGES = frozenset(('left', 'right', 'top', 'bottom'))


@dataclass(frozen=True)
class Frame:
    data: bytes = field(repr=False)
    width: int
    height: int
    codec: str


def _valid_frame(frame):
    return (isinstance(frame, Frame) and type(frame.data) is bytes
            and 0 < len(frame.data) <= MAX_BYTES
            and type(frame.width) is int and 0 < frame.width <= MAX_WIDTH
            and type(frame.height) is int and 0 < frame.height <= MAX_HEIGHT
            and frame.codec in ('jpeg', 'webp'))


def _arrival(value):
    if (not isinstance(value, dict) or set(value) != {'edge', 'offset', 'display', 'side'}
            or not isinstance(value['edge'], str) or value['edge'] not in _EDGES
            or type(value['offset']) not in (int, float)
            or not 0 <= value['offset'] <= 1):
        return None
    display, side = value['display'], value['side']
    if display is None:
        if side is not None:
            return None
    elif (not isinstance(display, str) or not 1 <= len(display) <= 128
          or any(ord(char) < 32 or ord(char) == 127 for char in display)
          or not isinstance(side, str) or side not in _EDGES):
        return None
    return dict(value)


def _identity(message):
    token, generation = message.get('token'), message.get('generation')
    return (isinstance(token, str) and len(token) == 32
            and all(char in '0123456789abcdef' for char in token)
            and type(generation) is int and 0 < generation <= 2 ** 53 - 1)


class PortalPeek:
    """One active direct peer; capture/send callbacks are never invoked by an off service.

    `send(peer, message)` carries a JSON-compatible envelope over an existing encrypted link.
    `resolve(arrival)` returns a local (x, y, width, height) crop, or None for unavailable.
    `capture(region)` returns Frame or None. Neither callback may prompt for permission.
    Call approach while locally in the approach zone; call leave on exit and disconnect on
    link loss. No timer or background activity starts here. Incoming requests expire locally.
    Request generations must increase throughout an authenticated encrypted link. Only call
    disconnect at a trusted link boundary: its replacement must reject old ciphertext before
    dispatch, because disconnect resets that peer's incoming generation high-watermark.
    """

    def __init__(self, capture, send, resolve, *, clock=time.monotonic, enabled=False):
        self.capture, self.send, self.resolve = capture, send, resolve
        self._clock = clock
        self._enabled = enabled is True
        self._permission = self._safe_desktop = False
        self._peers = {}
        self._lock = threading.RLock()
        self._generation = 0
        self._active_peer = None
        self._expires = 0
        self._pending = self._incoming = None
        self._frame = None
        self._frame_expires = 0
        self._last_capture = float('-inf')
        self._capturing = False

    def _revoke(self):
        self._generation += 1
        self._active_peer = self._pending = self._incoming = self._frame = None
        self._expires = self._frame_expires = 0

    def _expire(self):
        if self._active_peer is not None and self._clock() >= self._expires:
            self._revoke()
        if self._pending is not None and self._clock() >= self._pending[3]:
            self._pending = None
        if self._frame is not None and self._clock() >= self._frame_expires:
            self._frame = None

    def _allowed(self, peer):
        entry = self._peers.get(peer)
        return self._enabled and entry is not None and entry[0]

    def set_enabled(self, enabled):
        with self._lock:
            enabled = enabled is True
            if enabled != self._enabled:
                self._revoke()
            self._enabled = enabled

    def set_capture_access(self, *, permission=False, safe_desktop=False):
        with self._lock:
            access = (permission is True, safe_desktop is True)
            if access != (self._permission, self._safe_desktop):
                self._revoke()
            self._permission, self._safe_desktop = access

    def set_peer(self, peer, *, authenticated=False, direct=False, capability=False, opted_in=False):
        with self._lock:
            allowed = all(value is True for value in (authenticated, direct, capability, opted_in))
            entry = self._peers.get(peer)
            if entry is None and (not allowed or len(self._peers) >= MAX_PEERS):
                return False
            if not allowed and peer == self._active_peer:
                self._revoke()
            self._peers[peer] = (allowed, entry[1] if entry is not None else 0)
            return True

    def disconnect(self, peer):
        with self._lock:
            self._peers.pop(peer, None)
            if peer == self._active_peer:
                self._revoke()

    def leave(self):
        with self._lock:
            self._revoke()

    @property
    def frame(self):
        view = self.frame_view
        return view[0] if view is not None else None

    @property
    def frame_view(self):
        with self._lock:
            self._expire()
            return (self._frame, self._frame_expires) if self._frame is not None else None

    @property
    def request_deadline(self):
        with self._lock:
            self._expire()
            return self._pending[3] if self._pending is not None else None

    def approach(self, peer, arrival):
        arrival = _arrival(arrival)
        with self._lock:
            self._expire()
            if arrival is None or not self._allowed(peer):
                return False
            self._revoke()
            token = secrets.token_hex(16)
            self._active_peer = peer
            self._expires = self._clock() + LEASE_SECONDS
            self._pending = (peer, token, self._generation, self._expires)
            pending = self._pending
            message = dict(kind='request', token=token, generation=self._generation, arrival=arrival)
            try:
                if self.send(peer, message) is False:
                    if self._pending is pending:
                        self._revoke()
                    return False
                return True
            except Exception:
                if self._pending is pending:
                    self._revoke()
                return False

    def receive(self, peer, message):
        if not isinstance(message, dict) or not _identity(message):
            return False
        kind = message.get('kind')
        if kind == 'request' and set(message) == {'kind', 'token', 'generation', 'arrival'}:
            return self._request(peer, message)
        if kind == 'frame' and set(message) == {'kind', 'token', 'generation', 'image', 'width', 'height', 'codec'}:
            return self._receive_frame(peer, message)
        return False

    def _capture_allowed(self, peer, lease):
        self._expire()
        return (self._allowed(peer) and self._permission and self._safe_desktop
                and self._incoming is lease and self._generation == lease[3]
                and self._clock() < lease[4])

    def _request(self, peer, message):
        arrival = _arrival(message['arrival'])
        with self._lock:
            self._expire()
            now = self._clock()
            if (arrival is None or not self._allowed(peer) or not self._permission
                    or not self._safe_desktop or self._capturing
                    or message['generation'] <= self._peers[peer][1]
                    or self._active_peer not in (None, peer)
                    or now < self._last_capture + FRAME_INTERVAL):
                return False
            self._active_peer, self._expires = peer, now + LEASE_SECONDS
            self._peers[peer] = (True, message['generation'])
            lease = (peer, message['token'], message['generation'], self._generation, self._expires)
            self._incoming = lease
            self._last_capture, self._capturing = now, True
        succeeded = False
        try:
            region = self.resolve(arrival)
            if (not isinstance(region, tuple) or len(region) != 4
                    or any(type(value) is not int for value in region)
                    or not 0 < region[2] <= MAX_CROP_WIDTH
                    or not 0 < region[3] <= MAX_CROP_HEIGHT
                    or region[2] * region[3] > MAX_CROP_WIDTH * MAX_CROP_HEIGHT):
                return False
            with self._lock:
                if not self._capture_allowed(peer, lease):
                    return False
            frame = self.capture(region)
            if not _valid_frame(frame):
                return False
            response = dict(kind='frame', token=lease[1], generation=lease[2],
                            width=frame.width, height=frame.height, codec=frame.codec,
                            image=base64.b64encode(frame.data).decode('ascii'))
            with self._lock:
                if not self._capture_allowed(peer, lease):
                    return False
                succeeded = self.send(peer, response) is not False
                return succeeded
        except Exception:
            return False
        finally:
            with self._lock:
                if not succeeded and self._incoming is lease and self._generation == lease[3]:
                    self._revoke()
                self._capturing = False

    def _receive_frame(self, peer, message):
        with self._lock:
            self._expire()
            pending = self._pending
            if (not self._allowed(peer) or pending is None
                    or (peer, message['token'], message['generation']) != pending[:3]):
                return False
            encoded = message['image']
            if not isinstance(encoded, str) or not 0 < len(encoded) <= 4 * ((MAX_BYTES + 2) // 3):
                self._revoke()
                return False
            try:
                frame = Frame(base64.b64decode(encoded, validate=True), message['width'],
                              message['height'], message['codec'])
            except (ValueError, TypeError):
                self._revoke()
                return False
            if not _valid_frame(frame):
                self._revoke()
                return False
            self._frame = frame
            self._frame_expires = pending[3]
            self._pending = None
            return True
