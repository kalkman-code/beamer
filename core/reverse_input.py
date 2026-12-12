"""Android reverse input v1 (R7/R8 state machine and R9 Link/Receiver adapter).

Implements the wire contract in ``docs/reverse-input-v1.md`` for
``android_reverse_v1``: strict envelope/frame validation, bounded geometry and
coordinate mapping, the ``ReverseSession`` reference state machine, and live
serialised adapters (``ReverseDesktopAdapter``, ``ReverseReceiverAdapter``, and
``ReverseInputService``) ready to attach to Beamer's authenticated duplex link.

No sockets, native OS injection, or unsolicited capability advertisement happen
in this module; callers opt in explicitly when attaching an authenticated peer.
"""

from collections import deque
from dataclasses import dataclass
import json
import math
import re
import secrets
import threading
import time

CAPABILITY = "android_reverse_v1"
MAX_INTEGER = 9_007_199_254_740_991
PERMISSIONS = {"pointer", "text", "navigation", "clipboard_write"}

MAX_FRAME_BYTES = 8192
MAX_TEXT_BYTES = 4096
MAX_DISPLAY_SIDE = 16384
MAX_CAPABILITIES = 16
MAX_QUEUE_DEPTH = 8
MIN_ANDROID_API = 33

TICK_INTERVAL_SECONDS = 0.1
PING_INTERVAL_SECONDS = 0.5
QUEUE_MAX_AGE_SECONDS = 0.5
INFLIGHT_TIMEOUT_SECONDS = 1.0
IDLE_TIMEOUT_SECONDS = 2.0
ACK_TIMEOUT_SECONDS = 2.0

DESKTOP_PLATFORMS = frozenset({"macos", "windows", "linux"})
VALID_ROTATIONS = frozenset({0, 90, 180, 270})

MSG_REVERSE_READY = "reverse_ready"
MSG_REVERSE_FOCUS = "reverse_focus"
MSG_REVERSE_ACCEPT = "reverse_accept"
MSG_REVERSE_REFUSE = "reverse_refuse"
MSG_REVERSE_INPUT = "reverse_input"
MSG_REVERSE_ACK = "reverse_ack"
MSG_REVERSE_PING = "reverse_ping"
MSG_REVERSE_STOP = "reverse_stop"

REVERSE_MESSAGE_TYPES = frozenset({
    MSG_REVERSE_READY,
    MSG_REVERSE_FOCUS,
    MSG_REVERSE_ACCEPT,
    MSG_REVERSE_REFUSE,
    MSG_REVERSE_INPUT,
    MSG_REVERSE_ACK,
    MSG_REVERSE_PING,
    MSG_REVERSE_STOP,
})

REFUSE_REASONS = frozenset({
    "unsupported",
    "unavailable",
    "permission",
    "busy",
    "stale",
    "malformed",
})

ACK_STATUSES = frozenset({
    "completed",
    "unsupported",
    "cancelled",
    "failed",
})

STOP_REASONS = frozenset({
    "user",
    "disconnect",
    "timeout",
    "locked",
    "revoked",
    "geometry",
    "interrupted",
    "failed",
})

COMMAND_KINDS = frozenset({
    "point",
    "tap",
    "long_press",
    "scroll",
    "text",
    "navigate",
    "clipboard_write",
})

_EPOCH_RE = re.compile(r"[0-9a-f]{32}")


def integer(value):
    return type(value) is int and 1 <= value <= MAX_INTEGER


def non_negative_int(value, hi):
    return type(value) is int and 0 <= value <= hi


def number(value, lo, hi):
    return type(value) in (int, float) and lo <= value <= hi and math.isfinite(value)


def text(value):
    if not isinstance(value, str) or "\0" in value:
        return False
    try:
        return 1 <= len(value.encode("utf-8")) <= MAX_TEXT_BYTES
    except UnicodeError:
        return False


def valid_epoch(value):
    return isinstance(value, str) and _EPOCH_RE.fullmatch(value) is not None


def valid_capabilities(caps):
    if not isinstance(caps, (list, tuple, set, frozenset)):
        return False
    if not (0 < len(caps) <= MAX_CAPABILITIES):
        return False
    for item in caps:
        if not isinstance(item, str) or not (1 <= len(item) <= 32):
            return False
        if not all(0x20 <= ord(ch) <= 0x7E for ch in item):
            return False
    return True


def capabilities_for_peer(base_caps, peer_platform, *, enabled=False):
    """Return bounded capability list with ``android_reverse_v1`` only when enabled."""
    caps = list(base_caps)
    if not enabled or peer_platform != "android":
        return tuple(c for c in caps if c != CAPABILITY)
    if CAPABILITY in caps:
        return tuple(caps[:MAX_CAPABILITIES])
    if len(caps) >= MAX_CAPABILITIES:
        return tuple(caps[:MAX_CAPABILITIES])
    caps.append(CAPABILITY)
    return tuple(caps)


def valid_permissions(value, *, require_list=False):
    if require_list:
        if type(value) is not list:
            return False
    elif not isinstance(value, (list, tuple, set, frozenset)):
        return False
    if not value:
        return False
    seen = set()
    for perm in value:
        if not isinstance(perm, str) or perm not in PERMISSIONS:
            return False
        if require_list and perm in seen:
            return False
        seen.add(perm)
    return True


def transform_natural_coords(x, y, rotation):
    """Transform natural-orientation normalised coordinates to current orientation (R8)."""
    if not (number(x, 0, 1) and number(y, 0, 1) and type(rotation) is int and rotation in VALID_ROTATIONS):
        return None
    if rotation == 0:
        return (float(x), float(y))
    if rotation == 90:
        return (float(1.0 - y), float(x))
    if rotation == 180:
        return (float(1.0 - x), float(1.0 - y))
    return (float(y), float(1.0 - x))


@dataclass(frozen=True)
class ReverseGeometry:
    revision: int
    display: int
    width: int
    height: int
    rotation: int
    insets: tuple

    @property
    def valid(self):
        if not (integer(self.revision) and type(self.display) is int and self.display == 0):
            return False
        if not (type(self.width) is int and 1 <= self.width <= MAX_DISPLAY_SIDE):
            return False
        if not (type(self.height) is int and 1 <= self.height <= MAX_DISPLAY_SIDE):
            return False
        if not (type(self.rotation) is int and self.rotation in VALID_ROTATIONS):
            return False
        if not isinstance(self.insets, tuple) or len(self.insets) != 4:
            return False
        if not all(non_negative_int(v, MAX_DISPLAY_SIDE) for v in self.insets):
            return False
        left, top, right, bottom = self.insets
        return left + right < self.width and top + bottom < self.height

    def map_point(self, x, y):
        if not self.valid or not (number(x, 0, 1) and number(y, 0, 1)):
            return None
        left, top, right, bottom = self.insets
        px = left + x * (self.width - left - right - 1)
        py = top + y * (self.height - top - bottom - 1)
        return (float(px), float(py))

    def to_dict(self):
        return {
            "revision": self.revision,
            "display": self.display,
            "width": self.width,
            "height": self.height,
            "rotation": self.rotation,
            "insets": list(self.insets),
        }

    @classmethod
    def from_dict(cls, data):
        if type(data) is not dict:
            return None
        if set(data) != {"revision", "display", "width", "height", "rotation", "insets"}:
            return None
        insets = data["insets"]
        if type(insets) is not list or len(insets) != 4:
            return None
        geom = cls(
            revision=data["revision"],
            display=data["display"],
            width=data["width"],
            height=data["height"],
            rotation=data["rotation"],
            insets=tuple(insets),
        )
        return geom if geom.valid else None


def valid_command(kind, payload, permissions, editor):
    if not isinstance(payload, dict):
        return False
    if kind in ("point", "tap", "long_press", "scroll"):
        fields = {"x", "y"} | ({"dx", "dy"} if kind == "scroll" else set())
        return ("pointer" in permissions and set(payload) == fields
                and number(payload["x"], 0, 1) and number(payload["y"], 0, 1)
                and (kind != "scroll" or (
                    number(payload["dx"], -1, 1) and number(payload["dy"], -1, 1)
                    and (payload["dx"] != 0 or payload["dy"] != 0))))
    if kind == "text":
        return ("text" in permissions and set(payload) == {"text", "editor"}
                and text(payload["text"]) and integer(payload["editor"])
                and payload["editor"] == editor)
    if kind == "navigate":
        return ("navigation" in permissions and set(payload) == {"action"}
                and payload["action"] in ("back", "home"))
    if kind == "clipboard_write":
        return ("clipboard_write" in permissions and set(payload) == {"text"}
                and text(payload["text"]))
    return False


def valid_sender_command(kind, payload, permissions):
    """Validate an outbound desktop command against negotiated permissions."""
    if not isinstance(payload, dict):
        return False
    if kind == "text":
        return ("text" in permissions and set(payload) == {"text", "editor"}
                and text(payload["text"]) and integer(payload["editor"]))
    return valid_command(kind, payload, permissions, None)


def is_reverse_message(message):
    return isinstance(message, dict) and message.get("type") in REVERSE_MESSAGE_TYPES


def _encode_checked_bytes(message):
    try:
        raw = json.dumps(message, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        return None
    if len(raw) > MAX_FRAME_BYTES:
        return None
    return raw


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        result[key] = value
    return result


def parse_wire_message(message, *, raw_bytes=None):
    """Strictly validate a v6 reverse-input envelope and its data fields (R7).

    Returns ``(msg_type, data)`` on success or ``None`` if invalid, oversized,
    or containing unknown fields or wrong types (including bool-as-int).
    """
    if raw_bytes is not None:
        if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) > MAX_FRAME_BYTES:
            return None
    if type(message) is not dict or set(message) != {"type", "data"}:
        return None
    msg_type = message["type"]
    data = message["data"]
    if not isinstance(msg_type, str) or msg_type not in REVERSE_MESSAGE_TYPES:
        return None
    if type(data) is not dict:
        return None
    if _encode_checked_bytes(message) is None:
        return None

    if msg_type == MSG_REVERSE_READY:
        if set(data) != {"epoch", "permissions", "geometry"}:
            return None
        geom = ReverseGeometry.from_dict(data["geometry"])
        if not (valid_epoch(data["epoch"]) and valid_permissions(data["permissions"], require_list=True) and geom is not None):
            return None
        return (msg_type, {
            "epoch": data["epoch"],
            "permissions": frozenset(data["permissions"]),
            "geometry": geom,
        })

    if msg_type in (MSG_REVERSE_FOCUS, MSG_REVERSE_ACCEPT):
        if set(data) != {"epoch", "route", "geometry"}:
            return None
        if not (valid_epoch(data["epoch"]) and integer(data["route"]) and integer(data["geometry"])):
            return None
        return (msg_type, dict(data))

    if msg_type == MSG_REVERSE_REFUSE:
        if set(data) != {"epoch", "route", "why"}:
            return None
        if not (valid_epoch(data["epoch"]) and integer(data["route"]) and isinstance(data["why"], str) and data["why"] in REFUSE_REASONS):
            return None
        return (msg_type, dict(data))

    if msg_type == MSG_REVERSE_INPUT:
        if set(data) != {"epoch", "route", "geometry", "seq", "kind", "payload"}:
            return None
        if not (valid_epoch(data["epoch"]) and integer(data["route"]) and integer(data["geometry"])
                and integer(data["seq"]) and isinstance(data["kind"], str) and data["kind"] in COMMAND_KINDS
                and type(data["payload"]) is dict):
            return None
        return (msg_type, {
            "epoch": data["epoch"],
            "route": data["route"],
            "geometry": data["geometry"],
            "seq": data["seq"],
            "kind": data["kind"],
            "payload": dict(data["payload"]),
        })

    if msg_type == MSG_REVERSE_ACK:
        if set(data) != {"epoch", "route", "seq", "status"}:
            return None
        if not (valid_epoch(data["epoch"]) and integer(data["route"]) and integer(data["seq"])
                and isinstance(data["status"], str) and data["status"] in ACK_STATUSES):
            return None
        return (msg_type, dict(data))

    if msg_type == MSG_REVERSE_PING:
        if set(data) != {"epoch", "route"}:
            return None
        if not (valid_epoch(data["epoch"]) and integer(data["route"])):
            return None
        return (msg_type, dict(data))

    if msg_type == MSG_REVERSE_STOP:
        if set(data) != {"epoch", "route", "reason"}:
            return None
        if not (valid_epoch(data["epoch"]) and integer(data["route"])
                and isinstance(data["reason"], str) and data["reason"] in STOP_REASONS):
            return None
        return (msg_type, dict(data))

    return None


def encode_wire_message(message):
    """Validate and encode a reverse-input wire message to bounded UTF-8 JSON bytes."""
    if parse_wire_message(message) is None:
        raise ValueError("Invalid reverse-input wire message")
    raw = _encode_checked_bytes(message)
    if raw is None:
        raise ValueError("Reverse-input wire message exceeds 8192 bytes or is not valid UTF-8")
    return raw


def decode_wire_message(raw_bytes):
    """Decode and strictly validate UTF-8 JSON bytes against the 8,192-byte limit."""
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) > MAX_FRAME_BYTES:
        return None
    try:
        decoded = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None

    def _reject_constant(_val):
        raise ValueError("Non-finite JSON constant")

    try:
        message = json.loads(
            decoded,
            parse_constant=_reject_constant,
            object_pairs_hook=_no_duplicate_keys,
        )
    except ValueError:
        return None
    return parse_wire_message(message, raw_bytes=raw_bytes)


def build_reverse_ready(epoch, permissions, geometry):
    geom = geometry if isinstance(geometry, ReverseGeometry) else ReverseGeometry.from_dict(geometry)
    if geom is None or not geom.valid:
        raise ValueError("Invalid reverse geometry")
    if not valid_epoch(epoch):
        raise ValueError("Invalid reverse epoch")
    perms_list = sorted(set(permissions)) if isinstance(permissions, (set, frozenset)) else list(permissions)
    if not valid_permissions(perms_list, require_list=True):
        raise ValueError("Invalid reverse permissions")
    msg = {
        "type": MSG_REVERSE_READY,
        "data": {
            "epoch": epoch,
            "permissions": perms_list,
            "geometry": geom.to_dict(),
        },
    }
    if parse_wire_message(msg) is None:
        raise ValueError("Invalid reverse_ready message")
    return msg


def build_reverse_focus(epoch, route, geometry_revision):
    msg = {
        "type": MSG_REVERSE_FOCUS,
        "data": {"epoch": epoch, "route": route, "geometry": geometry_revision},
    }
    if parse_wire_message(msg) is None:
        raise ValueError("Invalid reverse_focus message")
    return msg


def build_reverse_accept(epoch, route, geometry_revision):
    msg = {
        "type": MSG_REVERSE_ACCEPT,
        "data": {"epoch": epoch, "route": route, "geometry": geometry_revision},
    }
    if parse_wire_message(msg) is None:
        raise ValueError("Invalid reverse_accept message")
    return msg


def build_reverse_refuse(epoch, route, why):
    msg = {
        "type": MSG_REVERSE_REFUSE,
        "data": {"epoch": epoch, "route": route, "why": why},
    }
    if parse_wire_message(msg) is None:
        raise ValueError("Invalid reverse_refuse message")
    return msg


def build_reverse_input(epoch, route, geometry_revision, seq, kind, payload):
    msg = {
        "type": MSG_REVERSE_INPUT,
        "data": {
            "epoch": epoch,
            "route": route,
            "geometry": geometry_revision,
            "seq": seq,
            "kind": kind,
            "payload": dict(payload) if isinstance(payload, dict) else payload,
        },
    }
    if parse_wire_message(msg) is None:
        raise ValueError("Invalid reverse_input message")
    return msg


def build_reverse_ack(epoch, route, seq, status):
    msg = {
        "type": MSG_REVERSE_ACK,
        "data": {"epoch": epoch, "route": route, "seq": seq, "status": status},
    }
    if parse_wire_message(msg) is None:
        raise ValueError("Invalid reverse_ack message")
    return msg


def build_reverse_ping(epoch, route):
    msg = {
        "type": MSG_REVERSE_PING,
        "data": {"epoch": epoch, "route": route},
    }
    if parse_wire_message(msg) is None:
        raise ValueError("Invalid reverse_ping message")
    return msg


def build_reverse_stop(epoch, route, reason):
    msg = {
        "type": MSG_REVERSE_STOP,
        "data": {"epoch": epoch, "route": route, "reason": reason},
    }
    if parse_wire_message(msg) is None:
        raise ValueError("Invalid reverse_stop message")
    return msg


@dataclass(frozen=True)
class Command:
    generation: int
    seq: int
    kind: str
    payload: dict
    received: float


@dataclass(frozen=True)
class ReadyOffer:
    epoch: str
    permissions: frozenset
    geometry: ReverseGeometry
    received_at: float


@dataclass(frozen=True)
class PendingCommand:
    seq: int
    kind: str
    payload: dict
    sent_at: float


class ReverseSession:
    def __init__(self, connection, clock):
        self.connection = connection
        self.clock = clock
        self.epoch = None
        self.used_epochs = set()
        self.geometry = None
        self.permissions = set()
        self.route = 0
        self.seq = 0
        self.generation = 0
        self.active = False
        self.editor = None
        self.queue = deque()
        self.inflight = None
        self.last_activity = clock()
        self.dispatched = None
        self.reason = None

    def ready(self, *, peer_platform, local_platform, api, local_caps, peer_caps,
              authenticated, service, unlocked, interactive, local_authorised,
              sender_active, permissions, geometry, epoch):
        if self.active:
            return False
        self.stop("revoked")
        eligible = (
            authenticated is True and service is True and unlocked is True
            and interactive is True and local_authorised is True and sender_active is False
            and local_platform == "android" and peer_platform in ("macos", "windows", "linux")
            and type(api) is int and api >= 33
            and CAPABILITY in local_caps and CAPABILITY in peer_caps
            and 0 < len(local_caps) <= 16 and 0 < len(peer_caps) <= 16
            and bool(permissions) and set(permissions) <= PERMISSIONS
            and integer(geometry) and isinstance(epoch, str)
            and re.fullmatch(r"[0-9a-f]{32}", epoch) is not None
            and epoch not in self.used_epochs
        )
        if not eligible:
            return False
        self.epoch, self.geometry = epoch, geometry
        self.used_epochs.add(epoch)
        self.permissions = set(permissions)
        return True

    def focus(self, epoch, route, geometry):
        if (self.active or self.epoch is None or epoch != self.epoch
                or not integer(route) or route <= self.route
                or not integer(geometry) or geometry != self.geometry):
            return False
        self.route, self.seq, self.active = route, 0, True
        self.last_activity = self.clock()
        return True

    def matches(self, epoch, route):
        return self.active and epoch == self.epoch and integer(route) and route == self.route

    def enqueue(self, *, epoch, route, geometry, seq, kind, payload):
        self.tick()
        if not self.matches(epoch, route):
            return False
        if (not integer(geometry) or geometry != self.geometry
                or not integer(seq) or seq != self.seq + 1
                or not valid_command(kind, payload, self.permissions, self.editor)
                or len(self.queue) >= 8):
            self.stop("failed")
            return False
        self.seq = seq
        self.last_activity = self.clock()
        self.queue.append(Command(self.generation, seq, kind, dict(payload), self.clock()))
        return True

    def next_command(self):
        self.tick()
        if not self.active or self.inflight is not None or not self.queue:
            return None
        command = self.queue.popleft()
        if self.clock() - command.received > .5:
            self.stop("timeout")
            return None
        if not valid_command(command.kind, command.payload, self.permissions, self.editor):
            self.stop("failed")
            return None
        self.inflight, self.dispatched = command, self.clock()
        return command

    def complete(self, command, status):
        if (not self.active or command is not self.inflight
                or command.generation != self.generation
                or status not in ("completed", "unsupported", "cancelled", "failed")):
            return None
        self.tick()
        if not self.active:
            return None
        ack = {"epoch": self.epoch, "route": self.route, "seq": command.seq, "status": status}
        self.inflight, self.dispatched = None, None
        if status != "completed":
            self.stop("interrupted" if status == "cancelled" else "failed")
        return ack

    def ping(self, epoch, route):
        self.tick()
        if not self.matches(epoch, route):
            return False
        self.last_activity = self.clock()
        return True

    def tick(self):
        if self.active and (self.clock() - self.last_activity >= 2
                            or (self.dispatched is not None and self.clock() - self.dispatched >= 1)):
            self.stop("timeout")

    def remote_stop(self, epoch, route):
        if not self.matches(epoch, route):
            return False
        self.stop("user")
        return True

    def stop(self, reason):
        self.active = False
        self.epoch = None
        self.permissions.clear()
        self.editor = None
        self.queue.clear()
        self.inflight = self.dispatched = None
        self.generation += 1
        self.reason = reason


class ReverseDesktopAdapter:
    """Serialised desktop-side adapter ready to attach to Link/Receiver for one Android peer.

    Manages ``reverse_ready`` offers, ``reverse_focus`` / ``reverse_accept`` /
    ``reverse_refuse`` negotiation, bounded ``reverse_input`` forwarding,
    500 ms ``reverse_ping`` keepalives, 2,000 ms ack watchdogs, 100 ms tick
    pacing, mutual exclusion with forward mobile input, and disconnect teardown.
    """

    def __init__(
        self,
        connection,
        *,
        peer_id,
        local_platform,
        peer_platform,
        local_caps,
        peer_caps,
        authenticated=True,
        send=None,
        clock=time.monotonic,
        sender_active=None,
        on_state_change=None,
        on_ack=None,
        on_stop=None,
    ):
        self.connection = connection
        self.peer_id = peer_id
        self.local_platform = local_platform
        self.peer_platform = peer_platform
        self.local_caps = tuple(local_caps) if isinstance(local_caps, (list, tuple, set, frozenset)) else ()
        self.peer_caps = tuple(peer_caps) if isinstance(peer_caps, (list, tuple, set, frozenset)) else ()
        self.authenticated = authenticated is True
        self._send = send
        self.clock = clock
        self._sender_active = sender_active
        self._on_state_change = on_state_change
        self._on_ack = on_ack
        self._on_stop = on_stop

        self._lock = threading.RLock()
        self._state = "idle"
        self._ready_offer = None
        self._epoch = None
        self._geometry = None
        self._permissions = frozenset()
        self._used_epochs = set()
        self._route = 0
        self._seq = 0
        self._pending = deque()
        self._focus_sent_at = None
        self._last_tx = None
        self._last_tick = None
        self._tick_count = 0
        self.reason = None
        self.refuse_reason = None

    @property
    def eligible(self):
        return (
            self.authenticated is True
            and self.local_platform in DESKTOP_PLATFORMS
            and self.peer_platform == "android"
            and valid_capabilities(self.local_caps)
            and valid_capabilities(self.peer_caps)
            and CAPABILITY in self.local_caps
            and CAPABILITY in self.peer_caps
        )

    @property
    def state(self):
        with self._lock:
            return self._state

    @property
    def active(self):
        with self._lock:
            return self._state == "active"

    @property
    def ready_offer(self):
        with self._lock:
            return self._ready_offer

    @property
    def epoch(self):
        with self._lock:
            return self._epoch

    @property
    def geometry(self):
        with self._lock:
            return self._geometry

    @property
    def permissions(self):
        with self._lock:
            return self._permissions

    @property
    def route(self):
        with self._lock:
            return self._route

    @property
    def pending_count(self):
        with self._lock:
            return len(self._pending)

    @property
    def last_tick(self):
        with self._lock:
            return self._last_tick

    @property
    def tick_count(self):
        with self._lock:
            return self._tick_count

    def _is_sender_active(self):
        if self._sender_active is None:
            return False
        try:
            return bool(self._sender_active())
        except Exception:
            return True

    def _emit(self, message):
        if self._send is None:
            return False
        try:
            result = self._send(message)
            return result is not False
        except Exception:
            return False

    def _notify_state(self):
        if self._on_state_change is not None:
            self._on_state_change(self._state, self)

    def _clear_session_locked(self, *, new_state, reason):
        self._state = new_state
        self._ready_offer = None
        self._epoch = None
        self._geometry = None
        self._permissions = frozenset()
        self._pending.clear()
        self._focus_sent_at = None
        self._last_tx = None
        self.reason = reason

    def may_send(self, message):
        """Return True if ``message`` is a valid outbound desktop frame for this session."""
        with self._lock:
            if self._state == "disconnected" or not self.eligible:
                return False
            parsed = parse_wire_message(message)
            if parsed is None:
                return False
            msg_type, data = parsed
            if msg_type not in (MSG_REVERSE_FOCUS, MSG_REVERSE_INPUT, MSG_REVERSE_PING, MSG_REVERSE_STOP):
                return False
            if self._epoch is None or data["epoch"] != self._epoch or data["route"] != self._route:
                return False
            if msg_type == MSG_REVERSE_FOCUS:
                return (
                    self._state == "focusing"
                    and self._geometry is not None
                    and data["geometry"] == self._geometry.revision
                )
            if msg_type == MSG_REVERSE_STOP:
                return self._state in ("focusing", "active")
            if self._state != "active":
                return False
            if msg_type == MSG_REVERSE_PING:
                return True
            return (
                self._geometry is not None
                and data["geometry"] == self._geometry.revision
                and valid_sender_command(data["kind"], data["payload"], self._permissions)
            )

    def receive(self, message, *, raw_bytes=None):
        with self._lock:
            if self._state == "disconnected" or not self.eligible:
                return False
            parsed = parse_wire_message(message, raw_bytes=raw_bytes)
            if parsed is None:
                return False
            msg_type, data = parsed
            now = self.clock()

            if msg_type == MSG_REVERSE_READY:
                if self._state in ("focusing", "active"):
                    return False
                epoch = data["epoch"]
                if epoch in self._used_epochs:
                    return False
                self._used_epochs.add(epoch)
                offer = ReadyOffer(
                    epoch=epoch,
                    permissions=data["permissions"],
                    geometry=data["geometry"],
                    received_at=now,
                )
                self._ready_offer = offer
                self._epoch = offer.epoch
                self._geometry = offer.geometry
                self._permissions = offer.permissions
                self._state = "ready"
                self.reason = None
                self.refuse_reason = None
                self._notify_state()
                return True

            if msg_type == MSG_REVERSE_ACCEPT:
                if (self._state != "focusing" or data["epoch"] != self._epoch
                        or data["route"] != self._route
                        or self._geometry is None
                        or data["geometry"] != self._geometry.revision):
                    return False
                if self._is_sender_active():
                    self._stop_locked("interrupted", send_remote=True)
                    return False
                self._state = "active"
                self._seq = 0
                self._pending.clear()
                self._focus_sent_at = None
                self._last_tx = now
                self._notify_state()
                return True

            if msg_type == MSG_REVERSE_REFUSE:
                if (self._state != "focusing" or data["epoch"] != self._epoch
                        or data["route"] != self._route):
                    return False
                why = data["why"]
                self.refuse_reason = why
                self._clear_session_locked(new_state="idle", reason="refused")
                if self._on_stop is not None:
                    self._on_stop(why)
                self._notify_state()
                return True

            if msg_type == MSG_REVERSE_ACK:
                if (self._state != "active" or data["epoch"] != self._epoch
                        or data["route"] != self._route):
                    return False
                self._tick_locked(now)
                if self._state != "active":
                    return False
                seq = data["seq"]
                status = data["status"]
                if not self._pending or self._pending[0].seq != seq:
                    self._stop_locked("failed", send_remote=True)
                    return False
                self._pending.popleft()
                if self._on_ack is not None:
                    self._on_ack(seq, status)
                if status != "completed":
                    stop_reason = "interrupted" if status == "cancelled" else "failed"
                    self._stop_locked(stop_reason, send_remote=False)
                return True

            if msg_type == MSG_REVERSE_STOP:
                if (self._state not in ("focusing", "active")
                        or data["epoch"] != self._epoch
                        or data["route"] != self._route):
                    return False
                self._stop_locked(data["reason"], send_remote=False)
                return True

            return False

    def request_focus(self):
        with self._lock:
            if (self._state != "ready" or self._ready_offer is None
                    or not self.eligible or self._is_sender_active()):
                return False
            if self._route >= MAX_INTEGER:
                return False
            offer = self._ready_offer
            next_route = self._route + 1
            msg = build_reverse_focus(offer.epoch, next_route, offer.geometry.revision)
            self._route = next_route
            self._ready_offer = None
            self._state = "focusing"
            self._focus_sent_at = self.clock()
            if not self._emit(msg):
                self._clear_session_locked(new_state="idle", reason="disconnect")
                self._notify_state()
                return False
            self._notify_state()
            return True

    def send_command(self, kind, payload):
        with self._lock:
            if self._state != "active" or not self.eligible:
                return None
            now = self.clock()
            self._tick_locked(now)
            if self._state != "active":
                return None
            if self._is_sender_active():
                self._stop_locked("interrupted", send_remote=True)
                return None
            if len(self._pending) >= MAX_QUEUE_DEPTH:
                return None
            if not valid_sender_command(kind, payload, self._permissions):
                return None
            if self._seq >= MAX_INTEGER:
                self._stop_locked("failed", send_remote=True)
                return None
            next_seq = self._seq + 1
            try:
                msg = build_reverse_input(
                    self._epoch, self._route, self._geometry.revision, next_seq, kind, payload
                )
            except ValueError:
                return None
            if not self._emit(msg):
                self._stop_locked("disconnect", send_remote=False)
                return None
            self._seq = next_seq
            self._last_tx = now
            self._pending.append(PendingCommand(next_seq, kind, dict(payload), now))
            return next_seq

    def send_point(self, x, y):
        return self.send_command("point", {"x": x, "y": y})

    def send_tap(self, x, y):
        return self.send_command("tap", {"x": x, "y": y})

    def send_long_press(self, x, y):
        return self.send_command("long_press", {"x": x, "y": y})

    def send_scroll(self, x, y, dx, dy):
        return self.send_command("scroll", {"x": x, "y": y, "dx": dx, "dy": dy})

    def send_text(self, value, editor):
        return self.send_command("text", {"text": value, "editor": editor})

    def send_navigate(self, action):
        return self.send_command("navigate", {"action": action})

    def send_clipboard_write(self, value):
        return self.send_command("clipboard_write", {"text": value})

    def tick(self):
        with self._lock:
            if self._state == "disconnected":
                return False
            now = self.clock()
            return self._tick_locked(now)

    def _tick_locked(self, now):
        self._last_tick = now
        self._tick_count += 1
        if self._state in ("focusing", "active") and self._is_sender_active():
            self._stop_locked("interrupted", send_remote=True)
            return False
        if self._state == "focusing":
            if self._focus_sent_at is not None and now - self._focus_sent_at >= ACK_TIMEOUT_SECONDS:
                self._stop_locked("timeout", send_remote=True)
            return False
        if self._state != "active":
            return False
        if self._pending and now - self._pending[0].sent_at >= ACK_TIMEOUT_SECONDS:
            self._stop_locked("timeout", send_remote=True)
            return False
        if self._last_tx is None or now - self._last_tx >= PING_INTERVAL_SECONDS:
            msg = build_reverse_ping(self._epoch, self._route)
            if not self._emit(msg):
                self._stop_locked("disconnect", send_remote=False)
                return False
            self._last_tx = now
        return True

    def stop(self, reason="user"):
        with self._lock:
            if self._state == "disconnected":
                return False
            safe_reason = reason if reason in STOP_REASONS else "failed"
            had_session = self._state in ("ready", "focusing", "active")
            send_remote = self._state in ("focusing", "active")
            self._stop_locked(safe_reason, send_remote=send_remote, notify_if_idle=False)
            return had_session

    def _stop_locked(self, reason, *, send_remote, notify_if_idle=True):
        had_session = self._state in ("ready", "focusing", "active")
        epoch = self._epoch
        route = self._route
        if send_remote and epoch is not None and integer(route):
            try:
                self._emit(build_reverse_stop(epoch, route, reason))
            except ValueError:
                pass
        if self._state != "disconnected":
            self._clear_session_locked(new_state="idle", reason=reason)
        if had_session or notify_if_idle:
            if self._on_stop is not None:
                self._on_stop(reason)
            self._notify_state()

    def disconnect(self):
        with self._lock:
            if self._state == "disconnected":
                return
            had_session = self._state in ("ready", "focusing", "active")
            self._clear_session_locked(new_state="disconnected", reason="disconnect" if had_session else self.reason)
            if had_session and self._on_stop is not None:
                self._on_stop("disconnect")
            self._notify_state()


class ReverseReceiverAdapter:
    """Serialised wire adapter wrapping ``ReverseSession`` for receiver-side testing/integration."""

    def __init__(
        self,
        connection,
        *,
        clock=time.monotonic,
        send=None,
        sender_active=None,
        on_dispatch=None,
        on_stop=None,
    ):
        self.session = ReverseSession(connection, clock)
        self._send = send
        self._sender_active = sender_active
        self._on_dispatch = on_dispatch
        self._on_stop = on_stop
        self._lock = threading.RLock()
        self._geometry = None
        self._disconnected = False
        self._last_tick = None
        self._tick_count = 0

    @property
    def active(self):
        with self._lock:
            return self.session.active

    @property
    def geometry(self):
        with self._lock:
            return self._geometry

    @property
    def last_tick(self):
        with self._lock:
            return self._last_tick

    @property
    def tick_count(self):
        with self._lock:
            return self._tick_count

    def _is_sender_active(self):
        if self._sender_active is None:
            return False
        try:
            return bool(self._sender_active())
        except Exception:
            return True

    def _emit(self, message):
        if self._send is None or self._disconnected:
            return False
        try:
            result = self._send(message)
            return result is not False
        except Exception:
            return False

    def publish_ready(
        self,
        *,
        peer_platform,
        local_platform="android",
        api=MIN_ANDROID_API,
        local_caps=(CAPABILITY,),
        peer_caps=(CAPABILITY,),
        authenticated=True,
        service=True,
        unlocked=True,
        interactive=True,
        local_authorised=True,
        sender_active=False,
        permissions,
        geometry,
        epoch=None,
    ):
        with self._lock:
            if self._disconnected:
                return False
            effective_sender_active = sender_active or self._is_sender_active()
            geom = geometry if isinstance(geometry, ReverseGeometry) else ReverseGeometry.from_dict(geometry)
            if geom is None or not geom.valid:
                return False
            chosen_epoch = secrets.token_hex(16) if epoch is None else epoch
            if not self.session.ready(
                peer_platform=peer_platform,
                local_platform=local_platform,
                api=api,
                local_caps=local_caps,
                peer_caps=peer_caps,
                authenticated=authenticated,
                service=service,
                unlocked=unlocked,
                interactive=interactive,
                local_authorised=local_authorised,
                sender_active=effective_sender_active,
                permissions=permissions,
                geometry=geom.revision,
                epoch=chosen_epoch,
            ):
                return False
            self._geometry = geom
            msg = build_reverse_ready(chosen_epoch, sorted(self.session.permissions), geom)
            if not self._emit(msg):
                self.session.stop("disconnect")
                self._geometry = None
                return False
            return True

    def set_editor(self, editor_generation):
        with self._lock:
            self.session.editor = editor_generation

    def receive(self, message, *, raw_bytes=None):
        with self._lock:
            if self._disconnected:
                return False
            parsed = parse_wire_message(message, raw_bytes=raw_bytes)
            if parsed is None:
                return False
            msg_type, data = parsed

            if msg_type == MSG_REVERSE_FOCUS:
                epoch = data["epoch"]
                route = data["route"]
                geometry = data["geometry"]
                if self.session.active or self._is_sender_active():
                    self._emit(build_reverse_refuse(epoch, route, "busy"))
                    return False
                if self.session.epoch is None:
                    self._emit(build_reverse_refuse(epoch, route, "unavailable"))
                    return False
                if not self.session.focus(epoch, route, geometry):
                    self._emit(build_reverse_refuse(epoch, route, "stale"))
                    return False
                if not self._emit(build_reverse_accept(epoch, route, geometry)):
                    self.session.stop("disconnect")
                    return False
                return True

            if msg_type == MSG_REVERSE_INPUT:
                was_active = self.session.active
                prev_epoch = self.session.epoch
                prev_route = self.session.route
                ok = self.session.enqueue(
                    epoch=data["epoch"],
                    route=data["route"],
                    geometry=data["geometry"],
                    seq=data["seq"],
                    kind=data["kind"],
                    payload=data["payload"],
                )
                if not ok:
                    if was_active and not self.session.active and prev_epoch is not None and integer(prev_route):
                        reason = self.session.reason if self.session.reason in STOP_REASONS else "failed"
                        self._emit(build_reverse_stop(prev_epoch, prev_route, reason))
                        if self._on_stop is not None:
                            self._on_stop(reason)
                    return False
                self._drain_locked()
                return True

            if msg_type == MSG_REVERSE_PING:
                was_active = self.session.active
                prev_epoch = self.session.epoch
                prev_route = self.session.route
                ok = self.session.ping(data["epoch"], data["route"])
                if not ok and was_active and not self.session.active and prev_epoch is not None and integer(prev_route):
                    reason = self.session.reason if self.session.reason in STOP_REASONS else "timeout"
                    self._emit(build_reverse_stop(prev_epoch, prev_route, reason))
                    if self._on_stop is not None:
                        self._on_stop(reason)
                return ok

            if msg_type == MSG_REVERSE_STOP:
                ok = self.session.remote_stop(data["epoch"], data["route"])
                if ok:
                    self.session.reason = data["reason"]
                    if self._on_stop is not None:
                        self._on_stop(data["reason"])
                return ok

            return False

    def _drain_locked(self):
        was_active = self.session.active
        prev_epoch = self.session.epoch
        prev_route = self.session.route
        command = self.session.next_command()
        if command is None:
            if was_active and not self.session.active and prev_epoch is not None and integer(prev_route):
                reason = self.session.reason if self.session.reason in STOP_REASONS else "failed"
                self._emit(build_reverse_stop(prev_epoch, prev_route, reason))
                if self._on_stop is not None:
                    self._on_stop(reason)
            return None
        if self._on_dispatch is not None:
            self._on_dispatch(command)
        return command

    def drain(self):
        with self._lock:
            if self._disconnected:
                return None
            return self._drain_locked()

    def complete(self, command, status):
        with self._lock:
            if self._disconnected:
                return None
            prev_epoch = self.session.epoch
            prev_route = self.session.route
            was_active = self.session.active
            ack = self.session.complete(command, status)
            if ack is None:
                if was_active and not self.session.active and prev_epoch is not None and integer(prev_route):
                    reason = self.session.reason if self.session.reason in STOP_REASONS else "timeout"
                    self._emit(build_reverse_stop(prev_epoch, prev_route, reason))
                    if self._on_stop is not None:
                        self._on_stop(reason)
                return None
            self._emit(build_reverse_ack(ack["epoch"], ack["route"], ack["seq"], ack["status"]))
            if status != "completed":
                reason = self.session.reason if self.session.reason in STOP_REASONS else "failed"
                self._emit(build_reverse_stop(ack["epoch"], ack["route"], reason))
                if self._on_stop is not None:
                    self._on_stop(reason)
            else:
                self._drain_locked()
            return ack

    def tick(self):
        with self._lock:
            if self._disconnected:
                return False
            self._last_tick = self.session.clock()
            self._tick_count += 1
            was_active = self.session.active
            prev_epoch = self.session.epoch
            prev_route = self.session.route
            if was_active and self._is_sender_active():
                self.session.stop("interrupted")
                if prev_epoch is not None and integer(prev_route):
                    self._emit(build_reverse_stop(prev_epoch, prev_route, "interrupted"))
                if self._on_stop is not None:
                    self._on_stop("interrupted")
                return False
            self.session.tick()
            if was_active and not self.session.active and prev_epoch is not None and integer(prev_route):
                reason = self.session.reason if self.session.reason in STOP_REASONS else "timeout"
                self._emit(build_reverse_stop(prev_epoch, prev_route, reason))
                if self._on_stop is not None:
                    self._on_stop(reason)
            return self.session.active

    def stop(self, reason="user"):
        with self._lock:
            if self._disconnected:
                return
            safe_reason = reason if reason in STOP_REASONS else "failed"
            was_active = self.session.active
            prev_epoch = self.session.epoch
            prev_route = self.session.route
            self.session.stop(safe_reason)
            if was_active and prev_epoch is not None and integer(prev_route):
                self._emit(build_reverse_stop(prev_epoch, prev_route, safe_reason))
                if self._on_stop is not None:
                    self._on_stop(safe_reason)

    def disconnect(self):
        with self._lock:
            if self._disconnected:
                return
            was_active = self.session.active or self.session.epoch is not None
            self._disconnected = True
            self.session.stop("disconnect")
            self._geometry = None
            if was_active and self._on_stop is not None:
                self._on_stop("disconnect")


class ReverseInputService:
    """Multi-connection desktop service ready to attach to ``core/receiver.py`` / ``core/link.py``.

    Owns one ``ReverseDesktopAdapter`` per authenticated connection identity and
    runs an optional 100 ms watchdog ticker thread that shuts down cleanly.
    """

    def __init__(self, *, local_platform, clock=time.monotonic, tick_interval=TICK_INTERVAL_SECONDS):
        if local_platform not in DESKTOP_PLATFORMS:
            raise ValueError(f"Unsupported desktop platform: {local_platform!r}")
        if not number(tick_interval, 0.005, TICK_INTERVAL_SECONDS):
            raise ValueError("tick_interval must be between 5 ms and 100 ms")
        self.local_platform = local_platform
        self.clock = clock
        self.tick_interval = float(tick_interval)
        self._lock = threading.RLock()
        self._adapters = {}
        self._stop_event = threading.Event()
        self._ticker = None

    def attach(
        self,
        connection,
        peer_id,
        *,
        peer_platform,
        local_caps,
        peer_caps,
        send,
        authenticated=True,
        sender_active=None,
        on_state_change=None,
        on_ack=None,
        on_stop=None,
    ):
        adapter = ReverseDesktopAdapter(
            connection,
            peer_id=peer_id,
            local_platform=self.local_platform,
            peer_platform=peer_platform,
            local_caps=local_caps,
            peer_caps=peer_caps,
            authenticated=authenticated,
            send=send,
            clock=self.clock,
            sender_active=sender_active,
            on_state_change=on_state_change,
            on_ack=on_ack,
            on_stop=on_stop,
        )
        if not adapter.eligible:
            return None
        with self._lock:
            prior = self._adapters.pop(connection, None)
            if prior is not None:
                prior.disconnect()
            self._adapters[connection] = adapter
        return adapter

    def attach_link(
        self,
        link,
        *,
        connection=None,
        send=None,
        authenticated=True,
        sender_active=None,
        on_state_change=None,
        on_ack=None,
        on_stop=None,
    ):
        """Attach a ``Link`` / ``LinkResponder`` peer link directly using its negotiated metadata."""
        conn_id = connection if connection is not None else getattr(link, "session", None)
        if conn_id is None:
            conn_id = secrets.token_hex(16)
        local_caps = getattr(link, "own_caps", getattr(link, "_own_caps", ()))
        peer_caps = getattr(link, "caps", getattr(link, "_caps", ()))
        post = send if send is not None else getattr(link, "post", None)
        return self.attach(
            conn_id,
            getattr(link, "peer_id", None),
            peer_platform=getattr(link, "peer_platform", ""),
            local_caps=local_caps,
            peer_caps=peer_caps,
            send=post,
            authenticated=authenticated,
            sender_active=sender_active,
            on_state_change=on_state_change,
            on_ack=on_ack,
            on_stop=on_stop,
        )

    def detach(self, connection):
        with self._lock:
            adapter = self._adapters.pop(connection, None)
        if adapter is not None:
            adapter.disconnect()

    def adapter(self, connection):
        with self._lock:
            return self._adapters.get(connection)

    def adapter_for_peer(self, peer_id):
        with self._lock:
            for item in self._adapters.values():
                if item.peer_id == peer_id:
                    return item
        return None

    def connections(self):
        with self._lock:
            return tuple(self._adapters.keys())

    def may_send(self, connection, message):
        with self._lock:
            adapter = self._adapters.get(connection)
        if adapter is None:
            return False
        return adapter.may_send(message)

    def receive(self, connection, message, *, raw_bytes=None):
        with self._lock:
            adapter = self._adapters.get(connection)
        if adapter is None:
            return False
        return adapter.receive(message, raw_bytes=raw_bytes)

    def tick(self):
        with self._lock:
            items = list(self._adapters.values())
        for item in items:
            try:
                item.tick()
            except Exception:
                # One adapter's failing callback must not starve the other watchdogs
                # or end the ticker thread that enforces every timeout.
                pass

    def start(self):
        with self._lock:
            if self._ticker is not None and self._ticker.is_alive():
                return
            self._stop_event.clear()
            self._ticker = threading.Thread(
                target=self._run_ticker,
                name="Beamer-reverse-input-tick",
                daemon=True,
            )
            self._ticker.start()

    def _run_ticker(self):
        while not self._stop_event.wait(self.tick_interval):
            self.tick()

    def stop(self):
        with self._lock:
            ticker = self._ticker
            self._ticker = None
            self._stop_event.set()
        if ticker is not None and ticker.is_alive() and ticker is not threading.current_thread():
            ticker.join(timeout=2.0)

    def close(self):
        self.stop()
        with self._lock:
            items = list(self._adapters.values())
            self._adapters.clear()
        for item in items:
            try:
                item.disconnect()
            except Exception:
                pass
