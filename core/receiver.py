"""The responder: the listener every machine runs for the links its peers open to it.
`LinkResponder` speaks wire version 6 (WIRE.md) for any number of peers. Incoming keyboard
and pointer leases can be independent; the default remains one owner at a time."""

import collections
import copy
import functools
import hmac
import ipaddress
import logging
import selectors
import socket
import sys
import threading
import time
from enum import Enum
from typing import Callable, Optional, Tuple

from . import return_edge as crossing
from . import drawn
from . import peerlist
from . import portable_runtime
from . import feature_flags
from . import idle_quiet
from . import cursor_motion
from . import protocol
from . import node_authority
from . import key_routes
from . import media_key_policy
from .i18n import N_, tr, trc
from .response_time import ResponseTime
from .link_timing import LinkTiming
from . import phone_layout
from . import pointer_style
from . import beam_wire
from . import portal_wire, setup_once
from . import picture_in_picture as pip
from . import screen_ink
from . import reverse_desktop
from . import reverse_input
from .reverse_input import CAPABILITY as REVERSE_CAPABILITY
from .beam_link import BeamClient
from . import desktop_context_wire as context_wire
from . import disk_usage
from . import desktop_shortcuts_wire as shortcuts_wire
from . import clipboard as clipboard_core
from . import keyboard_sync
from .owner import input_category


LOGGER = logging.getLogger(__name__)
# The longest an idle link goes without an ACK, so the initiator's watchdog keeps
# seeing a heartbeat when nothing is being typed.
ACK_IDLE_SECONDS = 0.4
# How long an ACK waits after input arrives, batching a burst into one reply.
# A per-event ACK at ~100Hz mouse rates would roughly double the packet count;
# 15ms caps it near 66/s while keeping the round trip the Mac reports honest,
# which a 400ms timer did not -- every reading carried up to 400ms of waiting
# that was never network latency.
ACK_COALESCE_SECONDS = 0.015
CURSOR_SLOW_LIMIT = 3
LOCK_CHECK_SECONDS = 0.5
INJECTION_ERROR_STATUS_INTERVAL_SECONDS = 5.0
SLOW_INJECTION_SECONDS = 0.25
SLOW_INJECTION_LOG_INTERVAL_SECONDS = 1.0
CLIPBOARD_RETRY_ATTEMPTS = 20
CLIPBOARD_RETRY_SECONDS = 0.05
CLIPBOARD_RETRY_WINDOW_SECONDS = 1.0
# Windows hands the port back only when whatever holds it lets go — WinNAT's
# dynamic reservations move on every reboot and can land on ours — so a bind
# that fails is waited out rather than ending the listener.
BIND_RETRY_SECONDS = 5.0
# Connections still inside the handshake. Each is bounded to HANDSHAKE_SECONDS as a whole,
# so a stranger holding these slots loses them within seconds, while the real peer's handshake
# takes milliseconds and always finds one free.
MAX_PENDING_CONNECTIONS = 4


def port_in_use(port):
    fixed = sys.platform == "darwin" or portable_runtime.enabled()
    text = (tr("Another app is using port {port}. Close that app. Beamer will try again.") if fixed else
            tr("Another app is using port {port}. In Computers, under Connection, choose More and change Local listening port."))
    return text.format(port=port)


class ServerState(Enum):
    STOPPED = "Stopped"
    WAITING = "Waiting"
    CONNECTED = "Connected"
    ERROR = "Error"


class InputScale:
    """This machine's own speed for the pointer and scroll arriving from the peer. The peer sends
    what its own acceleration made of the hand's movement, and this machine may accelerate it
    again, so how fast it feels here is a setting here. Fractions carry over between messages, so
    a slow movement at a low speed still moves. `reverse` turns the peer's scroll round."""

    MIN, MAX = 0.25, 4.0

    def __init__(self, pointer: float = 1.0, scroll: float = 1.0, reverse: bool = False) -> None:
        self.pointer = min(self.MAX, max(self.MIN, float(pointer)))
        self.scroll = min(self.MAX, max(self.MIN, float(scroll)))
        self.reverse = bool(reverse)
        self._carry = [0.0, 0.0]
        self._physical = (1.0, 1.0)

    def match_displays(self, source, target):
        from core.physical_displays import density
        source, target = density(source), density(target)
        gains = tuple(min(self.MAX, max(self.MIN, t / s)) for s, t in zip(source, target)) if source and target else (1.0, 1.0)
        if gains != self._physical:
            self._carry = [0.0, 0.0]
            self._physical = gains

    @property
    def motion_scale(self):
        return self.pointer * max(self._physical)

    def move(self, dx: int, dy: int) -> Tuple[int, int]:
        if self.pointer == 1.0 and self._physical == (1.0, 1.0):
            return dx, dy
        x = dx * self.pointer * self._physical[0] + self._carry[0]
        y = dy * self.pointer * self._physical[1] + self._carry[1]
        whole_x, whole_y = int(x), int(y)
        self._carry = [x - whole_x, y - whole_y]
        return whole_x, whole_y

    def wheel(self, dy, dx):
        if self.scroll == 1.0 and not self.reverse:
            return dy, dx
        sign = -1.0 if self.reverse else 1.0
        return dy * self.scroll * sign, dx * self.scroll * sign


def _close_socket(sock: Optional[socket.socket]) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


# The handshake's bounds, from the moment a connection is accepted (section 2).
PREAMBLE_SECONDS = 1.0
HANDSHAKE_SECONDS = 5.0
# How long an answer that ends a connection waits for the peer's bytes, so the answer is not lost to
# a reset; and how many such drains run at once. A drain holds no handshake slot, so under a flood
# of older peers the ones past the cap are closed without one rather than each costing a thread.
DRAIN_SECONDS = 1.0
MAX_DRAINS = 8
# Threads for connections not yet authenticated, drains included. A connection past it is closed at
# once, without a thread or a slot: a flood of connections must not become a flood of threads.
MAX_HANDSHAKE_THREADS = 32
# A displaced connection's thread lives until its preamble deadline, because shutting a socket
# down from another thread does not wake a blocked read on macOS. Each address may hold this many
# such threads; past it, its next connection is closed without a thread. One address opening
# forty silent connections a second otherwise filled all 32 and crowded every other peer out.
MAX_DISPLACED_PER_ADDRESS = 4
# A frame goes out in pieces of this, each bounded by the link's timeout, so a large clipboard to a
# slow but working peer keeps going while bytes move (section 3, liveness).
SEND_CHUNK = 64 * 1024
# No byte at all for this long ends a link (section 3, liveness).
LINK_READ_TIMEOUT_SECONDS = 2.5
# A send-home the owner does not obey within this ends its ownership by force, and after either the
# initiator is refused `sent_home` for SENT_HOME_SECONDS (section 4).
FORCED_END_SECONDS = 1.0
SENT_HOME_SECONDS = 5.0
IDLE_TAKEOVER_SECONDS = 3.0
# Frames waiting to go to one peer. A peer that stops reading is closed at this, rather than let a
# queue grow without end; it is well past anything a working link queues between two writes.
OUTBOX_LIMIT = 512
_AUDIO_TYPES = protocol.AUDIO_MESSAGE_TYPES
INBOX_LIMIT = 512
INBOX_BYTES = protocol.MAX_FRAME_BYTES
# The longest queued path still replayed one native move per sample near a wall or along a bent
# drag. A longer one means the link is behind, and replaying it costs more than the time it covers
# (GH15c: 1.5.10 fell seconds behind a 1000 Hz hand), so it goes as one move to its latest position.
MOTION_REPLAY_SAMPLES = 4
MOTION_REPLAY_SECONDS = 0.040
WALL_LOSS_PX = 8
WALL_SPLITS = 2
SLOW_MOVE_SECONDS = 0.010
VERY_SLOW_MOVE_SECONDS = 0.020

_HEADLESS_TYPES = frozenset({'headless_offer', 'headless_accept', 'headless_state', 'headless_feedback'})
_VIDEO_TYPES = frozenset({'video_offer', 'video_accept', 'video_state', 'video_feedback'})

ADMITTED = "admitted"
WRONG_ID = "wrong_id"
GONE = "gone"
IN_USE_OFF = "in_use_off"

_DROPPED_TEXT = frozenset(chr(code) for code in list(range(0x00, 0x20)) + list(range(0x7F, 0xA0))) - {"\n", "\t"}
_TEXT_KEYS = {"\n": "enter", "\t": "tab"}
_TEXT_MODIFIERS = frozenset({"ctrl", "ctrl_r", "alt", "alt_r", "cmd", "cmd_r", "shift", "shift_r"})
_POINTER_GESTURE_CHORDS = tuple(
    (("keydown", modifier, None), ("keydown", key, key if len(key) == 1 else None),
     ("keyup", key, key if len(key) == 1 else None), ("keyup", modifier, None))
    for modifier, key in (("cmd", "="), ("cmd", "-"), ("cmd", "["), ("cmd", "]"),
                          ("alt", "left"), ("alt", "right"))
) + tuple(
    (("keydown", "ctrl", None), ("scroll", direction, 0.0, "line"), ("keyup", "ctrl", None))
    for direction in (-1, 1)
)


def learnable_host(address, port) -> bool:
    """Whether a link from `address`, whose `hello` gave `port`, teaches the peer's `host`: never
    for a peer that accepts no links, nor from a loopback or link-local address (section 2)."""
    if port == 0:
        return False
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_link_local)



# A phone that offers control, or is being driven, needs its ReverseLink ticked often; any other
# Android link waits only for its own acks and probes.
REVERSE_TICK_SECONDS = 0.1
REVERSE_TICK_STATES = ("ready", "focusing", "active")


def reverse_ticking(reverse):
    """True while `reverse` (a ReverseLink or None) has a session or an offer to watch."""
    adapter = getattr(reverse, "adapter", None)
    return adapter is not None and getattr(adapter, "state", None) in REVERSE_TICK_STATES


def writer_wait(due, now, ticking):
    """How long the writer sleeps: until `due`, but at most REVERSE_TICK_SECONDS while ticking."""
    return min(due - now, REVERSE_TICK_SECONDS) if ticking else due - now

def ack_due(last_ack_at: float, pending_since: Optional[float], heartbeat: float = ACK_IDLE_SECONDS) -> float:
    """When the next `ack` goes, timed from the last (section 9): input dealt with 15 ms or more after
    it at once, input sooner 15 ms after it, and with none a heartbeat 0.4 seconds after it (2
    seconds on a quiet link)."""
    if pending_since is None:
        return last_ack_at + heartbeat
    return max(pending_since, last_ack_at + ACK_COALESCE_SECONDS)


def text_runs(text: str) -> list:
    """`text` as the injector types it (section 10): runs of characters, with each `\\n` and `\\t`
    its own run, and the other control characters dropped."""
    runs, current = [], []
    for char in text:
        if char in _TEXT_KEYS:
            if current:
                runs.append("".join(current))
                current = []
            runs.append(char)
        elif char not in _DROPPED_TEXT:
            current.append(char)
    if current:
        runs.append("".join(current))
    return runs


def _key_injector(link, injector):
    """The injector's call for a key from this link's peer. Between two machines that both say
    `caps_case`, each letter arrives in the case the sender's Caps Lock presses ask for (section
    7); an injector that would otherwise let this machine's own lock change that case has
    `inject_cased_key` for those keys. Any other pair's keys are typed as before the capability."""
    said = (getattr(link, "caps", None), getattr(link, "own_caps", None))
    both = all(isinstance(caps, (frozenset, set, list, tuple)) and protocol.CAPS_CASE_CAPABILITY in caps for caps in said)
    return (getattr(injector, "inject_cased_key", None) if both else None) or injector.inject_key


def corner_offset(corner: str, edge: str) -> float:
    """Where a corner zone lands the pointer on the edge it crosses: the end nearest the corner,
    0.0 for a top or left end and 1.0 for a bottom or right one (section 8)."""
    vertical, horizontal = corner.split("_")
    if edge in ("left", "right"):
        return 0.0 if vertical == "top" else 1.0
    return 0.0 if horizontal == "left" else 1.0


def _proportional_target_span(base_span, target_span, span):
    norm_target = crossing._normalised_span(target_span)
    if norm_target is None or base_span is None:
        return target_span
    width = base_span[1] - base_span[0]
    if width <= 1e-12:
        return target_span
    ratio = (norm_target[1] - norm_target[0]) / width
    return [
        round(norm_target[0] + (span[0] - base_span[0]) * ratio, 6),
        round(norm_target[0] + (span[1] - base_span[0]) * ratio, 6),
    ]


def zone_models(zones, peers, allowed, resistance_px: int, notch_span=None, *, seam_distance=None,
                holds=None) -> list:
    """[(peer id, model)] for this machine's zones (section 8) that lead to a peer in `allowed`, at
    `resistance_px`, in the order they are checked: corners, then edges, then parts, then the notch.
    `peers` are the settings' peer entries, for each peer's `side`; `notch_span` is the Mac's
    `SpanEdge` span, and without it a notch zone is left out. Zones that are off, name no learnt
    peer, or do not fit their kind are left out."""
    sides = {}
    for peer in peers or ():
        ident = protocol.read_id(peer.get("id")) if isinstance(peer, dict) else None
        if ident is not None and peer.get("in_use", True) is True and peer.get("port") != 0:
            sides[ident] = peer.get("side")
    resolved_holds = crossing.normalise_holds(holds, zones=zones)
    found = {"corner": [], "edge": [], "part": [], "notch": []}
    for zone in zones or ():
        if not isinstance(zone, dict) or zone.get("off") is True or crossing.is_hold_zone(zone):
            continue
        peer = protocol.read_id(zone.get("peer"))
        if peer is None or peer not in allowed or peer not in sides:
            continue
        kind = zone.get("kind")
        side = zone.get("side", sides.get(peer))
        display = zone.get("display")
        target_display = zone.get("target_display")
        target_side = zone.get("target_side")
        contact_span = zone.get("contact_span")
        target_span = zone.get("target_span")
        norm_contact = crossing.normalise_contact_span(contact_span)
        if "contact_span" in zone and norm_contact is None:
            continue
        if display is not None and (not isinstance(display, str) or not display or not display.isascii()):
            continue
        if side not in crossing.EDGES and kind in ("edge", "part"):
            continue
        threshold = (seam_distance(display, zone["peer"], target_display)
                     if seam_distance is not None and kind in ("edge", "part") else resistance_px)
        created = []
        try:
            if kind == "edge" and side in crossing.EDGES:
                unconditional_gaps = [
                    list(h["contact_span"]) for h in resolved_holds
                    if h["kind"] == "edge" and h["side"] == side
                    and (h["display"] is None or h["display"] == display)
                ]
                scoped_holds = [
                    (h["display"], h["contact_span"]) for h in resolved_holds
                    if h["kind"] == "edge" and h["side"] == side
                    and display is None and h["display"] is not None
                ]
                if unconditional_gaps:
                    base_span = list(norm_contact) if norm_contact is not None else [0.0, 1.0]
                    kept = drawn.cut(base_span, unconditional_gaps)
                    for span in kept:
                        mapped_target = _proportional_target_span(base_span, target_span, span)
                        created.append(crossing.ReturnEdge(
                            side, threshold, display=display,
                            target_display=target_display, target_side=target_side,
                            contact_span=span, target_span=mapped_target,
                            held_spans=scoped_holds,
                        ))
                else:
                    created.append(crossing.ReturnEdge(
                        side, threshold, display=display,
                        target_display=target_display, target_side=target_side,
                        contact_span=contact_span, target_span=target_span,
                        held_spans=scoped_holds,
                    ))
            elif kind == "part" and side in crossing.EDGES and isinstance(zone.get("parts"), list):
                valid_parts = [part for part in zone["parts"] if isinstance(part, str) and part in crossing.PARTS]
                if not valid_parts:
                    continue
                unconditional_gaps = [
                    list(h["contact_span"]) for h in resolved_holds
                    if h["kind"] == "edge" and h["side"] == side
                    and (h["display"] is None or h["display"] == display)
                ]
                scoped_holds = [
                    (h["display"], h["contact_span"]) for h in resolved_holds
                    if h["kind"] == "edge" and h["side"] == side
                    and display is None and h["display"] is not None
                ]
                if unconditional_gaps:
                    if norm_contact is not None:
                        base_span = list(norm_contact)
                        for span in drawn.cut(base_span, unconditional_gaps):
                            if any(drawn.overlaps(span, drawn.third_span(part)) for part in valid_parts):
                                mapped_target = _proportional_target_span(base_span, target_span, span)
                                created.append(crossing.PartEdge(
                                    side, valid_parts, threshold, display=display,
                                    target_display=target_display, target_side=target_side,
                                    contact_span=span, target_span=mapped_target,
                                    held_spans=scoped_holds,
                                ))
                    elif display is None:
                        kept_parts = [part for part in valid_parts
                                      if drawn.cut(drawn.third_span(part), unconditional_gaps)]
                        if kept_parts:
                            created.append(crossing.PartEdge(
                                side, kept_parts, threshold, display=display,
                                target_display=target_display, target_side=target_side,
                                contact_span=None, target_span=target_span,
                                held_spans=[(None, tuple(gap)) for gap in unconditional_gaps] + scoped_holds,
                            ))
                    else:
                        for part in valid_parts:
                            for span in drawn.cut(drawn.third_span(part), unconditional_gaps):
                                created.append(crossing.PartEdge(
                                    side, [part], threshold, display=display,
                                    target_display=target_display, target_side=target_side,
                                    contact_span=span, target_span=target_span,
                                    held_spans=scoped_holds,
                                ))
                else:
                    created.append(crossing.PartEdge(
                        side, valid_parts, threshold, display=display,
                        target_display=target_display, target_side=target_side,
                        contact_span=contact_span, target_span=target_span,
                        held_spans=scoped_holds,
                    ))
            elif kind == "corner" and isinstance(zone.get("corner"), str) and zone.get("edge") in zone["corner"].split("_"):
                corner_name = zone["corner"]
                corner_edge = zone["edge"]
                matching_corner_holds = [
                    h for h in resolved_holds
                    if (h["kind"] == "corner" and h["corner"] == corner_name)
                    or (h["kind"] == "edge" and h["side"] == corner_edge and corner_name in h.get("corners", ()))
                ]
                if any(h["display"] is None or h["display"] == display for h in matching_corner_holds):
                    continue
                scoped_corner_displays = [
                    h["display"] for h in matching_corner_holds
                    if display is None and h["display"] is not None
                ]
                created.append(crossing.CornerPush(
                    corner_name, corner_edge, resistance_px, display=display,
                    target_display=target_display, target_side=target_side,
                    contact_span=contact_span, target_span=target_span,
                    held_displays=scoped_corner_displays,
                ))
            elif kind == "notch" and notch_span is not None:
                if any(h["kind"] == "notch" and (h["display"] is None or display is None or h["display"] == display)
                       for h in resolved_holds):
                    continue
                created.append(crossing.SpanEdge("top", notch_span, resistance_px))
            else:
                continue
        except ValueError:
            continue
        for model in created:
            if threshold != resistance_px:
                model.resistance_override = threshold
            found[kind].append((peer, model))
    return found["corner"] + found["edge"] + found["part"] + found["notch"]


@functools.lru_cache(maxsize=128)
def _key_id_of(token) -> bytes:
    return protocol.key_id(token)


def _entry_key_id(entry) -> Optional[bytes]:
    # Only for an entry made by pairing: a key id is an offline test of its token (section 2).
    return _key_id_of(entry["token"]) if protocol.linkable(entry) else None


class HandshakeSlots:
    """The connections still in their handshakes: at most `limit`, and one per address. Taking a
    slot for an address that holds one displaces that connection; taking one when all are held
    displaces the oldest. The caller closes what `take` returns. Not locked: the responder is."""

    def __init__(self, limit: int = MAX_PENDING_CONNECTIONS) -> None:
        self._limit = limit
        self._held = collections.OrderedDict()

    def take(self, host, connection):
        displaced = self._held.pop(host, None)
        if displaced is None and len(self._held) >= self._limit:
            _, displaced = self._held.popitem(last=False)
        self._held[host] = connection
        return displaced

    def free(self, host, connection) -> None:
        if self._held.get(host) is connection:
            del self._held[host]

    def __len__(self) -> int:
        return len(self._held)


_SNAPSHOT_THREAD = threading.local()


def snapshot_only_thread() -> None:
    """Marks the calling thread as one that must never wait: a low-level input hook, which Windows
    removes when it stalls. A book that can read from a snapshot gives this thread one."""
    _SNAPSHOT_THREAD.on = True


def on_snapshot_only_thread() -> bool:
    return getattr(_SNAPSHOT_THREAD, "on", False)


class PeerBook:
    """The peers list as the link reads and writes it: WIRE.md section 1's settings, through the
    app's own `load` (the settings as held in memory, a dict with `peers` and `zones`) and `save`
    (given a changed copy, which it writes atomically and keeps). `lock` is held around every
    read-check-write here; the app holds it too around its own changes to the peers, so an id
    learnt here and a peer removed there cannot cross. Neither the responder nor this ever takes
    the responder's lock while holding this one."""

    # The responder's lock, set by the responder. One lock order: this book's lock first, the
    # responder's second (the app holds this one while it asks the responder about its links), so
    # a read on a thread already holding the responder's lock must never wait for this one.
    outer_lock = None

    def __init__(self, load: Callable[[], dict], save: Callable[[dict], None], lock=None) -> None:
        self._load = load
        self._save = save
        self.lock = lock if lock is not None else threading.RLock()

    def peers(self) -> list:
        with self.lock:
            return copy.deepcopy(feature_flags.runtime_peers((self._load() or {}).get("peers") or []))

    def _read_only(self) -> dict:
        with self.lock:
            return self._load() or {}

    def group_input_allowed(self, peer) -> bool:
        if getattr(self, 'node_local_start_required', False):
            return False
        if not node_authority.input_allowed(self._read_only(), peer):
            return False
        from core.group_runtime import peer_text
        ident = peer_text(peer)
        entry = next((item for item in self.read() if item.get("id") == ident), None)
        if entry is None:
            return False
        runtime = getattr(self, "group_runtime", None)
        if runtime is not None and getattr(runtime, "blocked", lambda _: False)(ident):
            return False
        if not entry.get("group_id"):
            return True
        return runtime is not None and runtime.allowed(ident)

    def release_payload_allowed(self, peer, message, *, outgoing=False):
        return node_authority.release_allowed(self._read_only(), peer, message, outgoing=outgoing)

    def group_payload_allowed(self, peer, message, *, outgoing=False) -> bool:
        if (getattr(self, 'node_local_start_required', False)
                and message.get('type') not in ('node_mode', protocol.MSG_PING, protocol.MSG_ACK, 'bye')
                and not self.release_payload_allowed(peer, message, outgoing=outgoing)):
            return False
        if not node_authority.payload_allowed(self._read_only(), peer, message, outgoing=outgoing):
            return False
        from core.group_runtime import MESSAGE_TYPES, payload_allowed, peer_text
        ident = peer_text(peer)
        entry = next((item for item in self.read() if item.get("id") == ident), None)
        runtime = getattr(self, "group_runtime", None)
        kind = message.get("type") if isinstance(message, dict) else None
        control = kind in MESSAGE_TYPES or kind in (protocol.MSG_PING, protocol.MSG_ACCEPTS)
        if runtime is not None and getattr(runtime, "blocked", lambda _: False)(ident) and not control:
            return False
        if entry and entry.get("group_id"):
            if not control and (runtime is None or not runtime.allowed(ident)):
                return False
        return payload_allowed(entry, message, outgoing=outgoing)

    def read(self) -> list:
        """The peers for a caller that only reads them, the status tick's several looks a second:
        a new list over the settings' own entries, so a change to the list cannot reach a
        caller part-way through, but an entry is not a copy. Never change one; `peers()` is the copy."""
        with self.lock:
            return feature_flags.runtime_peers((self._load() or {}).get("peers") or [])

    def zones(self) -> list:
        """The zones as the settings hold them, a copy."""
        with self.lock:
            return copy.deepcopy(list((self._load() or {}).get("zones") or []))

    def store_paired(self, peer: str, ids: list) -> None:
        """Keep, with the entry whose id is `peer` (a `b64`), the ids it said it is paired with
        (`paired`, WIRE.md section 3); saved only when the list changed."""
        with self.lock:
            settings = copy.deepcopy(self._load() or {})
            entry = next((item for item in settings.get("peers") or [] if item.get("id") == peer), None)
            if entry is None or entry.get("paired_with") == ids:
                return
            entry["paired_with"] = list(ids)
            self._save(settings)

    def mark_dormant(self, token: str, reason: str) -> None:
        """Persist conclusive evidence that a peer no longer recognises this pairing."""
        if reason not in ("wrong_id", "forgotten"):
            raise ValueError("unknown dormant reason")
        with self.lock:
            settings = copy.deepcopy(self._load() or {})
            entry = next((item for item in settings.get("peers") or [] if item.get("token") == token), None)
            if entry is None or (entry.get("dormant") is True and entry.get("dormant_reason") == reason):
                return
            entry["dormant"] = True
            entry["dormant_reason"] = reason
            self._save(settings)

    def find(self, key_id: bytes) -> Optional[dict]:
        """The entry, a copy, whose token (one made by pairing) has `key_id`."""
        for entry in self.peers():
            found = _entry_key_id(entry)
            if found is not None and hmac.compare_digest(found, key_id):
                return entry
        return None

    def admit(self, key_id: bytes, own_id: bytes, peer_id: bytes, changes: dict):
        """Section 2's id checks for a link under `key_id` whose first frame named `peer_id`, and on
        success the entry's update from it, in one step under the lock: `(outcome, entry)`.
        WRONG_ID when `peer_id` is this machine's own or is not the entry's; GONE when no entry has
        the key id any longer; ADMITTED otherwise. `changes` and `linked` are applied and saved when
        they change anything."""
        with self.lock:
            settings = copy.deepcopy(self._load() or {})
            peers = settings.get("peers") or []
            entry = next((p for p in peers if _entry_key_id(p) is not None and hmac.compare_digest(_entry_key_id(p), key_id)), None)
            if entry is None or not feature_flags.phone_peer_allowed(entry):
                return GONE, None
            if peer_id == own_id or entry.get("id") != protocol.id_text(peer_id):
                return WRONG_ID, None
            if entry.get("in_use", True) is not True:
                return IN_USE_OFF, None
            before = copy.deepcopy(entry)
            was_dormant = entry.get("dormant") is True
            changes = dict(changes)
            # The role was fixed at pairing: a phone (port 0) stays a phone and a desktop stays a
            # desktop, whatever the hello claims, because the apps' gates are role gates and a
            # phone that said "macos, port 24820" was being saved as a desktop.
            # Keep the phone OS too: two hellos must not promote a paired iOS identity to Android.
            if (peerlist.is_phone(entry) != peerlist.is_phone({**entry, **changes})
                    or peerlist.is_phone(entry) and changes.get("platform", entry["platform"]) != entry["platform"]):
                changes.pop("port", None)
                changes.pop("platform", None)
            # Old entries have no provenance: preserve their selected interface rather than
            # letting discovery or a reverse link silently replace a cable address.
            if "host" in changes:
                if entry.get("host") and entry.get("host_pinned") is not False:
                    changes.pop("host")
                    changes.pop("port", None)
                elif changes["host"] and not entry.get("host"):
                    changes["host_pinned"] = False
            entry.update(changes)
            entry["linked"] = True
            entry.pop("dormant", None)
            entry.pop("dormant_reason", None)
            if was_dormant:
                from . import ways
                ways._turn_off_clashes(settings, entry, "this computer")
            if entry != before:
                self._save(settings)
            return ADMITTED, copy.deepcopy(entry)


def _is_outgoing_clipboard_frame(message) -> bool:
    if not isinstance(message, dict):
        return False
    kind = message.get("type")
    if kind == protocol.MSG_CLIPBOARD:
        return True
    if kind == clipboard_core.MESSAGE:
        data = message.get("data")
        return isinstance(data, dict) and data.get("kind") in ("offer", "chunk", "finish")
    return False


class _ContextDelivery:
    def __init__(self, generation, message):
        self.generation = generation
        self.message = message


class _Link:
    """One authenticated link an initiator opened to this machine. Read-ahead keeps motion current
    while its serving thread injects; its writer sends everything that goes out (the `outbox`) and
    the `ack`s when they are due, so nothing that holds the responder's lock ever waits on a
    socket."""

    def __init__(self, sock, session, peer_id, key_id, host, name, caps, own_id, own_caps, allow_drive,
                 platform="", port=None, ping_rtt=False, disk_usage_enabled=False, idle_quiet_enabled=False,
                 keyboard_sync_enabled=None) -> None:
        self.sock = sock
        self.quiet = idle_quiet.Quiet(idle_quiet_enabled, time.monotonic())
        self.timing = LinkTiming("inbound")
        self.peer_platform = platform  # the hello's: the Mac scales a PC's wheel lines by it
        self.key_refusals = peerlist.RefusalThrottle()
        self.session = session
        self.peer_id = peer_id
        self.key_id = key_id
        self.host = host
        self.name = name
        self.caps = frozenset(caps)
        self.own_id = own_id
        self.own_caps = frozenset(own_caps)
        self.keyboard_sync_enabled = (
            protocol.INPUT_LANGUAGE_CAPABILITY in self.own_caps
            if keyboard_sync_enabled is None
            else bool(keyboard_sync_enabled)
        )
        self.response_time_enabled = ping_rtt or "ping_rtt" in self.caps and "ping_rtt" in self.own_caps
        self.response_time = ResponseTime()
        self.peer_response_time = ResponseTime()
        self.next_response_probe = time.monotonic() + 1.0
        self.disk_usage_enabled = disk_usage_enabled
        self.disk_usage = disk_usage.PeerUsage()
        self.allow_drive = allow_drive
        self.platform = platform
        self.port = port
        self.beam_client = BeamClient(protocol.id_text(peer_id),
            capability=beam_wire.negotiated_capability(own_caps, caps))
        self.beam_sets = set()
        self.route = 0              # the last route accepted on this link
        self.visit_route = 0
        self.crossing_hold = False
        self.crossing_hold_request = 0
        self.crossing_hold_state = None
        self.held = {}              # ("key" or "button", name): `us`, what the owner holds down here
        self.category_held = {"keyboard": {}, "mouse": {}}
        self.pointer_gesture = []
        self.swallowed_keys = set()
        self.key_route_held = set()
        self.closed = threading.Event()
        self.cond = threading.Condition()
        self.outbox = collections.deque()
        self.bulk_outbox = collections.deque()
        self.inbox = collections.deque()
        self.inbox_bytes = 0
        self.read_done = False
        self.dealt = 0              # the highest seq dealt with
        self.dealt_at = 0.0
        self.pending_since = None   # when the first input not yet acknowledged was dealt with
        self.acked = 0
        self.last_ack_at = time.monotonic()
        self.input_error_at = float("-inf")  # when an injection error last reached the status
        self.slow_injection_at = float("-inf")
        self.incoming_moves_at = None
        self.incoming_move_last_at = None
        self.incoming_move_count = 0
        self.cursor_motion = cursor_motion.Motion()
        self.cursor_point = None
        self.cursor_safe = False
        self.cursor_unsettled_truth = None
        self.cursor_disabled = False
        self.cursor_overhead = 0.0
        self.cursor_slow = 0
        self.incoming_dx = 0
        self.incoming_dy = 0
        self.incoming_largest = 0
        self.context_generation = 0
        self.context_seq = 0
        self.reverse = None
        self.reverse_allowed = True

    @property
    def response_time_ms(self):
        if self.closed.is_set() or not self.response_time_enabled:
            return None
        return self.response_time.response_time_ms

    @property
    def response_jitter_ms(self):
        if self.closed.is_set() or not self.response_time_enabled:
            return None
        return self.response_time.jitter_ms

    @property
    def peer_response_time_ms(self):
        if self.closed.is_set() or not self.response_time_enabled:
            return None
        return self.peer_response_time.response_time_ms

    def file_frame_budget(self) -> int:
        if protocol.FILE_V2_CAPABILITY in self.caps and protocol.FILE_V2_CAPABILITY in self.own_caps:
            return protocol.FILE_V2_FRAME_BYTES
        return protocol.FILE_FRAME_BYTES

    def post(self, message: dict) -> bool:
        screen_frame = isinstance(message, dict) and message.get('type') == pip.MESSAGE and message.get('action') == 'frame'
        portal_frame = (isinstance(message, dict) and message.get('type') == portal_wire.MESSAGE
                        and message.get('data', {}).get('kind') in ('frame', 'reciprocal_frame'))
        bulk = isinstance(message, dict) and (message.get("type") == protocol.MSG_FILE or portal_frame or screen_frame)
        with self.cond:
            if self.closed.is_set():
                return False
            if screen_frame:
                for queued in tuple(self.bulk_outbox):
                    if queued.get('type') == pip.MESSAGE and queued.get('action') == 'frame':
                        self.bulk_outbox.remove(queued)
            if portal_frame:
                for queued in tuple(self.bulk_outbox):
                    if (queued.get('type') == portal_wire.MESSAGE
                            and queued.get('data', {}).get('kind') == message['data']['kind']):
                        self.bulk_outbox.remove(queued)
            if (isinstance(message, dict) and message.get("type") == protocol.MSG_IDENTIFY_SCREENS
                    and "identify_screens" not in self.caps):
                return True
            if len(self.outbox) + len(self.bulk_outbox) >= OUTBOX_LIMIT:
                LOGGER.warning("%s stopped reading; closing its link", self.name)
                self._close_locked()
                return False
            if bulk:
                self.bulk_outbox.append(message)
            else:
                self.outbox.append(message)
            self.timing.trace.event("enqueue", message)
            self.cond.notify_all()
            return True

    def discard_clipboard(self) -> None:
        """Drop queued outgoing clipboard frames without touching input, control, or file frames."""
        with self.cond:
            kept = collections.deque(
                message for message in self.outbox
                if not _is_outgoing_clipboard_frame(message)
            )
            if len(kept) != len(self.outbox):
                self.outbox = kept
                self.cond.notify_all()

    def real_message(self) -> None:
        """Anything but liveness, either way: a quiet link is back at the full rate. The writer is
        woken so a heartbeat or probe already scheduled at the quiet rate comes forward."""
        now = time.monotonic()
        if not self.quiet.enabled:
            return
        if not self.quiet.quiet(now):
            # The common case, every input event: only the time moves, which the writer reads
            # as one float, so no lock is taken.
            self.quiet.touch(now)
            return
        with self.cond:
            self.quiet.touch(now)
            self.next_response_probe = min(self.next_response_probe, now + 1.0)
            self.cond.notify_all()

    def wait_readable(self, began: float, poller) -> None:
        """Waits for the next frame's first byte on a quiet-capable link; raises socket.timeout
        once the silence that began at `began` is over (section 2, liveness). It wakes at least
        every LINK_READ_TIMEOUT_SECONDS to look again, because a real message this end sends
        meanwhile brings the deadline closer."""
        while not self.closed.is_set():
            left = self.quiet.silence_deadline(began, LINK_READ_TIMEOUT_SECONDS,
                                               idle_quiet.QUIET_RESPONDER_SILENCE_SECONDS) - time.monotonic()
            if left <= 0:
                raise socket.timeout("no byte within the link's silence limit")
            if poller.select(min(left, LINK_READ_TIMEOUT_SECONDS) + 0.001):
                return

    def receive(self, message, size: int) -> bool:
        motion = (protocol.read_input(message)
                  if isinstance(message, dict) and message.get("type") in (protocol.MSG_MOUSEMOVE, protocol.MSG_SCROLL)
                  else None)
        if idle_quiet.real(message):
            self.real_message()
        with self.cond:
            while not self.closed.is_set():
                if motion is not None and self.inbox:
                    merged = protocol.coalesce_mousemove(self.inbox[-1][0], message)
                    if merged is None:
                        merged = protocol.coalesce_scroll(self.inbox[-1][0], message)
                    if merged is not None:
                        added_size = len(protocol.dumps_message(merged)) - len(protocol.dumps_message(self.inbox[-1][0]))
                        if self.inbox_bytes + added_size <= INBOX_BYTES:
                            self.inbox[-1][0] = merged
                            self.inbox[-1][1] += added_size
                            self.inbox_bytes += added_size
                            return True
                if len(self.inbox) < INBOX_LIMIT and self.inbox_bytes + size <= INBOX_BYTES:
                    break
                self.cond.wait()
            if self.closed.is_set():
                return False
            item = [message, size, time.monotonic(), False]
            self.inbox.append(item)
            self.timing.trace.event("inbox_put", message, size=size)
            self.inbox_bytes += size
            self.cond.notify_all()
            if motion is None:
                # Focus changes ownership. Finish every control record before reading beyond it,
                # including the ownership check that precedes parsing a large clipboard frame.
                while not item[3] and not self.closed.is_set():
                    self.cond.wait()
            return not self.closed.is_set()

    def dealt_with(self, seq: int) -> None:
        with self.cond:
            if seq <= self.dealt:
                return
            now = time.monotonic()
            self.dealt, self.dealt_at = seq, now
            self.timing.trace.event("input_dealt", {"type": "ack", "data": {"seq": seq}})
            if self.pending_since is None:
                self.pending_since = now
            self.cond.notify_all()

    def close(self) -> None:
        with self.cond:
            self._close_locked()

    def _close_locked(self) -> None:
        self.closed.set()
        self.session.revoke_media()
        self.response_time.reset()
        self.peer_response_time.reset()
        self.cond.notify_all()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class LinkResponder:
    """Wire version 6's responder (WIRE.md sections 2 to 5, 9 and 10): accepts links from every
    paired peer on one port and keeps one link per peer id. By default one owner supplies all
    accepted input; independent sources allow separate keyboard and pointer leases. Nothing in
    it knows which platform it runs on; everything platform-shaped is handed in.

    - `book`: a PeerBook over the app's settings.
    - `identity()`: this machine as its `welcome` says it, a dict of `id` (16 bytes), `name`,
      `platform`, `app`, `caps` and optionally `hw`; read at each handshake.
    - `injector`, `desktop`, `clipboard`, `unlock`: the platform modules.
      The injector also needs `inject_text(chars)` for the `text` capability. The clipboard needs
      `get_contents()`, `set_contents(text, image)` and `change_stamp()`, a value that changes
      whenever the clipboard does; without it, a machine let go never sends its clipboard.
      `unlock` is Windows' lock-screen module, or None.
    - `hardware(host)`: this machine's address on the interface that reaches `host`, asked for each
      link's own address so the `welcome` gives every peer the address its wake-on-LAN must go to;
      without it, the `identity()`'s `hw` is sent as it stands.
    - `away()`: whether this machine's own input is on another machine (owner.Owner.away), which
      refuses a take as `busy`. Called under the responder's lock, so a plain read that never
      blocks. The app sets `away` before it sends a take and then reads `driven`; if that is true,
      a take here won the race and the app's input goes home.
    - `zones()`: this machine's zones as settings.json keeps them; `notch_span`: the Mac's notch
      span for SpanEdge, or None.
    - `available()`: optional desktop authority check; only True permits links. Any other result
      or an exception closes existing links and releases their held input.
      `max_frame_bytes` bounds encrypted input frames before their bodies are read, including
      the hello (also bounded by the protocol's own smaller hello limit).
    - `independent_sources()` and `input_sources()`: destination source policy, off by default;
      see `input_sources_changed()`. Existing focus `inputs` selects what a sender leases.

    Callbacks, each on a link's thread, never with the responder's lock held, each by peer id:
    `owner_callback(peer or None)` when ownership begins or ends, always in the order it did;
    `arrival_peer_callback(peer, edge, x, y, current)`, or the legacy `arrival_callback(edge, x, y)`,
    and `pressure_callback(edge, pressure, crossed, part)` for the crossing effects;
    `arrangement_callback(peer, {edge, set_at, by})`; `settings_callback(peer, data)`, only from a
    peer whose `caps` list `settings`; `identify_callback(peer, labels)` when both ends support
    screen identification; `paired_callback(peer, ids)`; `link_callback(peer, up)`; and
    `announce(peer)`, the messages to send once a link is up (section 3, announcements).
    `status_callback(state, detail)` takes ServerState.

    The app calls `peers_changed()` after every change to the peers (a removal closes that peer's
    links; `allow_drive` sends `accepts` and, turned off, ends that peer's ownership), `rearm()`
    after a change to the zones, and `send_home()` to send the owner home from here."""

    @property
    def beam_endpoint(self):
        return getattr(self, '_beam_endpoint', None)

    @beam_endpoint.setter
    def beam_endpoint(self, endpoint):
        if self.beam_endpoint is not None:
            self.beam_endpoint.unwatch(self.beam_changed)
        self._beam_endpoint = endpoint
        if endpoint is not None:
            self._sync_beam_peers(self._book.peers())
            endpoint.watch(self.beam_changed)

    def _sync_beam_peers(self, peers):
        if self.beam_endpoint is not None:
            self.beam_endpoint.store.reconcile_paired(
                peer['id'] for peer in peers if protocol.linkable(peer)
                and protocol.read_id(peer.get('id')) is not None)

    _secure_handover = None
    _input_blocked = None
    _blocked_take_callback = None
    _clipboard_send_epoch = 0
    _shared_pointer_provider = None
    shared_pointer_mode = False
    _keyboard_sync_provider = None
    _keyboard_sync = False
    _layout_switcher = None
    _owns_layout_switcher = False
    _keyboard_sync_notice_at = float("-inf")
    _key_notice = None
    _crossing_resistance_provider = None
    _screen_landing_provider = None
    _cursor_centering_provider = None
    cursor_centering = crossing.CURSOR_CENTERING_DEFAULT
    _centre_pointer_on_leave_provider = None
    centre_pointer_on_leave = crossing.CENTRE_POINTER_ON_LEAVE_DEFAULT

    def __init__(
        self,
        book: PeerBook,
        identity: Callable[[], dict],
        *,
        status_callback: Callable[[ServerState, str], None],
        injector=None,
        accessibility_granted=None,
        desktop=None,
        clipboard=None,
        clipboard_settings=None,
        clipboard_progress=None,
        clipboard_files=None,
        unlock=None,
        hardware: Optional[Callable[[str], Optional[str]]] = None,
        away: Optional[Callable[[], bool]] = None,
        zones: Optional[Callable[[], list]] = None,
        notch_span=None,
        owner_callback=None,
        arrival_callback=None,
        arrival_peer_callback=None,
        pressure_callback=None,
        arrangement_callback=None,
        settings_callback=None,
        group_callback=None,
        phone_layout_callback=None,
        pointer_style_callback=None,
        beam_endpoint=None,
        beam_callback=None,
        file_callback=None,
        file_drag_callback=None,
        desktop_action_callback=None,
        desk_power_callback=None,

        identify_callback=None,
        paired_callback=None,
        link_callback=None,
        announce=None,
        available=None,
        session_front=None,
        secure_handover=None,
        input_blocked=None,
        blocked_take_callback=None,
        local_motion=None,
        local_motion_enabled=None,
        max_frame_bytes=protocol.MAX_FRAME_BYTES,
        audio_service=None,
        independent_sources=None,
        input_sources=None,
        key_routes=None,
        key_route_sources=None,
        key_route_links=None,
        key_notice=None,

        headless_service=None,
        listener=None,
        portal_peek_service=None,
        screen_view_service=None,
        app_beam_service=None,
        video_service=None,
        screen_stream_service=None,
        media_keys_allowed=None,
        media_setup=None,
        media_keys_send_allowed=None,
        media_keys_follow_pointer=None,
        media_grants_allowed=None,
        shortcuts_provider=None,
        server_endpoint=None,
        gamepad_factory=None,
        cursor_concealment=None,
        response_time_callback=None,
        shared_pointer=None,
        shared_focus_callback=None,
        keyboard_sync=None,
        layout_switcher=None,
        cursor_centering=None,
        centre_pointer_on_leave=None,
        reverse_enabled=False,
        reverse_changed=None,
        reverse_message=None,
        reverse_status=None,
    ) -> None:
        self._reverse_enabled = reverse_enabled
        self._reverse_changed = reverse_changed or (lambda link, ready: None)
        self._reverse_message = reverse_message or (lambda link, message: None)
        # A phone's Mobile row changed (an offer came, was accepted, stopped): for a page to redraw.
        self._reverse_status = reverse_status or (lambda link: None)
        self._book = book
        self.server_endpoint = server_endpoint
        self._shortcuts_provider = shortcuts_provider
        self._audio_service = audio_service
        self._headless_service = headless_service
        self._portal_peek_service = portal_peek_service
        self._screen_view_service = screen_view_service
        if screen_view_service is not None:
            screen_view_service.set_consent_callback(self._screen_consent)
        self._app_beam_service = app_beam_service
        self._video_service = video_service
        self._screen_stream_service = screen_stream_service
        if screen_stream_service is not None:
            screen_stream_service.set_consent_callback(self._screen_consent)
        self._identity = identity
        self.beam_endpoint = beam_endpoint
        self._beam_callback = beam_callback
        self._status_callback = status_callback
        self._injector = injector
        self._accessibility_granted = accessibility_granted
        self._session_front = session_front
        self._gamepad_factory = gamepad_factory
        self._gamepad = None
        self._gamepad_failed = set()
        self._desktop = desktop
        self._clipboard = clipboard
        self._clipboard_settings_provider = clipboard_settings or (lambda: {})
        self._unlock = unlock
        self._hardware = hardware
        self._available = available
        self._secure_handover = secure_handover
        self._input_blocked = input_blocked
        self._blocked_take_callback = blocked_take_callback
        self.local_motion = local_motion
        self.cursor_concealment = cursor_concealment or (lambda: False)
        self.local_motion_enabled = local_motion_enabled
        if type(max_frame_bytes) is not int or not protocol.MIN_FRAME_BYTES <= max_frame_bytes <= protocol.MAX_FRAME_BYTES:
            raise ValueError("invalid frame limit")
        self._max_frame_bytes = max_frame_bytes
        self._away = away or (lambda: False)
        self._shared_pointer_provider = shared_pointer if callable(shared_pointer) else None
        self.shared_pointer_mode = bool(shared_pointer) if not callable(shared_pointer) else False
        self._shared_drivers = {}
        self._keyboard_sync_provider = keyboard_sync if callable(keyboard_sync) else None
        self._keyboard_sync = bool(keyboard_sync) if not callable(keyboard_sync) else False
        self._layout_switcher = layout_switcher
        self._owns_layout_switcher = False
        self._keyboard_sync_notice_at = float("-inf")
        self._cursor_centering_provider = cursor_centering if callable(cursor_centering) else None
        self.cursor_centering = (
            crossing.normalise_cursor_centering(cursor_centering)
            if cursor_centering is not None and not callable(cursor_centering)
            else crossing.CURSOR_CENTERING_DEFAULT
        )
        self._centre_pointer_on_leave_provider = (
            centre_pointer_on_leave if callable(centre_pointer_on_leave) else None
        )
        self.centre_pointer_on_leave = (
            crossing.normalise_centre_pointer_on_leave(centre_pointer_on_leave)
            if centre_pointer_on_leave is not None and not callable(centre_pointer_on_leave)
            else crossing.CENTRE_POINTER_ON_LEAVE_DEFAULT
        )
        self._independent_sources = independent_sources or (lambda: False)
        self._input_sources = input_sources or (lambda: {})
        self._key_routes = key_routes or (lambda: {})
        self._key_route_sources = key_route_sources or (lambda: {})
        self._key_route_links = key_route_links or (lambda: [])
        self._key_notice = key_notice
        self._key_notices = peerlist.RefusalThrottle()
        self._media_keys_send_allowed = media_keys_send_allowed or (lambda: True)
        self._media_keys_follow_pointer = media_keys_follow_pointer or (lambda: False)
        self._media_grants_allowed = media_grants_allowed or (lambda: not self._media_keys_follow_pointer())
        # Native receiver injection can block; physical capture never waits for it.
        self._key_route_lock = threading.RLock()
        self._key_route_presses = {}
        self._pending_releases = {}
        self._independent_mode = False
        self._category_owners = {"keyboard": None, "mouse": None}
        self._lease_modes = {}
        self._lease_input_at = {}
        self._source_forced = {}
        self._zones = zones or (lambda: [])
        self._notch_span = notch_span
        self._callbacks = {
            "owner": owner_callback, "arrival": arrival_callback, "pressure": pressure_callback,
            "arrival_peer": arrival_peer_callback,
            "group": group_callback,
            "arrangement": arrangement_callback, "settings": settings_callback, "paired": paired_callback,
            "phone_layout": phone_layout_callback,
            "pointer_style": pointer_style_callback,
            "link": link_callback, "file": file_callback, "file_drag": file_drag_callback,
            "desktop_action": desktop_action_callback,
            "desk_power": desk_power_callback,
            "clipboard_files": clipboard_files,
            "clipboard_progress": clipboard_progress,

            "identify": identify_callback,
            "response_time": response_time_callback,
            "shared_focus": shared_focus_callback,
        }
        self._announce = announce or (lambda peer: [])
        self._prebound_listener = listener
        self._media_keys_allowed = media_keys_allowed or (lambda: True)
        self._media_setup = media_setup or (lambda: None)
        # This machine's speed for a peer's pointer and scroll, and whether
        # its edges are held (Pause crossing, a full-screen app), which keeps the zones from firing.
        self.input_scale: Optional[InputScale] = None
        self.edges_held: Callable[[], bool] = lambda: False
        self.local_motion_cancel = None
        self.local_crossing_paused = lambda: self.edges_held()
        # One lock for the links, the owner and everything the owner decides. Held while the owner's
        # input is injected, so an ownership ending on another thread cannot release keys between
        # the check and the press. Never held while calling the app, or across a socket write.
        self._lock = threading.RLock()
        if isinstance(book, PeerBook):
            book.outer_lock = self._lock
        self._slots = HandshakeSlots()
        self._drains = 0
        self._handshaking = 0               # threads for connections not yet authenticated
        self._displaced = set()             # connections whose slot a newer one took, threads still alive
        self._displaced_by = collections.Counter()  # how many of those each address holds
        self._links = {}                    # peer id: _Link
        self._owner: Optional[_Link] = None
        self.pointer_style = pointer_style.PointerStyleState()
        self._input_mode = "both"
        self._owner_input_at = None
        self._claiming: Optional[_Link] = None  # a take being decided, visible before `away` is read
        self._visit = 0                     # raised each time an ownership begins
        self._generation = 0                # raised on every change to the peers or the zones
        self._reach = frozenset()
        self._resistance = protocol.DEFAULT_RESISTANCE_PX
        self._armed = []                    # [(peer id, model)] while the zones are live
        self._way_back = None               # (peer id, arrival display, arrival side), for this visit
        self._notch_return_zone = None
        self._notch_return_model = None
        self._display_peer_zone = None
        self._display_peer_topology = None
        self._headless_input_binding = None
        self._headless_input_display = None
        self._zones_live = False
        self._held_place = None
        self._move_seconds = self._last_move_seconds = 0.0
        self._sent_home_at = {}             # peer id: when it was sent home or ended by force
        self._blocked_home = {}
        self._forced = None                 # the forced end's timer after a send-home
        self._clipboard_mark = None         # the clipboard's change stamp when this owner's visit began
        self._clipboard_send_epoch = 0
        # The platform clipboard is touched on one worker thread, in order, never on a link's reader
        # (a write that blocks would stop its input being read and acknowledged) and never under the lock.
        self._clipboard_jobs = collections.deque()
        self._clipboard_running = False
        self._clipboard_jobs_lock = threading.Lock()
        self._clipboard_returns = {}
        self.clipboard_channel = clipboard_core.ClipboardChannel(
            self.send, self._apply_clipboard_bundle, allowed=self._clipboard_allowed,
            enabled=lambda: self._clipboard_preferences().get("send_enabled", True),
            receive_enabled=lambda: self._clipboard_preferences().get("receive_enabled", True),
            progress=lambda status: self._callback("clipboard_progress", status),
        )
        # Ownership changes for owner_callback, queued under the lock and delivered in order, one
        # thread at a time, so the app never hears an end after the next owner's beginning.
        self._owner_events = collections.deque()
        self._notify_lock = threading.RLock()
        self._unlocking = threading.Event()
        self._arriving_visit = None         # the visit whose pointer is landing and unlock not yet asked
        self._lock_checked_at = float("-inf")
        self._locked_since = None
        self._sent_home_for_lock = False
        self._connections = set()
        self._thread: Optional[threading.Thread] = None
        self._stop_event: Optional[threading.Event] = None
        self._listener: Optional[socket.socket] = None
        self._listener_wake: Optional[socket.socket] = None
        self._port = None
        self._requested_running = False

    # The listener

    @property
    def listening(self) -> bool:
        with self._lock:
            return self._requested_running and self._thread is not None and self._thread.is_alive()

    @property
    def listening_port(self) -> Optional[int]:
        with self._lock:
            return self._port if self._listener is not None else None

    @property
    def owner(self) -> Optional[bytes]:
        """Compatibility representative: pointer source first, otherwise keyboard source.

        Clipboard and owner callbacks follow this representative. Use the category properties
        when a decision is specific to keyboard or pointer input.
        """
        link = self._owner
        return link.peer_id if link is not None else None

    @property
    def keyboard_owner(self) -> Optional[bytes]:
        link = self._category_owners["keyboard"] if self._independent_mode else (
            self._owner if self._input_mode in ("both", "keyboard") else None)
        return link.peer_id if link is not None else None

    @property
    def pointer_owner(self) -> Optional[bytes]:
        link = self._category_owners["mouse"] if self._independent_mode else (
            self._owner if self._input_mode in ("both", "mouse") else None)
        return link.peer_id if link is not None else None

    @property
    def driven(self) -> bool:
        """True from the moment a take is being decided, before `away()` is read, until the take is
        refused or the ownership it began ends. The app sends its own input elsewhere by setting
        `away` first and reading this after: whichever of the two moves second sees the other, so
        a machine is never driven and driving at once (section 4). A plain read, never the lock: the
        hook thread asks it, and the lock is held while the owner's input is injected, which on
        Windows waits for that same thread's hook."""
        return self._claiming is not None or self._owner is not None

    def _shared_pointer_enabled(self) -> bool:
        provider = getattr(self, "_shared_pointer_provider", None)
        if callable(provider):
            try:
                return bool(provider())
            except Exception:
                LOGGER.exception("Could not read shared_pointer setting")
                return False
        return bool(getattr(self, "shared_pointer_mode", False))

    def _shared_pointer_capable(self, link: _Link) -> bool:
        return (self._shared_pointer_enabled()
                and protocol.SHARED_POINTER_CAPABILITY in getattr(link, "caps", ())
                and protocol.SHARED_POINTER_CAPABILITY in getattr(link, "own_caps", ()))

    def _shared_drivers_map(self):
        drivers = getattr(self, "_shared_drivers", None)
        if not isinstance(drivers, dict):
            drivers = {id(item): item for item in (drivers or ())}
            self._shared_drivers = drivers
        return drivers

    @property
    def shared_drivers(self) -> frozenset:
        with self._lock:
            return frozenset(link.peer_id for link in self._shared_drivers_map().values())

    @property
    def exclusive_driven(self) -> bool:
        """Lock-free driving guard: False when this machine is driven only by collaborative
        `shared_pointer_v1` peers under shared-pointer mode so local devices can still drive
        whichever desk machine holds the shared pointer (Issue #37)."""
        if self._claiming is not None:
            return True
        owner = self._owner
        if owner is None:
            return False
        drivers = getattr(self, "_shared_drivers", None)
        if self._shared_pointer_enabled() and isinstance(drivers, dict) and id(owner) in drivers:
            return False
        return True

    @property
    def split_inputs(self) -> bool:
        """Lock-free for native hooks: local pointer crossing must not end a split session."""
        if self._independent_mode:
            return self._owner is not None
        return self._owner is not None and self._input_mode != "both"

    @property
    def input_mode(self) -> str:
        """Union of remotely leased categories, including `both` for two distinct sources."""
        return self._input_mode if self._owner is not None else "both"

    @property
    def keyboard_sync(self) -> bool:
        return bool(getattr(self, "_keyboard_sync", False))

    @keyboard_sync.setter
    def keyboard_sync(self, enabled) -> None:
        enabled = bool(enabled)
        # Status polling must not wait on input that queued selection to this thread.
        if getattr(self, "_keyboard_sync", False) == enabled:
            return
        with self._lock:
            if self._keyboard_sync == enabled:
                return
            self._keyboard_sync = enabled
            links, after = self._close_stale_keyboard_sync_links_locked(enabled)
        self._finish_keyboard_sync_change(enabled, links, after)

    def keyboard_sync_changed(self) -> None:
        """Close desktop links whose advertised input_language capability no longer matches opt-in."""
        enabled = self._keyboard_sync_enabled()
        with self._lock:
            links, after = self._close_stale_keyboard_sync_links_locked(enabled)
        self._finish_keyboard_sync_change(enabled, links, after)

    def _close_stale_keyboard_sync_links_locked(self, enabled: bool):
        links = [
            link for link in self._links.values()
            if link.platform in ("macos", "windows", "linux") and link.keyboard_sync_enabled != enabled
        ]
        if not links:
            return [], []
        self._generation += 1
        after = []
        for link in links:
            after += self._end_locked(link)
            self._release_key_routes_locked(link)
            link.close()
        return links, after

    def _finish_keyboard_sync_change(self, enabled: bool, links, after) -> None:
        if not enabled:
            switcher = getattr(self, "_layout_switcher", None)
            if switcher is not None:
                switcher.cancel_pending()
        if links:
            self._run(after)
            self._rearm_fresh()

    def links(self) -> set:
        with self._lock:
            return set(self._links)

    def caps_of(self, peer: bytes) -> Optional[frozenset]:
        """The capabilities the peer's link announced, or None when it has no link here."""
        with self._lock:
            link = self._links.get(peer)
        return link.caps if link is not None else None

    def desktop_action_session(self, peer):
        """Use the link's unique close event as a local connection identity."""
        with self._lock:
            link = self._links.get(peer)
            if (link is None or link.closed.is_set()
                    or protocol.DESKTOP_ACTION_CAPABILITY not in link.caps
                    or protocol.DESKTOP_ACTION_CAPABILITY not in link.own_caps):
                return None
            return link.closed

    def reverse_link(self, peer):
        with self._lock:
            link = self._links.get(peer)
            adapter = link.reverse if link is not None else None
        return adapter if adapter is not None and adapter.live() else None

    def reverse_targets(self):
        with self._lock:
            adapters = [link.reverse for link in self._links.values() if link.reverse is not None]
        return {adapter.peer_id: geometry for adapter in adapters
                if (geometry := adapter.target()) is not None}

    def reverse_offers(self):
        """Android phones on a negotiated link, for the Mobile page row. `state` is one of
        offered, accepted, active or stopped; only an accepted one is ever a crossing target."""
        with self._lock:
            links = [link for link in self._links.values()
                     if self._reverse_enabled is True and link.reverse is not None
                     and link.reverse_allowed and not link.closed.is_set()]
        rows = []
        for link in links:
            state = link.reverse.status_key()
            if state != "none":
                rows.append(dict(id=protocol.id_text(link.peer_id), name=link.reverse.peer_name, state=state,
                                 reason=link.reverse.reason))
        return rows

    def accept_reverse(self, peer):
        """The user's Accept of a phone's offer; the offer itself never grants control."""
        with self._lock:
            link = self._links.get(peer)
            if (link is None or link.reverse is None or self.driven or self._away()
                    or self._reverse_reserved(except_link=link)):
                return False
            reverse = link.reverse
        return reverse.accept()

    def stop_reverse(self, peer):
        with self._lock:
            link = self._links.get(peer)
            reverse = link.reverse if link is not None else None
        if reverse is None:
            return False
        reverse.stop("user")
        return True

    def _reverse_reserved(self, except_link=None):
        # Read under the responder lock; do not take an adapter lock in the opposite order.
        return any(link.reverse is not None and link is not except_link and link.reverse.reserved()
                   for link in self._links.values())

    def group_caps_of(self, peer: bytes) -> frozenset:
        with self._lock:
            link = self._links.get(peer)
            return link.caps.intersection(link.own_caps) if link is not None and not link.closed.is_set() else frozenset()

    def response_time_ms(self, peer_id) -> Optional[int]:
        """A fresh local round-trip sample for this linked peer, or None."""
        with self._lock:
            link = self._links.get(peer_id)
        return link.response_time_ms if link is not None else None

    def peer_response_time_ms(self, peer_id) -> Optional[int]:
        """The linked peer's fresh round-trip report, or None."""
        with self._lock:
            link = self._links.get(peer_id)
        return link.peer_response_time_ms if link is not None else None

    def response_jitter_ms(self, peer_id) -> Optional[int]:
        """Fresh round-trip variation for this linked peer, or None."""
        with self._lock:
            link = self._links.get(peer_id)
        return link.response_jitter_ms if link is not None else None

    def disk_usage_of(self, peer_id):
        with self._lock:
            link = self._links.get(peer_id)
        return link.disk_usage.snapshot() if link is not None and not link.closed.is_set() else None

    def _key_route_settings(self):
        try:
            return (key_routes.validate_routes(self._key_routes()),
                    key_routes.validate_sources(self._key_route_sources()))
        except Exception:
            LOGGER.exception("Could not read selected key permissions")
            return {}, {}

    def _key_route_transports(self):
        try:
            links = self._key_route_links()
            return list(links.values()) if isinstance(links, dict) else list(links)
        except Exception:
            LOGGER.exception("Could not read selected key links")
            return []

    def route_key(self, name, down, us=None):
        """Physical key only: None uses normal routing, False stays local, True is consumed.

        Every eligible press, including an unconfigured or unavailable one, pins that
        decision until its physical release. Revoked remote presses stay consumed.
        """
        if not isinstance(name, str) or type(down) is not bool:
            return None
        media = name in media_key_policy.MEDIA_KEYS
        if not media and name not in key_routes.KEYS:
            return None
        routes, _ = self._key_route_settings()
        fixed = name in routes and not (media and self._media_keys_follow_pointer())
        away = self._away() if media and not fixed and down else None
        peer = protocol.id_text(away) if isinstance(away, bytes) else None
        transports = self._key_route_transports() if fixed or peer else ()
        with self._key_route_lock:
            if name in self._key_route_presses:
                target = self._key_route_presses[name]
                if not down:
                    del self._key_route_presses[name]
                if target is None or type(target) is bool:
                    return target
                if not target.key_route_send(name, down):
                    if down:
                        self._key_route_presses[name] = True
                    target.drop(tr("The selected key route ended"))
                return True
            if not down:
                return None
            if not fixed:
                # Normal keyboard input is swallowed at capture, before a peer can decline it.
                declined = any(link.peer_id == peer and link.live()
                               and not getattr(link, "keyboard_media_allowed", True) for link in transports)
                self._key_route_presses[name] = False if declined else None
                return self._key_route_presses[name]
            if media and not self._media_keys_send_allowed():
                self._key_route_presses[name] = False
                self._explain_key(routes[name], name, "send_disabled")
                LOGGER.info("selected media route blocked by local send policy key=%s", name)
                return False
            target = next((link for link in transports
                           if link.peer_id == routes[name] and link.key_route_ready(name)), None)
            if target is not None and target.key_route_send(name, True):
                self._key_route_presses[name] = target
                if name in key_routes.MEDIA_KEYS:
                    LOGGER.info("selected media route queued key=%s", name)
                return True
            self._key_route_presses[name] = False
            if self._key_notice is not None:
                link = next((item for item in transports if item.peer_id == routes[name]), None)
                reason = link.key_route_status(name) if link is not None else "unlinked"
                if reason == "not_allowed":
                    if not link.accepts_input:
                        reason = "direction"
                    elif link.media_receive_enabled:
                        reason = "restricted"
                self._explain_key(routes[name], name, reason)
            if name in key_routes.MEDIA_KEYS:
                LOGGER.info("selected media route unavailable key=%s", name)
            return False

    def _explain_key(self, peer, key, reason):
        group = "media" if key in key_routes.MEDIA_KEYS else key
        if self._key_notice is not None and self._key_notices.allow(f"{peer}:{reason}:{group}"):
            try:
                self._key_notice(peer, key, reason)
            except Exception:
                LOGGER.exception("Could not show the selected key notice")

    def key_route_status(self):
        """Read the same live grants used by capture, without sending a key."""
        routes, _ = self._key_route_settings()
        links = {link.peer_id: link for link in self._key_route_transports()} if routes else {}
        send_allowed = self._media_keys_send_allowed()
        return {name: "send_disabled" if name in media_key_policy.MEDIA_KEYS and not send_allowed
                else links[target].key_route_status(name) if target in links else "unlinked"
                for name, target in routes.items()}

    def key_route_link_changed(self, link=None):
        """Outbound grants/disconnect callback; never move a held key to a new link."""
        with self._key_route_lock:
            for name, target in list(self._key_route_presses.items()):
                if target is None or type(target) is bool or (link is not None and target is not link):
                    continue
                if not target.key_route_ready(name):
                    self._cancel_key_route_locked(name, target)

    def cancel_key_routes(self):
        """Capture stopped or failed: release outgoing presses, keep their ups consumed."""
        with self._key_route_lock:
            for name, target in list(self._key_route_presses.items()):
                if target is not None and type(target) is not bool:
                    self._cancel_key_route_locked(name, target)

    def _cancel_key_route_locked(self, name, target):
        self._key_route_presses[name] = True
        if target.live() and not target.key_route_send(name, False):
            target.drop(tr("The selected key route ended"))

    def _key_route_capable(self, link):
        return (self._links.get(link.peer_id) is link and not link.closed.is_set()
                and link.platform in ("macos", "windows", "linux")
                and link.allow_drive and key_routes.CAPABILITY in link.caps
                and key_routes.CAPABILITY in link.own_caps)

    def _paired_media_allowed(self, link):
        setup = self._media_setup()
        return (setup is not None and protocol.MEDIA_SETUP_CAPABILITY in link.caps
                and protocol.MEDIA_SETUP_CAPABILITY in link.own_caps
                and self._key_route_capable(link) and self._setup_allowed(link, capability=setup_once.MEDIA_CAPABILITY)
                and setup.media_allowed(protocol.id_text(link.peer_id), link.key_id))

    def _key_route_allowed(self, link, sources):
        if not self._key_route_capable(link):
            return set()
        peer = protocol.id_text(link.peer_id)
        allowed = {name for name, peers in sources.items() if peer in peers
                   and (name not in media_key_policy.MEDIA_KEYS or
                        self._media_keys_allowed() and self._media_grants_allowed())}
        if self._paired_media_allowed(link):
            allowed.update(key_routes.MEDIA_KEYS)
        return allowed

    def key_routes_changed(self):
        """Publish per-peer consent and release keys whose local grant was revoked."""
        routes, sources = self._key_route_settings()
        transports = self._key_route_transports()
        with self._key_route_lock:
            for name, target in list(self._key_route_presses.items()):
                if target is None or type(target) is bool:
                    continue
                if (target not in transports or routes.get(name) != target.peer_id or not target.key_route_ready(name)
                        or name in media_key_policy.MEDIA_KEYS and
                        (not self._media_keys_send_allowed() or self._media_keys_follow_pointer())):
                    self._cancel_key_route_locked(name, target)
        with self._lock:
            for link in self._links.values():
                allowed = self._key_route_allowed(link, sources)
                self._release_key_routes_locked(link, link.key_route_held - allowed)
                if key_routes.CAPABILITY in link.caps and key_routes.CAPABILITY in link.own_caps:
                    if self._key_route_capable(link):
                        link.post({"type": key_routes.MEDIA_RECEIVE, "data": {"enabled": bool(self._media_keys_allowed())}})
                    keyboard = self._media_keys_allowed() or self._paired_media_allowed(link)
                    link.post(key_routes.grants_message(allowed, keyboard_media=keyboard))

    def _key_held_elsewhere(self, name, route_link=None):
        return any(("key", name) in link.held
                   or (link is not route_link and name in link.key_route_held)
                   for link in self._links.values())

    def _release_key_routes_locked(self, link, names=None):
        for name in list(link.key_route_held if names is None else names):
            if self._key_held_elsewhere(name, route_link=link):
                link.key_route_held.discard(name)
                continue
            for _ in range(2):
                try:
                    self._injector_module().inject_key(name, down=False)
                    link.key_route_held.discard(name)
                    self._pending_releases.pop(("key", name), None)
                    break
                except Exception:
                    LOGGER.exception("Could not release selected key %r for %s", name, link.name)
            if name in link.key_route_held and (link.closed.is_set() or self._links.get(link.peer_id) is not link):
                self._pending_releases[("key", name)] = None
        self._retry_pending_releases_locked()

    def _retry_pending_releases_locked(self):
        for (kind, name), us in list(self._pending_releases.items()):
            if any((kind, name) in link.held or (kind == "key" and name in link.key_route_held)
                   for link in self._links.values()):
                continue
            for _ in range(2):
                try:
                    injector = self._injector_module()
                    if kind == "key":
                        injector.inject_key(name, down=False, us=us)
                    else:
                        injector.inject_mouse_button(name, down=False)
                    del self._pending_releases[(kind, name)]
                    break
                except Exception:
                    LOGGER.exception("Could not retry release of %r", name)

    def _key_refused(self, link, key, reason):
        if self._key_route_capable(link) and link.key_refusals.allow(reason):
            link.post({"type": key_routes.REFUSED, "data": {"key": key, "reason": reason}})

    def _on_key_route(self, link, message):
        parsed = key_routes.read(message)
        if parsed is None or parsed[0] != key_routes.MESSAGE:
            return
        name, down = parsed[1]["key"], parsed[1]["down"]
        if not self._check_available():
            if down:
                self._key_refused(link, name, "busy")
            return
        with self._lock:
            _, sources = self._key_route_settings()
            allowed = self._key_route_allowed(link, sources)
            if name not in allowed:
                self._release_key_routes_locked(link, link.key_route_held - allowed)
                if down:
                    self._key_refused(link, name, "restricted" if self._media_keys_allowed() else "not_allowed")
                return
            if not down:
                if name in link.key_route_held:
                    self._release_key_routes_locked(link, {name})
                return
            permission = self._input_permission()
            if permission:
                self._release_key_routes_locked(link)
                self._key_refused(link, name, "busy" if permission == "sent_home" else permission)
                return
            if self._beam_input_fenced() or self._unlocking.is_set():
                self._key_refused(link, name, "busy")
                return
            repeat = name in link.key_route_held
            elsewhere = self._key_held_elsewhere(name, route_link=link)
            link.key_route_held.add(name)
            if repeat or not elsewhere:
                if self.beam_endpoint is not None and self.beam_endpoint.runtime is not None:
                    self.beam_endpoint.runtime.stop_all()
                self._interrupt_screen_consent()
                self._injector_module().inject_key(name, down=True)
                if not repeat and name in key_routes.MEDIA_KEYS:
                    LOGGER.info("selected media route injected key=%s", name)

    def start(self, port: int) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            stop_event = threading.Event()
            thread = threading.Thread(target=self._server_thread, args=(port, stop_event), name="Beamer-v6-server", daemon=True)
            self._stop_event, self._thread, self._port = stop_event, thread, port
            self._requested_running = True
        self._set_status(ServerState.WAITING, tr("Starting on port {port}").format(port=port))
        thread.start()

    def stop(self) -> None:
        with self._lock:
            self._requested_running = False
            stop_event, listener, thread = self._stop_event, self._listener, self._thread
            wake = self._listener_wake
            connections = set(self._connections)
            after = self._end_all_locked()
            self.cancel_key_routes()
            for link in self._links.values():
                self._release_key_routes_locked(link)
            # Closed under the lock, so no take queued on one can be accepted after this.
            for link in self._links.values():
                link.close()
        self._run(after)
        if getattr(self, "_owns_layout_switcher", False) and self._layout_switcher is not None:
            try:
                self._layout_switcher.close()
            except Exception:
                LOGGER.exception("Could not close keyboard layout switcher")
            self._layout_switcher = None
            self._owns_layout_switcher = False
        if stop_event is not None:
            stop_event.set()
        for connection in connections:
            _close_socket(connection)
        _close_socket(listener)
        if wake is not None:
            try:
                wake.send(b"\0")
            except OSError:
                pass  # already closed by the listener thread on its way out
        if thread is not None and thread is not threading.current_thread() and thread.ident is not None:
            thread.join(timeout=2.0)
        with self._lock:
            if self._thread is thread:
                self._thread = self._stop_event = self._listener = None
        self._set_status(ServerState.STOPPED, tr("Listening stopped"))

    def _server_thread(self, port: int, stop_event: threading.Event) -> None:
        selector = wake_out = None
        try:
            listener = self._bind(port, stop_event)
            if listener is None:
                return
            listener.listen(8)
            # Closing a listener does not wake accept() everywhere, so stop() also writes to a
            # socket pair this thread waits on beside the listener. It used to poll accept() ten
            # times a second for the same reason, which was a wake every 100 ms for nothing.
            listener.settimeout(0.1)
            wake_out, wake_in = socket.socketpair()
            selector = selectors.DefaultSelector()
            selector.register(listener, selectors.EVENT_READ)
            selector.register(wake_out, selectors.EVENT_READ)
            with self._lock:
                self._listener = listener
                self._listener_wake = wake_in
                self._port = listener.getsockname()[1]
            LOGGER.info("Listening for version 6 links on 0.0.0.0:%s", self._port)
            self._report()
            while not stop_event.is_set():
                if not selector.select():
                    continue
                if stop_event.is_set():
                    break
                try:
                    connection, address = listener.accept()
                except (socket.timeout, BlockingIOError):
                    continue
                except OSError:
                    if stop_event.is_set():
                        break
                    raise
                accepted = time.monotonic()
                with self._lock:
                    crowded = self._handshaking >= MAX_HANDSHAKE_THREADS
                    flooding = self._displaced_by[address[0]] >= MAX_DISPLACED_PER_ADDRESS
                    if not crowded and not flooding:
                        self._handshaking += 1
                        displaced = self._slots.take(address[0], connection)
                        self._connections.add(connection)
                        if displaced is not None:
                            self._displaced.add(displaced)
                            self._displaced_by[address[0]] += 1
                if crowded or flooding:
                    LOGGER.warning("Closed a connection from %s: %s", address[0],
                                   f"{MAX_HANDSHAKE_THREADS} handshakes already running" if crowded
                                   else f"{MAX_DISPLACED_PER_ADDRESS} of its displaced handshakes still open")
                    _close_socket(connection)
                    continue
                if displaced is not None:
                    _close_socket(displaced)
                threading.Thread(
                    target=self._connection_thread, args=(connection, address[0], accepted), name="Beamer-v6-link", daemon=True
                ).start()
        except Exception as exc:
            if not stop_event.is_set():
                LOGGER.exception("The version 6 listener failed")
                self._set_status(ServerState.ERROR, tr("Listener failed: {error}").format(error=exc))
        finally:
            with self._lock:
                listener = self._listener
                wake_in, self._listener_wake = self._listener_wake, None
                self._listener = None
            _close_socket(listener)
            if selector is not None:
                selector.close()
            _close_socket(wake_out)
            _close_socket(wake_in)

    def _bind(self, port: int, stop_event: threading.Event):
        if self._prebound_listener is not None:
            listener, self._prebound_listener = self._prebound_listener, None
            return listener
        reported = False
        while not stop_event.is_set():
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            # SO_REUSEADDR only off Windows, where it would let a second
            # listener share the port.
            if sys.platform != "win32":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind(("0.0.0.0", port))
                return listener
            except OSError as exc:
                _close_socket(listener)
                if not reported:
                    reported = True
                    LOGGER.error("Cannot listen on port %s: %s", port, exc)
                    self._set_status(ServerState.ERROR, port_in_use(port))
                stop_event.wait(BIND_RETRY_SECONDS)
        return None

    def _connection_thread(self, connection: socket.socket, host: str, accepted: float) -> None:
        link = None
        try:
            link = self._handshake(connection, host, accepted)
        except Exception:
            LOGGER.exception("The handshake with %s failed", host)
        finally:
            with self._lock:
                self._slots.free(host, connection)
                self._handshaking -= 1
                if connection in self._displaced:
                    self._displaced.discard(connection)
                    self._displaced_by[host] -= 1
                    if self._displaced_by[host] <= 0:
                        del self._displaced_by[host]
        try:
            if link is not None:
                self._serve(link)
        finally:
            with self._lock:
                self._connections.discard(connection)
            _close_socket(connection)

    # The handshake (section 2)

    def _check_available(self, answering=None) -> bool:
        """End every old-desktop link when input authority becomes unavailable or unknown."""
        available = getattr(self, "_available", None)
        if available is None:
            return True
        try:
            if available() is True:
                return True
        except Exception:
            pass
        with self._lock:
            after = self._end_all_locked()
            self.cancel_key_routes()
            for link in self._links.values():
                self._release_key_routes_locked(link)
                link.close()
            connections = [connection for connection in self._connections if connection is not answering]
        for connection in connections:
            _close_socket(connection)
        self._run(after)
        return False

    def _handshake(self, connection: socket.socket, host: str, accepted: float) -> Optional[_Link]:
        """Steps 2 to 9 of the responder's handshake. The link, once its `welcome` has gone, or
        None once the connection has been answered or needs closing with nothing sent."""
        if not self._check_available(answering=connection):
            self._show_pairing_kept(connection, host, accepted)
            return None
        try:
            try:
                preamble = protocol.recv_link_preamble(connection, accepted + PREAMBLE_SECONDS)
            except protocol.VersionMismatch as exc:
                self._not_version_6(connection, host, exc.peer_version)
                return None
            _, key_id, _ = protocol.split_preamble(preamble)
            entry = self._book.find(key_id)
            if entry is None:
                LOGGER.info("%s named a pairing this machine does not have; closed", host)
                return None
            token = entry["token"]
            paired_android = entry.get("platform") == "android" and entry.get("port") == 0
            session = protocol.LinkSession(entry["token"], protocol.ROLE_RESPONDER)
            session.accept_preamble(preamble)
            deadline = accepted + HANDSHAKE_SECONDS
            # The last read left the preamble's deadline on the socket, perhaps nearly spent.
            connection.settimeout(max(0.001, deadline - time.monotonic()))
            connection.sendall(session.preamble())
            try:
                if self._max_frame_bytes >= protocol.HELLO_MAX_BYTES:
                    first = protocol.recv_first_msg(connection, session, deadline)
                else:
                    first = session.open(protocol.recv_frame(connection, self._max_frame_bytes, deadline))
                hello = protocol.read_hello(first)
            except (protocol.NotAnObject, protocol.InvalidHello):
                LOGGER.warning("%s sent a first frame that is not a valid hello", host)
                self._answer(connection, host, session.seal(protocol.invalid_hello_v6()))
                return None
            if not self._check_available():
                return None
            # A paired role cannot change through hello: both capability negotiation and
            # live service gates consume the role claimed by this authenticated frame.
            if peerlist.is_phone(entry) != peerlist.is_phone(hello):
                self._answer(connection, host, session.seal(protocol.invalid_hello_v6()))
                return None
            identity = self._identity()
            with self._lock:
                keyboard_sync_enabled = self._keyboard_sync_enabled()
            if not keyboard_sync_enabled:
                identity = dict(
                    identity,
                    caps=[cap for cap in identity["caps"] if cap != protocol.INPUT_LANGUAGE_CAPABILITY],
                )
            identity = dict(identity, caps=protocol.caps_for_peer(identity["caps"], hello["platform"],
                                                                extended=hello.get('caps_extended', False)))
            if (hello["platform"] in ("ios", "android") and hello["port"] == 0
                    and phone_layout.CAPABILITY in hello["caps"]
                    and phone_layout.MACRO_CAPABILITY in hello["caps"]
                    and phone_layout.CAPABILITY in identity["caps"]):
                # Crossing profiles are desktop-only; old phones still need the legacy budget.
                caps = [cap for cap in identity["caps"] if cap not in ("profiles", phone_layout.MACRO_CAPABILITY)]
                caps.append(phone_layout.MACRO_CAPABILITY)
                if len(caps) <= (protocol.MAX_EXTENDED_CAPS if hello.get('caps_extended', False)
                                 else protocol.MAX_CAPS):
                    identity = dict(identity, caps=caps)
            own_id = bytes(identity["id"])
            changes = {"name": hello["name"], "platform": hello["platform"], "port": hello["port"]}
            if hello["hw"] is not None:
                changes["hw"] = hello["hw"]
            if learnable_host(host, hello["port"]):
                changes["host"] = host
            try:
                outcome, entry = self._book.admit(key_id, own_id, hello["id"], changes)
            except Exception:
                LOGGER.exception("Could not save what the link from %s taught", host)
                return None
            if outcome == GONE:
                LOGGER.info("The pairing %s linked under was removed during its handshake; closed", host)
                return None
            if outcome == WRONG_ID:
                LOGGER.warning("%s holds a pairing of this machine's under another machine's id", host)
                try:
                    self._book.mark_dormant(token, "wrong_id")
                except Exception:
                    LOGGER.exception("Could not save the dormant state for %s", host)
                self._answer(connection, host, session.seal(protocol.wrong_id_v6()))
                return None
            if outcome == IN_USE_OFF:
                self._answer(connection, host, session.seal(protocol.invalid_hello_v6()))
                return None
            allow_drive = (self.server_endpoint is None and entry.get("allow_drive") is True
                           and self._book.group_input_allowed(hello["id"]))
            identity = dict(identity, caps=beam_wire.capability_offer(
                identity["caps"], hello["caps"], hello["platform"],
                enabled=self.beam_endpoint is not None or self._beam_callback is not None,
                flows=self.beam_endpoint is not None and self.beam_endpoint.runtime is not None))
            identity = dict(identity, caps=portal_wire.capability_offer(
                identity['caps'], hello['caps'], hello['platform'],
                enabled=self._portal_peek_service is not None
                    and getattr(self._portal_peek_service, 'enabled', True) is True
                    and hello['port'] > 0))
            from . import app_beam
            identity = dict(identity, caps=app_beam.capabilities(identity['caps'], hello['platform'],
                enabled=self._app_beam_service is not None and self._app_beam_service.enabled
                and hello['port'] > 0 and app_beam.CAPABILITY in hello['caps']))
            identity = dict(identity, caps=protocol.caps_seen_by_peer(identity['caps'], hello))
            identity = dict(identity, caps=shortcuts_wire.capability_offer(
                identity['caps'], hello['caps'], hello['platform'],
                enabled=self._shortcuts_provider is not None and hello['port'] == 0))
            if self._screen_view_service is not None and (hello['platform'] in portal_wire.DESKTOPS
                    or feature_flags.PHONE_VIDEO_ENABLED and hello['platform'] == 'ios'
                    and hello['port'] == 0 and pip.CAPABILITY in hello['caps']):
                identity = dict(identity, caps=protocol.offer_capability(identity['caps'], pip.CAPABILITY))
                if hello['platform'] in portal_wire.DESKTOPS and pip.SHARP_CAPABILITY in hello['caps']:
                    identity = dict(identity, caps=pip.offer_capabilities(identity['caps']))
            identity = dict(identity, caps=reverse_desktop.capability_offer(
                identity["caps"], hello["caps"], hello["platform"], hello["port"],
                self._reverse_enabled is True and identity["platform"] in ("macos", "windows", "linux")
                and paired_android))
            welcome = protocol.welcome_v6(
                own_id, identity["name"], identity["platform"], identity["app"], identity["caps"], allow_drive, self._hardware_towards(host, identity), ping_rtt=True,
                disk_usage_v1=(hello.get("disk_usage_v1") is True and hello["platform"] in disk_usage.DESKTOPS
                               and identity["platform"] in disk_usage.DESKTOPS),
                idle_quiet_v1=(hello.get(idle_quiet.FIELD) is True and idle_quiet.supported(hello["platform"])
                               and idle_quiet.supported(identity["platform"])),
            )
            if not self._check_available():
                return None
            # A published welcome must not leave an authenticated peer displaceable by its source address.
            with self._lock:
                self._slots.free(host, connection)
            protocol.send_msg(connection, session, welcome)
            session.bind_media_peer(own_id, hello["id"])
        except (socket.timeout, protocol.ConnectionClosed, protocol.ProtocolError, OSError) as exc:
            LOGGER.info("Handshake with %s ended: %s", host, exc)
            return None
        return _Link(connection, session, hello["id"], key_id, host, hello["name"], hello["caps"], own_id, identity["caps"], allow_drive,
                     platform=hello["platform"], port=hello["port"], ping_rtt=hello.get("ping_rtt", False),
                     disk_usage_enabled=welcome["data"].get("disk_usage_v1") is True,
                     idle_quiet_enabled=welcome["data"].get(idle_quiet.FIELD) is True,
                     keyboard_sync_enabled=keyboard_sync_enabled)

    _shows_pairing_kept = True

    def _show_pairing_kept(self, connection, host, accepted) -> None:
        if not self._shows_pairing_kept:
            return
        try:
            preamble = protocol.recv_link_preamble(connection, accepted + PREAMBLE_SECONDS)
            entry = self._book.find(protocol.split_preamble(preamble)[1])
            if entry is None:
                return
            session = protocol.LinkSession(entry["token"], protocol.ROLE_RESPONDER)
            session.accept_preamble(preamble)
            self._answer(connection, host, session.preamble())
        except (socket.timeout, protocol.ConnectionClosed, protocol.ProtocolError, OSError) as exc:
            LOGGER.info("Handshake with %s ended: %s", host, exc)

    def _hardware_towards(self, host, identity):
        """The `hw` for the welcome to `host`, as the initiator's hook does for its hello: the hook is
        optional and never fatal, and one that raises sends none, because the field is optional on
        the wire and the link matters more."""
        if self._hardware is None:
            return identity.get("hw")
        try:
            return self._hardware(host) or None
        except Exception:
            LOGGER.exception("Could not read this machine's hardware address towards %s", host)
            return None

    def _not_version_6(self, connection: socket.socket, host: str, version) -> None:
        """An older or newer Beamer: the version 5 legacy frame for one from before version 4, else
        the short reply, and the status names the peer at that address, if one is."""
        self._answer(connection, host, protocol.legacy_version_reply() if version is None else protocol.short_reply())
        LOGGER.warning("%s speaks wire version %r; answered and closed", host, version)
        # Only a paired machine's address earns a status: fourteen bytes from any host on the
        # network would otherwise park an "update Beamer" error nobody can clear.
        who = peerlist.label_for(self._settings_now()[0], host=host)
        if not who:
            return
        if version is not None and version > protocol.LINK_VERSION:
            detail = tr("{name} runs a newer Beamer: update Beamer on this computer").format(name=who)
        else:
            detail = tr("Update Beamer on {name}: it is older than this one").format(name=who)
        with self._lock:
            linked = bool(self._links)
        if not linked:
            self._set_status(ServerState.ERROR, detail)

    def _answer(self, connection: socket.socket, host: str, data: bytes) -> None:
        """Send `data`, free the handshake slot, shut the sending side, and read what the peer sends
        for up to DRAIN_SECONDS so the answer is not lost to a reset."""
        with self._lock:
            self._slots.free(host, connection)
            draining = self._drains < MAX_DRAINS
            if draining:
                self._drains += 1
        try:
            connection.settimeout(DRAIN_SECONDS)
            connection.sendall(data)
            connection.shutdown(socket.SHUT_WR)
            end = time.monotonic() + DRAIN_SECONDS
            while draining:
                left = end - time.monotonic()
                if left <= 0:
                    break
                connection.settimeout(left)
                if not connection.recv(65536):
                    break
        except OSError:
            pass
        finally:
            if draining:
                with self._lock:
                    self._drains -= 1

    # A link

    def _serve(self, link: _Link) -> None:
        if not self._check_available():
            link.close()
            return
        link.sock.settimeout(LINK_READ_TIMEOUT_SECONDS)
        try:
            link.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            for opt in (socket.SO_SNDBUF, socket.SO_RCVBUF):
                if link.sock.getsockopt(socket.SOL_SOCKET, opt) < 524288:
                    link.sock.setsockopt(socket.SOL_SOCKET, opt, 524288)
        except (AttributeError, OSError):
            pass
        link.timing.connected(link.sock, link.peer_id, link.session)
        with self._lock:
            if (link.platform in ("macos", "windows", "linux")
                    and link.keyboard_sync_enabled != self._keyboard_sync_enabled()):
                link.close()
                return
            earlier = self._links.get(link.peer_id)
            self._links[link.peer_id] = link
            # Step 10: an earlier link from this peer is closed, its ownership ended first, and
            # closed under the lock, so no take still queued on it can be accepted after this.
            after = self._end_locked(earlier) if earlier is not None else []
            if earlier is not None:
                self._release_key_routes_locked(earlier)
                earlier.close()
                self._clipboard_returns.pop(link.peer_id, None)
                after.insert(0, lambda: self.clipboard_channel.forget(link.peer_id))
        writer = threading.Thread(target=self._writer, args=(link,), name="Beamer-v6-writer", daemon=True)
        reader = threading.Thread(target=self._read_ahead, args=(link,), name="Beamer-v6-reader", daemon=True)
        try:
            self._run(after)
            writer.start()
            if self._screen_allowed(link):
                self._screen_view_service.attach(link.session, protocol.id_text(link.peer_id),
                    pip.paired_name(self._book.find(link.key_id), link.peer_id), link.caps.intersection(link.own_caps),
                    lambda value, current=link: self.send(current.peer_id, value)
                    if self._screen_allowed(current) else False,
                    allow_capture=link.platform in portal_wire.DESKTOPS, pairing=link.key_id)
            if REVERSE_CAPABILITY in link.caps and REVERSE_CAPABILITY in link.own_caps:
                entry = self._book.find(link.key_id)
                if entry is not None:
                    link.reverse_allowed = self._book.group_input_allowed(link.peer_id)
                    link.reverse = reverse_desktop.ReverseLink(link, entry,
                        allowed=lambda: (self._reverse_enabled is True and link.reverse_allowed
                            and self._links.get(link.peer_id) is link and not link.closed.is_set()),
                        changed=self._reverse_changed, message=self._reverse_message,
                        status_changed=lambda reverse: self._reverse_status(reverse),
                        sender_active=lambda: bool(self.driven))
            if self._audio_service is not None:
                try:
                    self._audio_service.attach(link, link.session, protocol.id_text(link.peer_id),
                                               link.sock.getpeername()[0],
                                               link.caps.intersection(link.own_caps), link.post,
                                               local_host=protocol.local_socket_address(link.sock))
                except (AttributeError, OSError, ValueError):
                    LOGGER.exception("Could not attach audio to the authenticated link")
            # A peer removed, or its allow_drive changed, between the handshake's read of the book
            # and this link joining the others was missed by the app's peers_changed(): look again.
            self.peers_changed()
            if self._app_beam_allowed(link):
                self._app_beam_service.attach(link.session, protocol.id_text(link.peer_id),
                    link.caps.intersection(link.own_caps),
                    lambda value, current=link: self.send(current.peer_id, value)
                    if self._app_beam_allowed(current) else False)
            self.send_shortcuts(link)
            if self._portal_allowed(link):
                try:
                    self._portal_peek_service.attach(link.session, link.session,
                        protocol.id_text(link.peer_id), link.caps.intersection(link.own_caps),
                        lambda message, current=link: self._portal_post(current, message))
                except Exception:
                    self._portal_peek_service.detach(link.session)
                    LOGGER.warning('Could not attach portal peek to authenticated link')
            if self._headless_service is not None:
                required = ('headless_display_v1', 'display_peer_v1', 'displays')
                if all(cap in link.caps and cap in link.own_caps for cap in required):
                    self._headless_service.attach(link, link.session, protocol.id_text(link.peer_id),
                                                 link.sock.getpeername()[0], link.caps, link.post)
            node_session = getattr(self._book, 'node_session', None)
            if node_session is not None:
                node_session.connected(link.peer_id, set(link.caps).intersection(link.own_caps),
                                       lambda message: self.send(link.peer_id, message), route=link)
            if self._video_allowed(link):
                self._video_service.attach(link, link.session, protocol.id_text(link.peer_id),
                    link.sock.getpeername()[0], link.caps.intersection(link.own_caps),
                    lambda message, current=link: self.send(current.peer_id, message),
                    allowed=lambda current=link: self._video_allowed(current))
            if self._screen_stream_allowed(link):
                self._screen_stream_service.attach(link.peer_id, link.session,
                    link.sock.getpeername()[0], tuple(link.own_caps), tuple(link.caps),
                    lambda message, current=link: self.send(current.peer_id, message)
                        if self._links.get(current.peer_id) is current else False,
                    name=link.name, available=lambda current=link: self._screen_stream_allowed(current)
                        and (self._video_service is None or not self._video_service.busy()))
            LOGGER.info("inbound link state=up allow_drive=%s", "true" if link.allow_drive else "false")
            self._callback("link", link.peer_id, True)
            self._report()
            try:
                for message in list(self._announce(link.peer_id)):
                    self.send(link.peer_id, message)
            except Exception:
                LOGGER.exception("Announcements for %s failed", link.name)
            reader.start()
            while not link.closed.is_set():
                with link.cond:
                    while not link.inbox and not link.read_done and not link.closed.is_set():
                        due = link.cursor_motion.next_at
                        if due is not None and due <= time.monotonic():
                            break
                        link.cond.wait(None if due is None else max(0, due-time.monotonic()))
                    if link.closed.is_set() or not link.inbox and link.read_done:
                        break
                    item = link.inbox.popleft() if link.inbox else None
                    if item is not None:
                        message, size, queued_at, _done = item
                        link.inbox_bytes -= size
                        link.cond.notify_all()
                if item is None:
                    self._cursor_tick(link)
                    continue
                dispatch_at = time.monotonic()
                link.timing.trace.event("dispatch_begin", message)
                link.timing.add("receive_queue", dispatch_at - queued_at)
                try:
                    self._dispatch(link, message)
                finally:
                    with link.cond:
                        item[3] = True
                        link.cond.notify_all()
                    link.timing.add("dispatch", time.monotonic() - dispatch_at)
                    link.timing.trace.event("dispatch_done", message)
                    link.timing.flush(ping_ms=link.response_time_ms,
                                      peer_ping_ms=link.peer_response_time_ms)
        finally:
            link.close()
            if self._app_beam_service is not None:
                self._app_beam_service.detach(link.session)
            if link.reverse is not None:
                link.reverse.disconnected()
            if self._portal_peek_service is not None:
                self._portal_peek_service.detach(link.session)
            if self._screen_view_service is not None:
                self._screen_view_service.detach(link.session)
            if self._audio_service is not None:
                self._audio_service.detach(link)
            if self._headless_service is not None:
                self._headless_service.detach(link)
            if self._video_service is not None:
                self._video_service.detach(link)
            if self._screen_stream_service is not None:
                self._screen_stream_service.detach(link.peer_id, session=link.session)
            with self._lock:
                current = self._links.get(link.peer_id) is link
                if current:
                    del self._links[link.peer_id]
                after = self._end_locked(link)
                self._release_key_routes_locked(link)
            if current:
                self.clipboard_channel.forget(link.peer_id)
            self._run(after)
            if reader.ident is not None:
                reader.join(timeout=1.0)
            if writer.ident is not None:
                writer.join(timeout=1.0)
            link.timing.flush(force=True, ping_ms=link.response_time_ms,
                              peer_ping_ms=link.peer_response_time_ms)
            link.timing.trace.close()
            if current:
                node_session = getattr(self._book, 'node_session', None)
                if node_session is not None:
                    node_session.disconnected(link.peer_id, route=link)
                self._callback("link", link.peer_id, False)
                self._report()

    @staticmethod
    def _file_v2_frame_allowed(link: _Link, plain: bytes) -> bool:
        return (
            len(plain) <= protocol.FILE_V2_FRAME_BYTES
            and protocol.FILE_CAPABILITY in link.caps
            and protocol.FILE_CAPABILITY in link.own_caps
            and protocol.FILE_V2_CAPABILITY in link.caps
            and protocol.FILE_V2_CAPABILITY in link.own_caps
            and b'"file"' in plain[:64]
        )

    def _read_ahead(self, link: _Link) -> None:
        poller = None
        try:
            last_rx = time.monotonic()
            if link.quiet.enabled:
                poller = selectors.DefaultSelector()
                try:
                    poller.register(link.sock, selectors.EVENT_READ)
                except ValueError:
                    # Shutdown can close the socket before this reader is scheduled.
                    if link.closed.is_set():
                        return
                    raise
            while not link.closed.is_set():
                if poller is not None:
                    link.timing.trace.event("select_begin")
                    link.wait_readable(last_rx, poller)
                    link.timing.trace.event("select_done")
                frame = protocol.recv_frame(link.sock, self._max_frame_bytes, trace=link.timing.trace)
                decode_at = last_rx = time.monotonic()
                link.timing.trace.event("frame", counter=int.from_bytes(frame[:4], "big"), size=len(frame))
                plain = link.session.open_raw(frame)
                if beam_wire.oversized_namespace(plain):
                    continue
                large_owner_ok = len(plain) <= protocol.SMALL_MESSAGE_BYTES or self._owner is link
                large_owner_ok = large_owner_ok or (
                    len(plain) <= pip.wire_limit(link.own_caps, link.caps)
                    and b'"screen_stills"' in plain[:64] and self._screen_allowed(link))
                large_owner_ok = large_owner_ok or (
                    len(plain) <= screen_ink.MAX_MESSAGE_BYTES
                    and getattr(link, 'platform', '') in ('ios', 'android')
                    and b'"screen_ink"' in plain[:64]
                    and 'screen-ink-v1' in link.caps and 'screen-ink-v1' in link.own_caps
                    and self._screen_stream_allowed(link))
                if not large_owner_ok and not self._file_v2_frame_allowed(link, plain):
                    # Opening rejected frames still advances the authenticated counter.
                    LOGGER.info("Dropped a %d byte frame from %s, which does not own this machine", len(plain), link.name)
                    continue
                message = protocol.parse_message(plain)
                link.timing.trace.received(message, counter=int.from_bytes(frame[:4], "big"))
                if isinstance(message.get("type"), str) and message["type"].startswith("reverse_"):
                    if reverse_input.decode_wire_message(plain) is None:
                        LOGGER.info("Dropped a malformed reverse message from %s", link.name)
                        continue
                link.timing.add("decode", time.monotonic() - decode_at)
                if (message.get("type") == screen_ink.MESSAGE
                        and len(plain) > screen_ink.MAX_MESSAGE_BYTES):
                    LOGGER.info("Dropped an oversized screen-ink message from %s", link.name)
                    continue
                if not large_owner_ok and message.get("type") != protocol.MSG_FILE:
                    LOGGER.info("Dropped a %d byte frame from %s, which does not own this machine", len(plain), link.name)
                    continue
                if not link.receive(message, len(plain)):
                    return
        except socket.timeout:
            if not link.closed.is_set():
                LOGGER.warning("%s went quiet, or took too long over one message; its link is over", link.name)
        except (protocol.ConnectionClosed, protocol.ProtocolError, OSError) as exc:
            if not link.closed.is_set():
                LOGGER.info("The link from %s ended: %s", link.name, exc)
        finally:
            if poller is not None:
                poller.close()
            with link.cond:
                link.read_done = True
                link.cond.notify_all()

    def _writer(self, link: _Link) -> None:
        """Everything this link sends, in order, and its `ack`s when they are due (section 9)."""
        check_available = getattr(self, "_check_available", None)
        while True:
            if check_available is not None and not check_available():
                link.close()
                return
            if link.reverse is not None:
                link.reverse.tick()
            is_ack = False
            message = None
            with link.cond:
                while True:
                    if link.closed.is_set():
                        return
                    now = time.monotonic()
                    quiet = link.quiet.quiet(now)
                    if link.response_time_enabled and now >= link.next_response_probe:
                        link.next_response_probe = now + (idle_quiet.QUIET_PING_SECONDS if quiet else 1.0)
                        probe = link.response_time.new_probe()
                        if probe is not None:
                            message = protocol.ping_msg(probe=probe, rtt_ms=link.response_time_ms)
                            break
                    if link.outbox:
                        message = link.outbox.popleft()
                        break
                    due = ack_due(link.last_ack_at, link.pending_since,
                                  idle_quiet.QUIET_ACK_SECONDS if quiet else ACK_IDLE_SECONDS)
                    if now >= due:
                        link.timing.add("ack_due_lag", now - due)
                        seq = link.dealt
                        held_us = int((now - link.dealt_at) * 1_000_000) if seq > link.acked else 0
                        link.acked, link.last_ack_at, link.pending_since = seq, now, None
                        # Only the owner hears of the lock screen: to anyone else it would say who
                        # has just arrived to drive this machine.
                        locked = self._unlocking.is_set() and self._owner is link
                        message = protocol.ack_v6(seq, held_us, locked=locked)
                        is_ack = True
                        break
                    if link.bulk_outbox:
                        message = link.bulk_outbox.popleft()
                        break
                    if link.response_time_enabled:
                        due = min(due, link.next_response_probe)
                    ticking = reverse_ticking(link.reverse)
                    link.cond.wait(writer_wait(due, now, ticking))
                    if not ticking:
                        link.timing.add("writer_wait_lag", time.monotonic() - due)
                    elif not link.outbox:
                        break
            if message is None:
                continue
            if check_available is not None and not check_available():
                link.close()
                return
            if isinstance(message, _ContextDelivery):
                message = self._context_for_send(link, message)
                if message is None:
                    continue
            if (message.get('type') == pip.MESSAGE and
                    (not self._screen_allowed(link)
                     or not self._screen_view_service.may_send(link.session, message))):
                continue
            if (message.get('type') == 'app_beam' and
                    (not self._app_beam_allowed(link)
                     or not self._app_beam_service.may_send(link.session, message))):
                continue
            if isinstance(message.get("type"), str) and message["type"].startswith("reverse_"):
                if link.reverse is None or not link.reverse.may_send(message):
                    continue
            if message.get('type') == setup_once.MESSAGE and not self._setup_allowed(link, outgoing=True, capability=setup_once.capability(message)):
                continue
            if (message.get('type') == portal_wire.MESSAGE
                    and not self._portal_may_send(link, message)):
                continue
            if message.get('type') in _VIDEO_TYPES and not self._video_may_send(link, message):
                continue
            if (message.get('type') in ('screen_view_request', 'screen_view_result', 'screen_view_cancel')
                    and not self._screen_stream_may_send(link, message)):
                continue
            if isinstance(message.get('type'), str) and message['type'].startswith('beam_'):
                if not self._beam_allowed(link):
                    continue
                if message['type'] in beam_wire.REQUEST_TYPES:
                    if not link.beam_client.pending(message):
                        continue
                elif self.beam_endpoint is not None and not self.beam_endpoint.response_current(protocol.id_text(link.peer_id), message):
                    continue
            if (not self._book.group_payload_allowed(link.peer_id, message, outgoing=True)
                    or ((message.get("type") in protocol.INPUT_TYPES or message.get("type") == protocol.MSG_FOCUS)
                        and not self._book.group_input_allowed(link.peer_id)
                        and not self._book.release_payload_allowed(link.peer_id, message, outgoing=True))):
                if is_ack:
                    self._home_if_locked(link)
                continue
            try:
                # Only this thread sends once the link is up, so sealing and sending need not be
                # one step under the session's lock to keep the counters in order.
                write_at = time.monotonic()
                if message.get("type") == protocol.MSG_PING and link.disk_usage_enabled:
                    message = disk_usage.attach(message)
                if message.get('type') in _VIDEO_TYPES | {'screen_view_request', 'screen_view_result', 'screen_view_cancel', 'screen_ink'}:
                    from core.screen_view_contract import to_wire
                    message = to_wire(message, wrapped=link.platform in ('ios', 'android'))
                message = link.timing.trace.prepare(message)
                frame = memoryview(link.session.seal(message))
                counter = int.from_bytes(frame[4:8], "big")
                link.timing.trace.queue_depth(link.sock)
                link.timing.trace.event("tx_begin", message, counter=counter, size=len(frame))
                sent = 0
                if message.get("type") == protocol.MSG_PING and "probe" in (message.get("data") or {}):
                    link.response_time.sent(message["data"]["probe"])
                while sent < len(frame):
                    sent += link.sock.send(frame[sent:sent + SEND_CHUNK])
                link.timing.trace.event("tx_done", message, counter=counter, size=len(frame))
                link.timing.trace.queue_depth(link.sock)
                link.timing.add("write", time.monotonic() - write_at)
            except (OSError, protocol.ProtocolError, ValueError) as exc:
                LOGGER.info("Sending to %s failed: %s", link.name, exc)
                link.close()
                return
            if idle_quiet.real(message):
                link.real_message()
            if is_ack:
                self._home_if_locked(link)

    def _dispatch(self, link: _Link, message) -> None:
        if isinstance(message, dict) and message.get('type') in _VIDEO_TYPES | {
                'screen_view_request', 'screen_view_result', 'screen_view_cancel', 'screen_ink'}:
            from core.screen_view_contract import from_wire
            try:
                message = from_wire(message, wrapped=getattr(link, 'platform', '') in ('ios', 'android'))
            except (TypeError, ValueError):
                return
        if not self._check_available():
            return
        if not self._book.group_payload_allowed(link.peer_id, message):
            return
        kind = message.get("type") if isinstance(message, dict) else None
        if not isinstance(kind, str):
            return
        if self.server_endpoint is not None:
            if kind.startswith('server_'):
                self._on_server(link, message)
            elif kind == protocol.MSG_PING:
                self._on_ping(link, message)
            return
        try:
            if kind not in (protocol.MSG_MOUSEMOVE, protocol.MSG_PING, protocol.MSG_ACK):
                with self._lock:
                    self._settle_cursor_locked(link)
            if kind == setup_once.MESSAGE:
                callback = getattr(self._book, "setup_once_received", None)
                if callback is not None and setup_once.read(message) is not None and self._setup_allowed(link, capability=setup_once.capability(message)):
                    callback(protocol.id_text(link.peer_id), link.key_id, message)
                return
            if kind == 'node_mode':
                node_session = getattr(self._book, 'node_session', None)
                with self._lock:
                    current = self._links.get(link.peer_id) is link and not link.closed.is_set()
                if node_session is not None and current:
                    try:
                        reply = node_session.receive(link.peer_id, message,
                                                     own_caps=link.own_caps, peer_caps=link.caps)
                        if reply is not None:
                            self.send(link.peer_id, reply)
                    except (ValueError, OSError, TypeError):
                        LOGGER.info('Node message rejected')
                return
            from core.group_runtime import CAPABILITY, MESSAGE_TYPES
            if kind in MESSAGE_TYPES:
                with self._lock:
                    current = self._links.get(link.peer_id) is link and not link.closed.is_set()
                if current and CAPABILITY in link.caps and CAPABILITY in link.own_caps:
                    self._callback("group", link.peer_id, message)
                return
            if kind == 'desk_power':
                from core.desk_power import transport_allowed
                def current():
                    with self._lock:
                        return self._links.get(link.peer_id) is link and not link.closed.is_set()
                if current() and transport_allowed(link.own_caps, link.caps, message,
                                                  secure=getattr(link, '_secure_endpoint', False)):
                    self._callback("desk_power", link.peer_id, message, current)
            elif kind == pip.MESSAGE:
                if self._screen_allowed(link):
                    self._screen_view_service.handle(link.session, message)
            elif kind == 'app_beam':
                if self._app_beam_allowed(link):
                    self._app_beam_service.handle(link.session, message)
            elif isinstance(kind, str) and kind.startswith("reverse_"):
                if link.reverse is not None and self._book.group_payload_allowed(link.peer_id, message):
                    link.reverse.handle(message)
            elif kind == portal_wire.MESSAGE:
                clean = portal_wire.read(message)
                if clean is not None and self._portal_allowed(link):
                    self._portal_peek_service.handle(link.session, clean)
            elif kind in ('screen_view_request', 'screen_view_result', 'screen_view_cancel', 'screen_ink'):
                if self._screen_stream_allowed(link):
                    self._screen_stream_service.handle(link.peer_id, message, session=link.session)
            elif kind in _VIDEO_TYPES:
                stream = getattr(self, '_screen_stream_service', None)
                if (self._screen_stream_allowed(link) and stream.owns(link.peer_id, session=link.session)):
                    stream.handle(link.peer_id, message, session=link.session)
                    return
                if self._video_allowed(link):
                    from core.video_contract import validate
                    try:
                        clean = validate(message)
                    except (TypeError, ValueError):
                        return
                    self._video_service.handle(link, clean)
            elif kind in _HEADLESS_TYPES:
                from core.headless_media import validate
                with self._lock:
                    current = self._links.get(link.peer_id) is link and not link.closed.is_set()
                required = ('headless_display_v1', 'display_peer_v1', 'displays')
                if (self._headless_service is not None and current
                        and all(cap in link.caps and cap in link.own_caps for cap in required)):
                    try:
                        clean = validate(message)
                    except (TypeError, ValueError):
                        return
                    self._headless_service.handle(link, clean)
            elif kind in _AUDIO_TYPES:
                with self._lock:
                    current = self._links.get(link.peer_id) is link and not link.closed.is_set()
                if self._audio_service is not None and current:
                    self._audio_service.handle(link, message)
            elif isinstance(kind, str) and kind.startswith('beam_'):
                self._on_beam(link, message)
            elif kind in protocol.INPUT_TYPES:
                self._on_input(link, message)
            elif kind == key_routes.MESSAGE:
                self._on_key_route(link, message)
            elif kind == protocol.MSG_FOCUS:
                self._on_focus(link, message)
            elif kind == protocol.MSG_SHARED_FOCUS:
                if self._shared_pointer_capable(link):
                    read = protocol.read_shared_focus(message)
                    if read is not None:
                        self._callback("shared_focus", link.peer_id, read)
            elif kind == protocol.MSG_CROSSING_HOLD:
                self._on_crossing_hold(link, message)
            elif kind == protocol.MSG_CLIPBOARD:
                self._on_clipboard(link, message)
            elif kind == clipboard_core.MESSAGE:
                if clipboard_core.CAPABILITY in link.caps and clipboard_core.CAPABILITY in link.own_caps:
                    with self._lock:
                        token = (link, self._visit, self._clipboard_stamp())
                        current = self._links.get(link.peer_id) is link and not link.closed.is_set()
                    if current:
                        self.clipboard_channel.receive(link.peer_id, message, token)
            elif kind == protocol.MSG_FILE:
                if (self._file_allowed(link)
                        and protocol.read_file(message, link.file_frame_budget()) is not None):
                    self._callback("file", link.peer_id, message)
            elif kind == protocol.MSG_FILE_DRAG:
                required = protocol.FILE_DRAG_REQUIRED
                if (all(cap in link.caps and cap in link.own_caps for cap in required)
                        and protocol.read_file_drag(message) is not None):
                    self._callback("file_drag", link.peer_id, message)
            elif kind == protocol.MSG_ARRANGEMENT:
                read = protocol.read_arrangement_v6(message, time.time())
                if read is not None:
                    self._callback("arrangement", link.peer_id, read)
            elif kind == protocol.MSG_DESKTOP_ACTION:
                if self._desktop_action_allowed(link) and protocol.read_desktop_action(message) is not None:
                    self._callback("desktop_action", link.peer_id, message)
            elif kind == protocol.MSG_SETTINGS:
                parsed = protocol.read_message(message)
                if parsed is not None and "settings" in link.caps:
                    self._callback("settings", link.peer_id, parsed[1])
            elif kind == protocol.MSG_IDENTIFY_SCREENS:
                labels = protocol.read_identify_screens(message)
                if labels is not None and "identify_screens" in link.caps and "identify_screens" in link.own_caps:
                    self._callback("identify", link.peer_id, labels)
            elif kind == protocol.MSG_POINTER_STYLE:
                self._on_pointer_style(link, message)
            elif kind == protocol.MSG_PING:
                self._on_ping(link, message)
            elif kind == protocol.MSG_PAIRED:
                ids = protocol.read_paired(message)
                if ids is not None:
                    self._callback("paired", link.peer_id, ids)
            elif kind in phone_layout.LEGACY_WIRE_TYPES and self._phone_layout_allowed(link):
                phone_layout.handle_legacy_message(link.peer_id, message)
                self._callback("phone_layout", link.peer_id, message)
        except Exception:
            LOGGER.exception("A %r from %s could not be dealt with", kind, link.name)

    def _on_pointer_style(self, link: _Link, message) -> None:
        parsed = (pointer_style.parse_message(message)
                  if isinstance(message, dict) and "type" in message
                  else pointer_style.parse_data(message))
        if parsed is None:
            return
        snapshot = None
        notify = False
        with self._lock:
            if pointer_style.CAPABILITY not in link.own_caps:
                return
            active = self._category_owners["mouse"] is link if self._independent_mode else self._owner is link
            if not active:
                return
            snapshot = self.pointer_style.apply(parsed)
            notify = snapshot is not None
        if notify:
            self._callback("pointer_style", snapshot)

    def _on_ping(self, link: _Link, message) -> None:
        read = protocol.read_ping(message)
        if read is None:
            return
        if link.disk_usage_enabled and "disk_usage" in read:
            link.disk_usage.update(read["disk_usage"], age_ms=read.get('disk_usage_age_ms'))
        if not link.response_time_enabled:
            if link.disk_usage_enabled:
                link.post(protocol.ping_msg())
            return
        if "rtt_ms" in read:
            link.peer_response_time.report(read["rtt_ms"])
        if "echo" in read:
            link.response_time.echoed(read["echo"])
        elif "probe" in read:
            link.post(protocol.ping_msg(echo=read["probe"], rtt_ms=link.response_time_ms))
        self._callback("response_time", link.peer_id)

    # Input (sections 3, 4 and 10)

    def _cursor_safe_locked(self, link, read=None):
        if (self.cursor_concealment() is not True or link.cursor_disabled
                or link.cursor_unsettled_truth is not None
                or self._owner is not link or self._input_mode not in ('both', 'mouse')
                or self._independent_mode or getattr(link, '_secure_endpoint', False)
                or link.held or link.pointer_gesture or self._unlocking.is_set()
                or self._beam_input_fenced()
                or self._display_peer_zone is not None
                or self.local_motion is not None and (self.local_motion_enabled is None or self.local_motion_enabled())):
            return False
        desktop = self._desktop_module()
        if not getattr(desktop, 'cursor_concealment_supported', True):
            return False
        monitors, point = desktop.monitors(), desktop.cursor_position()
        display_map = getattr(desktop, 'display_map', lambda: {})()
        # Keep real and visual positions on one density and away from every seam.
        margin = 64 + sum(abs(v) for v in link.cursor_motion.offset)
        if read is not None:
            samples = read.get('samples', ((read['dx'], read['dy']),))
            preview = copy.copy(self.input_scale)
            for dx, dy in samples:
                if dx*read['dx'] < 0 or dy*read['dy'] < 0 or dx*read['dy'] != dy*read['dx']:
                    return False
                dx, dy = preview.move(dx, dy) if preview is not None else (dx, dy)
                margin += abs(dx)+abs(dy)

        def inside(rect):
            return (rect.x+margin < point[0] < rect.right-margin
                    and rect.y+margin < point[1] < rect.bottom-margin)

        if not any(inside(rect) for rect in monitors):
            return False
        for _peer, model in self._armed:
            if model._at_edge(monitors, point, display_map):
                return False
            if model.display:
                rect = display_map.get(model.display)
                if not isinstance(rect, crossing.Rect) or not inside(rect):
                    return False
        return True

    def _cursor_place_locked(self, link, target, truth):
        desktop = self._desktop_module()
        motion = link.cursor_motion
        due = motion.next_at
        link.cursor_unsettled_truth = truth
        motion.next_at = None
        for attempt, point in enumerate((target, truth)):
            try:
                desktop.set_cursor_position(*point)
            except Exception:
                # A failed setter can still have moved the pointer.
                pass
            actual = desktop.cursor_position()
            motion.output = tuple(a+b-c for a, b, c in zip(motion.truth, actual, truth))
            link.cursor_point = actual
            if attempt == 0 and actual == target:
                motion.next_at = due
                link.cursor_unsettled_truth = None
                return

        # The platform can clip a warp or report another pointer position. Give the
        # unpredicted point one try, then resume ordinary injection at the readback.
        # Concealment stays off for this link so subsequent input cannot repeat the miss.
        LOGGER.warning('Cursor concealment disabled for %s: placement missed %s; '
                       'settled towards %s at %s', link.name, target, truth, actual)
        link.cursor_disabled = True
        link.cursor_safe = False
        link.cursor_unsettled_truth = None
        motion.flush()

    def _cursor_budget_locked(self, link, elapsed):
        if elapsed <= .008:
            link.cursor_slow = 0
            return True
        link.cursor_safe = False
        link.cursor_slow += 1
        # One descheduled thread is not a slow method: on a loaded Mac a single 10-15 ms
        # outlier switched concealment off for the whole link in three of four runs. The move
        # still settled correctly, so only a sustained cost should stop concealment.
        if link.cursor_slow >= CURSOR_SLOW_LIMIT:
            link.cursor_disabled = True
            LOGGER.warning('Cursor concealment disabled for %s: receiver overhead %.2f ms exceeds 8 ms '
                           '%d times in a row', link.name, elapsed*1000, link.cursor_slow)
        self._settle_cursor_locked(link)
        return False

    def _settle_cursor_locked(self, link):
        motion = link.cursor_motion
        if link.cursor_unsettled_truth is not None or any(motion.offset):
            point = self._desktop_module().cursor_position()
            truth = (link.cursor_unsettled_truth if link.cursor_unsettled_truth is not None
                     else tuple(a-b for a, b in zip(point, motion.offset)))
            self._cursor_place_locked(link, truth, truth)
        motion.flush()
        link.cursor_point = None

    def _cursor_tick(self, link):
        try:
            with self._lock:
                cursor_at = time.perf_counter()
                if (link.closed.is_set() or self._links.get(link.peer_id) is not link
                        or not self._book.group_input_allowed(link.peer_id)
                        or not self._check_available() or not self._cursor_safe_locked(link)):
                    self._settle_cursor_locked(link)
                    self._cursor_budget_locked(link, time.perf_counter()-cursor_at)
                    return
                point = self._desktop_module().cursor_position()
                if link.cursor_point is not None and point != link.cursor_point:
                    self._settle_cursor_locked(link)
                    self._cursor_budget_locked(link, time.perf_counter()-cursor_at)
                    return
                truth = tuple(a-b for a, b in zip(point, link.cursor_motion.offset))
                delta = link.cursor_motion.tick(time.monotonic())
                if any(delta):
                    self._cursor_place_locked(link, tuple(a+b for a, b in zip(point, delta)), truth)
                self._cursor_budget_locked(link, time.perf_counter()-cursor_at)
        except Exception:
            link.cursor_motion.next_at = None
            LOGGER.exception('Cursor concealment from %s could not be applied', link.name)
            self._input_error_status(link)

    def _on_input(self, link: _Link, message) -> None:
        if not self._check_available():
            return
        read = protocol.read_input(message)
        if read is None:
            return
        permission = self._input_permission()
        if permission:
            with self._lock:
                after = self._end_locked(link, why=permission)
                self._release_key_routes_locked(link)
            link.dealt_with(read["seq"])
            self._run(after)
            return
        after = []
        lock_at = time.monotonic()
        try:
            with self._lock:
                link.timing.add("input_lock", time.monotonic() - lock_at)
                cursor_at = time.perf_counter()
                cursor_active = (link.cursor_motion.next_at is not None
                                 or link.cursor_unsettled_truth is not None or any(link.cursor_motion.offset))
                link.cursor_safe = read['type'] == protocol.MSG_MOUSEMOVE and self._cursor_safe_locked(link, read)
                if (not link.cursor_safe
                        or link.cursor_point is not None and self._desktop_module().cursor_position() != link.cursor_point):
                    self._settle_cursor_locked(link)
                link.cursor_overhead = time.perf_counter()-cursor_at
                if link.cursor_safe or cursor_active:
                    self._cursor_budget_locked(link, link.cursor_overhead)
                if self._owner is link and not self._display_peer_valid_locked():
                    after += self._cancel_display_peer_locked(link)
                shared_drivers = self._shared_drivers_map()
                takes = (not self._beam_input_fenced() or self._releases_held(link, read)) and (
                         (link in self._lease_modes or self._owner is link or id(link) in shared_drivers)
                         and read.get("origin") != link.own_id
                         and self._book.group_input_allowed(link.peer_id)
                         and self._takes(link, read))
                if takes:
                    if (self.beam_endpoint is not None and self.beam_endpoint.runtime is not None
                            and not self._beam_input_fenced()):
                        self.beam_endpoint.runtime.stop_all()
                    self._owner_input_at = time.monotonic()
                    if link in self._lease_modes:
                        self._lease_input_at[link] = self._owner_input_at
                    if read["type"] == protocol.MSG_MOUSEMOVE:
                        self._record_incoming_move(link, read)
                if not takes:
                    link.pointer_gesture.clear()
                elif self._unlocking.is_set():
                    link.pointer_gesture.clear()
                    if read["type"] == protocol.MSG_KEYUP:
                        link.swallowed_keys.discard(read.get("key"))
                    # Input that arrives while the lock screen clears is dropped, but a release of
                    # something injected before it still goes, or that key stays down after.
                    if self._releases_held(link, read):
                        self._inject_timed_locked(link, read)
                else:
                    samples = read.get("samples")
                    if samples:
                        self._apply_motion_path_locked(link, read, after)
                    else:
                        self._apply_input_locked(link, read, after)
        except Exception:
            LOGGER.exception("Input from %s could not be injected", link.name)
            self._input_error_status(link)
        finally:
            link.dealt_with(read["seq"])
        callbacks_at = time.monotonic()
        self._run(after)
        link.timing.add("input_callbacks", time.monotonic() - callbacks_at)

    @property
    def crossing_held(self):
        # Native backends read this under their runtime lock; taking _lock would invert input dispatch's locks.
        link = self._category_owners["mouse"] if self._independent_mode else self._owner
        return bool(link is not None and getattr(link, "crossing_hold", False))

    def _crossings_held_locked(self, link):
        return self.edges_held() or getattr(link, "crossing_hold", False)

    def crossing_hold_changed(self, *, notify=True):
        with self._lock:
            for _peer, model in self._armed:
                model.reset()
            if self.local_motion_cancel is not None:
                self.local_motion_cancel()
            link = self._category_owners["mouse"] if self._independent_mode else self._owner
            state = getattr(link, "crossing_hold_state", None)
            if notify and state is not None and not link.closed.is_set():
                link.post(protocol.crossing_hold_msg(**state, accepted=True, local_held=bool(self.local_crossing_paused())))

    def _on_crossing_hold(self, link, message):
        read = protocol.read_crossing_hold(message)
        cap = protocol.CROSSING_HOLD_CAPABILITY
        if read is None or cap not in link.caps or cap not in link.own_caps:
            return
        peers, zones = self._settings_now()
        with self._lock:
            pointer = (self._category_owners["mouse"] is link if self._independent_mode
                       else self._owner is link and self._input_mode in ("both", "mouse"))
            accepted = (self._links.get(link.peer_id) is link and not link.closed.is_set() and pointer
                        and self._book.group_input_allowed(link.peer_id)
                        and read["visit_route"] == link.visit_route
                        and link.visit_route <= read["route"] <= link.route
                        and read["request_id"] >= link.crossing_hold_request)
            if accepted and read["request_id"] == link.crossing_hold_request:
                accepted = read["held"] == link.crossing_hold
            if accepted:
                changed = link.crossing_hold != read["held"]
                link.crossing_hold = read["held"]
                link.crossing_hold_request = read["request_id"]
                link.crossing_hold_state = read
                if not self._zones_live:
                    self._arm_locked(peers, zones)
                if changed:
                    self.crossing_hold_changed(notify=False)
            link.post(protocol.crossing_hold_msg(**read, accepted=accepted, local_held=bool(self.local_crossing_paused())))

    def _local_or_zones_locked(self, link: _Link, read: dict, after: list, geometry=None) -> bool:
        if self._crossings_held_locked(link):
            return False
        if self._display_peer_zone is not None:
            return self._zones_locked(link, read, after, geometry=geometry)
        callback = self.local_motion
        if callback is not None and (self.local_motion_enabled is None or self.local_motion_enabled()):
            if self.input_scale is not None:
                read["dx"], read["dy"] = self.input_scale.move(read["dx"], read["dy"])
                read["_scaled"] = True
            consumed, suppress = callback(read["dx"], read["dy"], dict(link.held))
            geometry = None  # The local action can warp the pointer.
            if consumed:
                return True
            if suppress:
                # Arrival guards cover machine zones too; a local warp cannot immediately
                # hand the still-held remote lease to a peer at its destination.
                return False
        return self._zones_locked(link, read, after, geometry=geometry)
    def _apply_motion_path_locked(self, link, read, after):
        desktop = self._desktop_module()
        pointer, monitors = desktop.cursor_position(), desktop.monitors()
        self._match_pointer_displays(link, point=pointer)
        display_map = getattr(desktop, "display_map", lambda: {})()
        geometry = (monitors, pointer, display_map)
        scale = max(1.0, self.input_scale.motion_scale if self.input_scale is not None else 1.0)
        radius_x = sum(abs(dx) for dx, _dy in read["samples"]) * scale
        radius_y = sum(abs(dy) for _dx, dy in read["samples"]) * scale
        # Fractional scaling can contribute another pixel; display edges accept a 1.5 px
        # approach. A stationary axis needs neither margin and can stay against an unused wall.
        if radius_x:
            radius_x += 2.5
        if radius_y:
            radius_y += 2.5

        def inside(screen):
            x, y = pointer
            return ((screen.x + radius_x < x < screen.right - radius_x if radius_x else screen.x <= x <= screen.right)
                    and (screen.y + radius_y < y < screen.bottom - radius_y if radius_y else screen.y <= y <= screen.bottom))

        local_motion = self.local_motion is not None and (
            self.local_motion_enabled is None or self.local_motion_enabled())
        # A display-peer zone or a local-actions hook must see every individual movement.
        safe = (self._display_peer_zone is None and not local_motion
                and any(inside(screen) for screen in monitors))
        if any(kind == "button" for kind, _name in link.held):
            # A straight axis-aligned drag retains the old fast path; bends and reversals
            # must reach the application as individual movements, even away from walls.
            safe = safe and (
                all(dy == 0 and (dx == 0 or dx * read["dx"] > 0) for dx, dy in read["samples"])
                or all(dx == 0 and (dy == 0 or dy * read["dy"] > 0) for dx, dy in read["samples"]))
        for _peer, model in self._armed:
            if model.display:
                screen = display_map.get(model.display) if isinstance(display_map, dict) else None
                safe = safe and isinstance(screen, crossing.Rect) and inside(screen)
            if safe and model._at_edge(monitors, pointer, display_map):
                safe = False
        each = self._display_peer_zone is not None or local_motion
        samples = read["samples"]
        if (not safe and len(samples) > 1
                and (not each and len(samples) > MOTION_REPLAY_SAMPLES
                     or self._move_seconds * len(samples) > MOTION_REPLAY_SECONDS)):
            self._apply_collapsed_locked(link, read, after, geometry, each=each)
            return
        began = time.monotonic()
        # Every sample still feeds pressure and decay. Native movement is combined only when
        # no moving axis can reach a wall and no drag needs the intermediate path.
        # A stationary axis may already be against an unused wall.
        scaled_dx = scaled_dy = 0
        for index, (dx, dy) in enumerate(samples):
            if self._owner is not link:
                return
            left = len(samples) - index
            if (index and not safe and left > 1
                    and time.monotonic() - began + self._move_seconds * left > MOTION_REPLAY_SECONDS):
                self._apply_collapsed_locked(link, dict(read, samples=samples[index:]), after,
                                             self._geometry_now(), each=each)
                return
            segment = dict(read, dx=dx, dy=dy)
            was_live = self._zones_live
            if safe:
                self._zones_locked(link, segment, after, geometry=geometry)
                if self.input_scale is not None:
                    part_dx, part_dy = self.input_scale.move(dx, dy)
                    scaled_dx += part_dx
                    scaled_dy += part_dy
            else:
                if geometry is None:
                    geometry = (desktop.monitors(), desktop.cursor_position(),
                                getattr(desktop, "display_map", lambda: {})())
                self._apply_input_locked(link, segment, after, geometry=geometry)
                geometry = None
            if was_live and not self._zones_live:
                return
        if safe:
            if self.input_scale is not None:
                self._inject_timed_locked(link, dict(read, dx=scaled_dx, dy=scaled_dy), scaled=True, geometry=geometry)
            else:
                self._inject_timed_locked(link, read, geometry=geometry)
            self._note_move_seconds(time.monotonic() - began)

    def _geometry_now(self):
        desktop = self._desktop_module()
        return desktop.monitors(), desktop.cursor_position(), getattr(desktop, "display_map", lambda: {})()

    def _note_move_seconds(self, elapsed):
        self._move_seconds = elapsed if elapsed >= VERY_SLOW_MOVE_SECONDS else min(elapsed, self._last_move_seconds)
        self._last_move_seconds = elapsed

    def _push_wall_locked(self, link, read, samples, after, geometry):
        monitors, pointer, display_map = geometry
        used, feedback = 0, []
        try:
            for dx, dy in samples:
                if not any(model.armed and model._outward(dx, dy) > 0
                           and model._at_edge(monitors, pointer, display_map) for _peer, model in self._armed):
                    break
                self._held_place, step = [], []
                if not self._zones_locked(link, dict(read, dx=dx, dy=dy), step,
                                          geometry=(monitors, pointer, display_map)):
                    break
                used, feedback = used + 1, step
                if self._held_place:
                    pointer = self._held_place[-1]
                if self._owner is not link or not self._zones_live:
                    break
        finally:
            self._held_place = None
        after.extend(feedback)
        return used, pointer

    def _collapsed_run(self, samples, monitors, pointer, splits):
        preview = copy.copy(self.input_scale)
        x, y = pointer

        def screen_at(x, y, margin):
            return next((screen for screen in monitors
                         if screen.x + margin <= x <= screen.right - margin
                         and screen.y + margin <= y <= screen.bottom - margin), None)

        def sides(screen, x, y):
            return {side for side, touching in (("left", x <= screen.x), ("right", x >= screen.right),
                                                ("top", y <= screen.y), ("bottom", y >= screen.bottom)) if touching}

        rim = screen_at(x, y, 0)
        leaning = sides(rim, x, y) if rim is not None else set()
        allowed = WALL_LOSS_PX if self._move_seconds > SLOW_MOVE_SECONDS else 0
        away = allowed if splits == WALL_SPLITS else WALL_LOSS_PX
        lost, reached, turned = {}, None, {}
        for index, (dx, dy) in enumerate(samples):
            step_x, step_y = preview.move(dx, dy) if preview is not None else (dx, dy)
            next_x, next_y = x + step_x, y + step_y
            inside = screen_at(next_x, next_y, 1)
            rim = inside or rim
            touching = sides(rim, next_x, next_y) if inside is None and rim is not None else set()
            if touching:
                kept_x = min(rim.right, max(rim.x, next_x))
                kept_y = min(rim.bottom, max(rim.y, next_y))
                for side in touching:
                    lost[side] = lost.get(side, 0) + (abs(next_x - kept_x) if side in ("left", "right")
                                                      else abs(next_y - kept_y))
                next_x, next_y = kept_x, kept_y
            if touching - leaning and reached is None:
                reached = index + 1
            if splits and any(lost.get(side, 0) > allowed for side in touching - leaning):
                return reached, True
            for side in leaning:
                if side in touching:
                    turned.pop(side, None)
                elif splits and lost.get(side, 0) > away:
                    turned.setdefault(side, index)
                    off = {"left": next_x - rim.x, "right": rim.right - next_x,
                           "top": next_y - rim.y, "bottom": rim.bottom - next_y}[side]
                    if off > away:
                        return turned[side], True
            x, y = next_x, next_y
            if preview is not None:
                next_scale = copy.copy(preview)
                self._match_pointer_displays(self._owner, point=(x, y), scale=next_scale)
                if next_scale._physical != preview._physical:
                    return index + 1, False
        return len(samples), False

    def _apply_collapsed_locked(self, link, read, after, geometry, each=False):
        """Keep native calls combined between density transitions and the first wall approach.

        Projection uses the same per-axis gain and fractional carry as injection. A run ends
        after the sample that enters a different density; the next run reads the actual cursor.
        """
        samples = read["samples"]
        offset, splits = 0, WALL_SPLITS
        while offset < len(samples):
            monitors, pointer, display_map = geometry
            began, was_live = time.monotonic(), self._zones_live
            place = pointer
            if not each and self._armed:
                used, place = self._push_wall_locked(link, read, samples[offset:], after, geometry)
                offset += used
                if self._owner is not link or (was_live and not self._zones_live):
                    return
                if offset == len(samples):
                    self._desktop_module().set_cursor_position(*place)
                    self._note_move_seconds(time.monotonic() - began)
                    return
            self._match_pointer_displays(link, point=place)
            count, at_wall = self._collapsed_run(samples[offset:], monitors, place, splits)
            splits -= at_wall
            part = samples[offset:offset + count]
            offset += count
            move = {key: value for key, value in read.items() if key != "samples"}
            move.update(dx=sum(dx for dx, _dy in part), dy=sum(dy for _dx, dy in part))
            if each:
                self._apply_input_locked(link, move, after, geometry=geometry)
            else:
                zones_at = time.monotonic()
                consumed = self._zones_locked(link, move, after, geometry=(monitors, place, display_map))
                link.timing.add("zones", time.monotonic() - zones_at)
                if not consumed and self._owner is link:
                    scaled_dx, scaled_dy = place[0] - pointer[0], place[1] - pointer[1]
                    for dx, dy in part:
                        part_dx, part_dy = self.input_scale.move(dx, dy) if self.input_scale is not None else (dx, dy)
                        scaled_dx += part_dx
                        scaled_dy += part_dy
                    self._inject_timed_locked(link, dict(move, dx=scaled_dx, dy=scaled_dy), scaled=True, geometry=geometry)
                self._note_move_seconds(time.monotonic() - began)
            if self._owner is not link or (was_live and not self._zones_live):
                return
            if offset < len(samples):
                geometry = self._geometry_now()

    @staticmethod
    def _is_phone_link(link: _Link) -> bool:
        return getattr(link, "platform", "") in ("ios", "android") or not getattr(link, "port", 0)

    def _apply_laser_shortcut_locked(self, link: _Link, read: dict, after: list) -> bool:
        kind = read["type"]
        if kind not in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP):
            return False
        key = read.get("key")
        if key in link.swallowed_keys:
            if kind == protocol.MSG_KEYUP:
                link.swallowed_keys.discard(key)
            return True
        if read.get("pointer_gesture") or link.pointer_gesture:
            return False
        if kind == protocol.MSG_KEYUP:
            return False
        if ("key", key) in link.held:
            return False
        if not self._is_phone_link(link):
            return False
        held_keys = {name for item_kind, name in link.held if item_kind == "key"}
        if link in self._lease_modes:
            for other in self._lease_modes:
                held_keys.update(name for item_kind, name in other.held if item_kind == "key")
        if not pointer_style.is_laser_shortcut(key, held_keys):
            return False
        link.swallowed_keys.add(key)
        if pointer_style.CAPABILITY in link.own_caps and self._callbacks.get("pointer_style") is not None:
            snapshot = self.pointer_style.toggle_laser()

            def _apply_laser(state=snapshot) -> None:
                cb = self._callbacks.get("pointer_style")
                ok = cb is not None
                if cb is not None:
                    try:
                        if cb(state) is False:
                            ok = False
                    except Exception:
                        LOGGER.exception("The pointer_style callback failed")
                        ok = False
                if not ok:
                    with self._lock:
                        self.pointer_style.clear()
                    self._set_status(ServerState.CONNECTED, tr(pointer_style.LASER_UNAVAILABLE_STATUS))

            after.append(_apply_laser)
        else:
            self.pointer_style.clear()
            after.append(lambda: self._set_status(ServerState.CONNECTED, tr(pointer_style.LASER_UNAVAILABLE_STATUS)))
        return True

    def _apply_input_locked(self, link, read, after, geometry=None):
        if read["type"] == protocol.MSG_MOUSEMOVE:
            self._match_pointer_displays(link, point=geometry[1] if geometry is not None else None)
        if self._apply_laser_shortcut_locked(link, read, after):
            return
        zones_at = began = time.monotonic()
        consumed = read["type"] == protocol.MSG_MOUSEMOVE and self._local_or_zones_locked(link, read, after, geometry=geometry)
        link.timing.add("zones", time.monotonic() - zones_at)
        if not consumed:
            # Local motion callbacks can move the pointer before seam clipping.
            if self.local_motion is not None:
                geometry = None
            self._inject_timed_locked(link, read, geometry=geometry)
        if read["type"] == protocol.MSG_MOUSEMOVE:
            self._note_move_seconds(time.monotonic() - began)

    def _record_incoming_move(self, link: _Link, read: dict) -> None:
        now = time.monotonic()
        if link.incoming_moves_at is None or now - link.incoming_move_last_at > 1.0:
            link.incoming_moves_at = now
            link.incoming_move_count = link.incoming_dx = link.incoming_dy = link.incoming_largest = 0
        dx, dy = abs(int(read["dx"])), abs(int(read["dy"]))
        link.incoming_move_count += 1
        link.incoming_dx += dx
        link.incoming_dy += dy
        link.incoming_largest = max(link.incoming_largest, dx, dy)
        link.incoming_move_last_at = now
        if now - link.incoming_moves_at < 1.0:
            return
        LOGGER.debug("incoming moves from %s: %d moves, |dx| sum %d, |dy| sum %d, largest %d in the last second",
                     link.name, link.incoming_move_count, link.incoming_dx, link.incoming_dy, link.incoming_largest)
        link.incoming_moves_at = now
        link.incoming_move_count = link.incoming_dx = link.incoming_dy = link.incoming_largest = 0

    def _input_error_status(self, link: _Link) -> None:
        """Says in the status that this peer's input is not being injected, as ReceiverServer did:
        at most once per INJECTION_ERROR_STATUS_INTERVAL_SECONDS a link, since a broken injector
        fails on every event."""
        now = time.monotonic()
        if now - link.input_error_at < INJECTION_ERROR_STATUS_INTERVAL_SECONDS:
            return
        link.input_error_at = now
        who = peerlist.label_for(self._settings_now()[0], peer_id=protocol.id_text(link.peer_id)) or link.name
        self._set_status(ServerState.CONNECTED, tr("Input error from {name}; see log").format(name=who))

    def _inject_timed_locked(self, link: _Link, read: dict, *, scaled=False, geometry=None) -> None:
        if self._beam_input_fenced() and not self._releases_held(link, read):
            return
        began = time.monotonic()
        try:
            self._inject_locked(link, read, scaled=scaled, geometry=geometry)
        finally:
            elapsed = time.monotonic() - began
            link.timing.add("inject", elapsed)
            now = time.monotonic()
            if elapsed >= SLOW_INJECTION_SECONDS and now - link.slow_injection_at >= SLOW_INJECTION_LOG_INTERVAL_SECONDS:
                link.slow_injection_at = now
                calls = {
                    protocol.MSG_KEYDOWN: "inject_key",
                    protocol.MSG_KEYUP: "inject_key",
                    protocol.MSG_MOUSEMOVE: "inject_mouse_move",
                    protocol.MSG_MOUSEDOWN: "inject_mouse_button",
                    protocol.MSG_MOUSEUP: "inject_mouse_button",
                    protocol.MSG_SCROLL: "inject_scroll",
                    protocol.MSG_GESTURE: "inject_gesture",
                    protocol.MSG_TEXT: "inject_text",
                }
                LOGGER.warning(
                    "slow input injection from %s: %s took %.1f ms in injector.%s",
                    link.name, read["type"], elapsed * 1000, calls.get(read["type"], "unknown"),
                )

    def _releases_held(self, link: _Link, read: dict) -> bool:
        if read["type"] == protocol.MSG_INPUT_LANGUAGE:
            return (self._keyboard_sync_enabled()
                    and protocol.INPUT_LANGUAGE_CAPABILITY in link.own_caps
                    and protocol.INPUT_LANGUAGE_CAPABILITY in link.caps)
        if read['type'] == protocol.MSG_GAMEPAD:
            return bool(read['report'].neutral and self._gamepad is not None
                        and self._gamepad[0] is link)
        if read["type"] == protocol.MSG_KEYUP:
            return ("key", read["key"]) in link.held
        if read["type"] == protocol.MSG_MOUSEUP:
            return ("button", read["button"]) in link.held
        return False

    def _takes(self, link: _Link, read: dict) -> bool:
        """Whether this machine acts on this input at all: a message its capabilities do not cover
        is dropped, and still acknowledged (section 2)."""
        category = "mouse" if read.get("pointer_gesture") else input_category(read["type"])
        mode = self._lease_modes.get(link, self._input_mode)
        if mode not in ("both", category):
            return False
        if read["type"] == protocol.MSG_INPUT_LANGUAGE:
            return (self._keyboard_sync_enabled()
                    and protocol.INPUT_LANGUAGE_CAPABILITY in link.own_caps
                    and protocol.INPUT_LANGUAGE_CAPABILITY in link.caps)
        if read['type'] == protocol.MSG_GAMEPAD:
            return (protocol.GAMEPAD_CAPABILITY in link.own_caps
                    and protocol.GAMEPAD_CAPABILITY in link.caps)
        if read["type"] == protocol.MSG_TEXT:
            return read["text"] is not None and "text" in link.own_caps and hasattr(self._injector_module(), "inject_text")
        if read["type"] == protocol.MSG_GESTURE:
            return "gestures" in link.own_caps
        if (read["type"] in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP)
                and read.get("key") in media_key_policy.MEDIA_KEYS and not self._media_keys_allowed()
                and not self._paired_media_allowed(link)):
            if read["type"] == protocol.MSG_KEYDOWN:
                self._key_refused(link, read["key"], "not_allowed")
            return self._releases_held(link, read)
        return True

    def _inject_locked(self, link: _Link, read: dict, pointer_gesture=False, *, scaled=False, geometry=None) -> None:
        self._interrupt_screen_consent()
        if not pointer_gesture and (read.get("pointer_gesture") or link.pointer_gesture):
            pending = link.pointer_gesture + [read]
            chord = tuple(
                (part["type"], part["key"], part["us"]) if part.get("pointer_gesture") else
                (part["type"], part["dy"], part["dx"], part["mode"]) if part["type"] == protocol.MSG_SCROLL else ()
                for part in pending)
            link.pointer_gesture.clear()
            if chord in _POINTER_GESTURE_CHORDS:
                try:
                    for part in pending:
                        self._inject_locked(link, part, pointer_gesture=True)
                finally:
                    for part in pending:
                        if part["type"] == protocol.MSG_KEYUP and ("key", part["key"]) in link.held:
                            self._inject_locked(link, part, pointer_gesture=True)
                return
            if any(allowed[:len(chord)] == chord for allowed in _POINTER_GESTURE_CHORDS):
                link.pointer_gesture = pending
                return
            if read.get("pointer_gesture"):
                return
        injector = self._injector_module()
        kind = read["type"]
        if (LinkResponder._keyboard_sync_enabled(self)
                and protocol.INPUT_LANGUAGE_CAPABILITY in getattr(link, "caps", ())
                and protocol.INPUT_LANGUAGE_CAPABILITY in getattr(link, "own_caps", ())):
            language = read.get("input_language")
            if language is not None:
                LinkResponder._request_keyboard_language(self, language)
        if kind == protocol.MSG_INPUT_LANGUAGE:
            return
        if kind == protocol.MSG_GAMEPAD:
            if link in self._gamepad_failed:
                return
            try:
                if self._gamepad is None:
                    if read['report'].neutral:
                        return
                    factory = self._gamepad_factory
                    if factory is None:
                        from core.gamepad_native import create_backend
                        factory = create_backend
                    self._gamepad = (link, factory())
                if self._gamepad[0] is not link:
                    return
                self._gamepad[1].update(read['report'])
            except Exception:
                self._gamepad_failed.add(link)
                self._release_gamepad_locked(link)
                raise
        elif kind in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP):
            down = kind == protocol.MSG_KEYDOWN
            was_held = ("key", read["key"]) in link.held
            routed_held = any(read["key"] in other.key_route_held for other in self._links.values())
            if link in self._lease_modes and not self._track_press_locked(
                    link, ("key", read["key"]), down, read["us"],
                    "mouse" if pointer_gesture else "keyboard"):
                return
            if down:
                link.held[("key", read["key"])] = read["us"]
            else:
                link.held.pop(("key", read["key"]), None)
            if routed_held and (not down or not was_held):
                return
            try:
                _key_injector(link, injector)(read["key"], down=down, us=read["us"])
                if not down:
                    self._pending_releases.pop(("key", read["key"]), None)
            except Exception:
                if not down:
                    item = ("key", read["key"])
                    if link in self._lease_modes:
                        category = "mouse" if pointer_gesture else "keyboard"
                        link.category_held[category][item] = read["us"]
                    link.held[item] = read["us"]
                raise
        elif kind == protocol.MSG_MOUSEMOVE:
            dx, dy = read["dx"], read["dy"]
            if scaled and not (dx or dy):
                return
            if not (scaled or read.get("_scaled")) and self.input_scale is not None and (dx or dy):
                dx, dy = self.input_scale.move(dx, dy)
                if not (dx or dy):
                    return
            seam_at = time.monotonic()
            dx, dy = self._clip_to_return_seam(dx, dy, geometry=geometry)
            link.timing.add("return_seam", time.monotonic() - seam_at)
            inject_at = time.monotonic()
            conceal = link.cursor_safe
            desktop = self._desktop_module() if conceal else None
            cursor_at = time.perf_counter()
            point = desktop.cursor_position() if conceal else None
            cursor_cost = time.perf_counter()-cursor_at
            offset = link.cursor_motion.offset
            injector.inject_mouse_move(dx, dy)
            if conceal:
                cursor_at = time.perf_counter()
                actual = desktop.cursor_position()
                if self._cursor_budget_locked(link, link.cursor_overhead+cursor_cost+time.perf_counter()-cursor_at):
                    delta = link.cursor_motion.receive(actual[0]-point[0], actual[1]-point[1], time.monotonic())
                    target = tuple(a+b for a, b in zip(point, delta))
                    truth = tuple(a-b for a, b in zip(actual, offset))
                    link.cursor_point = actual
                    if target != actual:
                        self._cursor_place_locked(link, target, truth)
                    self._cursor_budget_locked(link, link.cursor_overhead+cursor_cost+time.perf_counter()-cursor_at)
            link.timing.add("mouse_inject", time.monotonic() - inject_at)
        elif kind in (protocol.MSG_MOUSEDOWN, protocol.MSG_MOUSEUP):
            down = kind == protocol.MSG_MOUSEDOWN
            if link in self._lease_modes and not self._track_press_locked(
                    link, ("button", read["button"]), down, None, "mouse"):
                return
            if down:
                link.held[("button", read["button"])] = None
            else:
                link.held.pop(("button", read["button"]), None)
            try:
                injector.inject_mouse_button(read["button"], down=down)
            except Exception:
                if not down:
                    item = ("button", read["button"])
                    if link in self._lease_modes:
                        link.category_held["mouse"][item] = None
                    link.held[item] = None
                raise
        elif kind == protocol.MSG_SCROLL:
            dy, dx = read["dy"], read["dx"]
            if self.input_scale is not None:
                dy, dx = self.input_scale.wheel(dy, dx)
            inject_from_peer = getattr(injector, "inject_scroll_from_peer", None)
            phased = getattr(injector, "inject_scroll_phased", None)
            cap = protocol.SCROLL_PHASES_CAPABILITY
            if (phased is not None and (read.get("phase") or read.get("momentum"))
                    and cap in getattr(link, "caps", ()) and cap in getattr(link, "own_caps", ())):
                phased(dy, dx, read.get("phase", 0), read.get("momentum", 0))
            elif inject_from_peer is None:
                injector.inject_scroll(dy, dx, read["mode"])
            else:
                inject_from_peer(dy, dx, read["mode"], link.peer_platform)
        elif kind == protocol.MSG_GESTURE:
            injector.inject_gesture(read["name"])
        elif kind == protocol.MSG_TEXT:
            runs = text_runs(read["text"])
            if not runs:
                return
            released = []
            held = dict(link.held)
            if link in self._lease_modes:
                for other in self._lease_modes:
                    held.update(other.held)
            try:
                # Return/Tab and Windows Unicode packets still see the injected modifier state.
                # Bracket each physical modifier once; logical source presses remain held.
                for (held_kind, name), us in reversed(list(held.items())):
                    if held_kind == "key" and name.lower() in _TEXT_MODIFIERS:
                        injector.inject_key(name, down=False, us=us)
                        released.append((name, us))
                for run in runs:
                    if run in _TEXT_KEYS:
                        injector.inject_key(_TEXT_KEYS[run], down=True)
                        injector.inject_key(_TEXT_KEYS[run], down=False)
                    else:
                        injector.inject_text(run)
            finally:
                for name, us in reversed(released):
                    try:
                        injector.inject_key(name, down=True, us=us)
                    except Exception:
                        LOGGER.exception("Could not restore %r after text from %s", name, link.name)
                        self._input_error_status(link)

    def _track_press_locked(self, link, item, down, us, category):
        held = link.category_held[category]
        already = item in held
        other_held = any(item in presses for other in self._lease_modes
                         for name, presses in other.category_held.items()
                         if other is not link or name != category)
        if down:
            held[item] = us
            link.held[item] = us
            return already or not other_held
        if not already:
            return False
        del held[item]
        if not any(item in presses for presses in link.category_held.values()):
            link.held.pop(item, None)
        return not other_held

    def _clip_to_return_seam(self, dx: int, dy: int, geometry=None) -> Tuple[int, int]:
        if not self._armed or not (dx or dy):
            return dx, dy
        if geometry is None:
            desktop = self._desktop_module()
            monitors, pointer = desktop.monitors(), desktop.cursor_position()
            display_map = getattr(desktop, "display_map", lambda: {})()
        else:
            monitors, pointer, display_map = geometry
        bounds = crossing.union(monitors)
        earliest = 1.0
        for _peer, model in self._armed:
            screen = display_map.get(model.display) if model.display and isinstance(display_map, dict) else bounds
            if not isinstance(screen, crossing.Rect):
                screen = bounds
            if model.edge == "left" and dx < 0:
                distance, travel = pointer[0] - screen.x, -dx
                seam = (screen.x, pointer[1] + dy * max(0, distance) / travel)
            elif model.edge == "right" and dx > 0:
                distance, travel = screen.right - pointer[0], dx
                seam = (screen.right, pointer[1] + dy * max(0, distance) / travel)
            elif model.edge == "top" and dy < 0:
                distance, travel = pointer[1] - screen.y, -dy
                seam = (pointer[0] + dx * max(0, distance) / travel, screen.y)
            elif model.edge == "bottom" and dy > 0:
                distance, travel = screen.bottom - pointer[1], dy
                seam = (pointer[0] + dx * max(0, distance) / travel, screen.bottom)
            else:
                continue
            if distance < 0 or distance > travel:
                continue
            fraction = distance / travel
            point = (round(seam[0]), round(seam[1]))
            if fraction < earliest and model._at_edge(monitors, point, display_map):
                earliest = fraction
        if earliest == 1.0:
            return dx, dy
        return round(dx * earliest), round(dy * earliest)

    def _release_gamepad_locked(self, link: _Link) -> None:
        if self._gamepad is None or self._gamepad[0] is not link:
            return
        _owner, pad = self._gamepad
        self._gamepad = None
        try:
            from core.gamepad import Report
            pad.update(Report())
        except Exception:
            LOGGER.exception('Could not neutralise the virtual gamepad')
        finally:
            try:
                pad.close()
            except Exception:
                LOGGER.exception('Could not close the virtual gamepad')

    def _release_locked(self, link: _Link, let_go: bool = False) -> bool:
        """Let go of every key and button injected for this owner (section 4, step 1), then the
        injector's own record of what it holds, as the backstop. Returns True when a file drag
        kept its left button held for native hand-off."""
        kept_drag = False
        try:
            self._settle_cursor_locked(link)
        except Exception:
            # A refused pointer placement must never strand held keys or buttons.
            link.cursor_motion.flush()
            link.cursor_unsettled_truth = None
            link.cursor_point = None
            LOGGER.exception('Could not settle cursor while releasing %s', link.name)
            self._input_error_status(link)
        self._release_gamepad_locked(link)
        self._gamepad_failed.discard(link)
        link.pointer_gesture.clear()
        link.swallowed_keys.clear()
        injector = self._injector_module()
        routed_held = bool(link.key_route_held) or any(other.key_route_held for other in self._links.values())
        keep_drag = getattr(injector, "keep_drag", None)
        if let_go and ("button", "left") in link.held and keep_drag is not None and keep_drag(link.peer_id):
            # An owner going home holding the button leaves its release here. The native
            # adapter ends the drag under it before letting go, so the file is not dropped here.
            del link.held[("button", "left")]
            kept_drag = True
        for (kind, name), us in reversed(list(link.held.items())):
            if kind == "key" and (name in link.key_route_held
                    or any(name in other.key_route_held for other in self._links.values())):
                continue
            if self._independent_mode and any(
                    (kind, name) in other.held for other in self._lease_modes if other is not link):
                continue
            shared_others = [other for other in LinkResponder._shared_drivers_map(self).values()
                             if other is not link]
            if any((kind, name) in other.held for other in shared_others):
                continue
            # Another source rules out release_all as the retry backstop. Keep this
            # press recorded until its bounded targeted retry has also been attempted.
            for _ in range(2 if self._independent_mode or routed_held or shared_others else 1):
                try:
                    if kind == "key":
                        _key_injector(link, injector)(name, down=False, us=us)
                    else:
                        injector.inject_mouse_button(name, down=False)
                    self._pending_releases.pop((kind, name), None)
                    break
                except Exception:
                    LOGGER.exception("Could not release %r for %s", name, link.name)
            else:
                self._pending_releases[(kind, name)] = us
        link.held.clear()
        if link.key_route_held or any(other.key_route_held for other in self._links.values()):
            for held in link.category_held.values():
                held.clear()
            return kept_drag
        if self._independent_mode:
            for held in link.category_held.values():
                held.clear()
            # The backstop is process-wide: only the final lease can safely use it.
            if len(self._lease_modes) > 1:
                return kept_drag
        if any(other is not link for other in LinkResponder._shared_drivers_map(self).values()):
            return kept_drag
        release_all = getattr(injector, "release_all", None)
        if release_all is not None:
            try:
                release_all()
                self._pending_releases.clear()
            except Exception:
                LOGGER.exception("Could not release the keys %s was holding", link.name)
        return kept_drag

    # The zones (sections 5 and 8)

    def _notch_zone_for_focus(self, peer, focus):
        span = focus.get("notch_return")
        if span is None:
            return None
        desktop = self._desktop_module()
        monitors = desktop.monitors()
        displays = getattr(desktop, "display_map", lambda: {})()
        point = crossing.arrival_position(monitors, focus["edge"], focus["offset"],
                                          focus.get("display"), focus.get("side"), displays)
        screen = next(rect for rect in monitors if rect.x <= point[0] <= rect.right
                      and rect.y <= point[1] <= rect.bottom)
        display = next((key for key, rect in displays.items() if rect == screen), None)
        fraction = crossing.edge_offset(screen if display is not None else crossing.union(monitors),
                                         focus["edge"], point)
        half = (span[1] - span[0]) / 2
        zone = {"peer": protocol.id_text(peer), "kind": "edge", "side": focus["edge"],
                "contact_span": [max(0.0, fraction - half), min(1.0, fraction + half)]}
        if display is not None:
            zone["display"] = display
        return zone

    def _arm_locked(self, peers, zones, arrival_peer=None, landed=False) -> None:
        if self._input_mode == "keyboard" or (self._independent_mode and self._category_owners["mouse"] is None):
            self._disarm_locked()
            return
        owner = self._category_owners["mouse"] if self._independent_mode else self._owner
        if owner is None:
            self._armed, self._zones_live = [], False
            return
        try:
            active_zones = [
                zone for zone in zones
                if isinstance(zone, dict)
                and not ("contact_span" in zone and not crossing.is_hold_zone(zone)
                         and crossing.normalise_contact_span(zone.get("contact_span")) is None)
            ]
            route_zones = [zone for zone in active_zones if not crossing.is_hold_zone(zone)]
            layout_return = None
            if self._display_peer_zone is not None:
                active_zones = [self._display_peer_zone]
            elif self._way_back is not None:
                peer, display, side = self._way_back
                has_way = any(zone.get("peer") == peer and zone.get("kind") in ("edge", "part")
                              and zone.get("off") is not True for zone in route_zones)
                arrival_covered = any(zone.get("peer") == peer and zone.get("kind") in ("edge", "part")
                                      and zone.get("off") is not True
                                      and zone.get("display") == display and zone.get("side") == side
                                      for zone in route_zones)
                # A driver left out here has no zone, yet its input must still have a way home: with
                # none, every push went on to another machine and back. An explicitly
                # disabled arrival-side wrap stays off; the layout-facing return is added below.
                left_out = any(isinstance(entry, dict) and entry.get("id") == peer and entry.get("left_out") is True
                               for entry in peers or ())
                if (has_way or left_out) and not arrival_covered:
                    active_zones.append({"peer": peer, "kind": "edge", "display": display,
                                         "side": side, "target_side": crossing.OPPOSITE[side]})
            if self._display_peer_zone is None:
                peer = protocol.id_text(owner.peer_id)
                owner_entry = next((entry for entry in peers or ()
                                    if isinstance(entry, dict) and entry.get("id") == peer), None)
                facing = owner_entry.get("side") if owner_entry is not None else None
                # Notch and shortcut takes carry no arrival display/side, so _way_back cannot
                # supply their missing return. Even a left-out or route-less driver must keep
                # its layout-facing way home (GitHub #84), matching edge arrivals above.
                covered = any(zone.get("peer") == peer and zone.get("kind") in ("edge", "part")
                              and zone.get("off") is not True and zone.get("side", facing) == facing
                              and (zone.get("display") is None
                                   or isinstance(getattr(self._desktop_module(), "display_map", lambda: {})()
                                                 .get(zone["display"]), crossing.Rect))
                              and (zone.get("kind") != "part"
                                   or any(part in crossing.PARTS for part in zone.get("parts", ())))
                              for zone in active_zones if not crossing.is_hold_zone(zone))
                if facing in crossing.EDGES and not covered:
                    layout_return = {"peer": peer, "kind": "edge", "side": facing,
                                     "target_side": crossing.OPPOSITE[facing]}
            previous = self._armed
            from core import crossing_resistance

            provider = self._crossing_resistance_provider
            overrides = provider() if provider is not None else None

            def threshold(source, peer, target):
                return crossing_resistance.distance(overrides, source, peer, target, self._resistance)

            self._armed = zone_models(active_zones, peers, {owner.peer_id} | self._reach,
                                      self._resistance, self._notch_span, seam_distance=threshold)
            if layout_return is not None:
                # A reachable peer's overlapping corner or edge must not hide the way home.
                self._armed[:0] = zone_models([layout_return], peers, {owner.peer_id}, self._resistance,
                                             seam_distance=threshold)
            notch_models = zone_models([self._notch_return_zone], peers, {owner.peer_id}, self._resistance) \
                if getattr(self, "_notch_return_zone", None) is not None and self._display_peer_zone is None else []
            self._notch_return_model = notch_models[0][1] if notch_models else None
            self._armed[:0] = notch_models
            if arrival_peer is None:
                crossing.keep_grace(previous, self._armed)
                if self._display_peer_zone is None:
                    for peer, model in self._armed:
                        if peer == owner.peer_id and model.edge == facing and model._arrival_at is None:
                            old = next((old for old_peer, old in previous if old_peer == peer
                                        and old.edge == model.edge and old._arrival_at is not None
                                        and (old.display is None or model.display is None)), None)
                            if old is not None:
                                model._arrival_at, model._arrival_inward = old._arrival_at, old._arrival_inward
            # A take that lands the pointer on an edge holds every zone, not only the way back: a hand
            # still moving from the push that brought it here otherwise crossed the zone beside the
            # landing to a third machine. A take by the shortcut lands nowhere.
            for peer, model in self._armed:
                if arrival_peer is not None and (landed or peer == arrival_peer):
                    model.start_grace()
        except Exception:
            LOGGER.exception("Could not arm the zones for %s", owner.name)
            self._armed = []
        self._zones_live = True

    def _disarm_locked(self) -> None:
        self._armed, self._zones_live = [], False

    def _zones_locked(self, link: _Link, read: dict, after: list, geometry=None) -> bool:
        """Feeds one mouse move to the armed zones, first that holds the pointer winning. True when
        the move was used at an edge (held there, or crossed and the owner sent a `switch`)."""
        if not self._armed or self._crossings_held_locked(link):
            return False
        desktop = self._desktop_module()
        if geometry is None:
            display_map = getattr(desktop, "display_map", lambda: {})()
            monitors, pointer = desktop.monitors(), desktop.cursor_position()
        else:
            monitors, pointer, display_map = geometry
        for peer, model in self._armed:
            outcome = model.feed(monitors, pointer, float(read["dx"]), float(read["dy"]), display_map=display_map)
            if outcome.action == crossing.PASS:
                continue
            part = None
            if isinstance(model, crossing.PartEdge):
                target = display_map.get(model.display) if model.display else None
                fraction = crossing.edge_offset(target, model.edge, pointer) if isinstance(target, crossing.Rect) else crossing.display_fraction(monitors, model.edge, pointer)
                part = crossing.part_of(fraction)
            elif isinstance(model, crossing.CornerPush):
                part = model.corner
            if outcome.action == crossing.HOLD:
                if self._held_place is None:
                    desktop.set_cursor_position(*outcome.position)
                else:
                    self._held_place.append(outcome.position)
                after.append(lambda: self._callback("pressure", model.edge, outcome.pressure, False, part))
                return True
            offset = corner_offset(model.corner, model.edge) if isinstance(model, crossing.CornerPush) else outcome.offset
            # Built before disarming: a switch that cannot be built must not leave this machine with
            # no way out until the next focus.
            try:
                message = protocol.switch_v6(link.route, peer, outcome.edge, offset,
                                             display=outcome.display, side=outcome.side,
                                             notch_return=model is getattr(self, "_notch_return_model", None))
            except ValueError:
                LOGGER.exception("The zone at this machine's %s edge could not name where it leads", model.edge)
                try:
                    message = protocol.switch_v6(link.route, peer, outcome.edge, offset)
                except ValueError:
                    LOGGER.exception("The zone at this machine's %s edge could not cross", model.edge)
                    model.armed = True
                    model.reset()
                    return True
            self._disarm_locked()
            LOGGER.info("The pointer pushed through the zone at this machine's %s edge; asking %s to move its input on",
                        model.edge, link.name)
            link.post(message)
            after.append(lambda: self._callback("pressure", model.edge, 1.0, True, part))
            return True
        return False

    def rearm(self) -> None:
        """Rebuilds the zones from the settings as they are now, while an owner drives and they are
        live, so a change on the Crossing page applies at once. Never revives zones spent by a
        `switch` or a send-home."""
        with self._lock:
            self._generation += 1
        self._rearm_fresh()

    def _rearm_fresh(self) -> None:
        # The settings are read without the lock, so a change landing meanwhile is caught by the
        # generation and read again, rather than armed over by what was read before it.
        for _ in range(5):
            with self._lock:
                generation = self._generation
            peers, zones = self._settings_now()
            after = []
            with self._lock:
                if generation != self._generation:
                    continue
                if self._owner is not None and not self._display_peer_valid_locked():
                    after = self._cancel_display_peer_locked(self._owner)
                elif self._owner is not None and self._zones_live:
                    self._arm_locked(peers, zones)
            self._run(after)
            return

    def _display_peer_valid_locked(self):
        if self._display_peer_zone is None:
            return True
        try:
            if self._headless_input_binding is not None:
                owner = self._owner
                if (owner is None or self._resolve_headless_input_display_locked(
                        owner, self._headless_input_binding) != self._headless_input_display):
                    return False
            return self._desktop_module().display_map() == self._display_peer_topology
        except Exception:
            return False

    def _resolve_headless_input_display_locked(self, link, binding):
        service = self._headless_service
        required = ('headless_display_v1', 'display_peer_v1', 'displays')
        if (service is None or getattr(service, 'role', None) != 'source'
                or any(cap not in link.caps or cap not in link.own_caps for cap in required)
                or not service.authorised_input_binding(protocol.id_text(link.peer_id), binding)):
            return None
        desktop = self._desktop_module()
        resolver = getattr(desktop, 'display_index_for_id', None)
        if not callable(resolver):
            return None
        index = resolver(binding['display_id'])
        if (not isinstance(index, str) or not index.isdecimal()
                or str(int(index)) != index):
            return None
        screen = desktop.display_map().get(index)
        return index if isinstance(screen, crossing.Rect) and screen.width > 0 and screen.height > 0 else None

    def _cancel_display_peer_locked(self, link):
        zone = self._display_peer_zone
        if zone is not None:
            link.post(protocol.switch_v6(link.route, link.peer_id, edge=zone['side'],
                                         offset=sum(zone['target_span']) / 2,
                                         display=zone['target_display'], side=zone['target_side']))
        return self._end_locked(link)

    def _physical_context(self, link, focus):
        if ("physical_display_v1" not in link.caps or "physical_display_v1" not in link.own_caps
                or "headless_binding" in focus or "display_peer" in focus):
            return None
        try:
            with self._book.lock:
                layout = (self._book._load() or {}).get("layout", {})
                sources = layout.get(protocol.id_text(link.peer_id), {}).get("displays", {})
                targets = layout.get(protocol.id_text(link.own_id), {}).get("displays", {})
                source = sources.get(focus.get("source_display"))
                if source is None and len(sources) == 1:
                    source = next(iter(sources.values()))
                return copy.deepcopy((source, targets))
        except (AttributeError, OSError, TypeError, ValueError):
            return None

    def _match_pointer_displays(self, link, *, point=None, scale=None):
        from core.physical_displays import display_at

        scale = self.input_scale if scale is None else scale
        if scale is None:
            return
        context = getattr(link, "physical_context", None)
        source, target = None, None
        if isinstance(context, tuple) and len(context) == 2:
            source, targets = context
            if isinstance(targets, dict):
                try:
                    current = display_at(targets, self._desktop_module().cursor_position() if point is None else point)
                    target = targets.get(current)
                except (AttributeError, RuntimeError, OSError, TypeError, ValueError):
                    pass
        scale.match_displays(source, target)

    def _settings_now(self):
        """The peers and zones as the app holds them now, or none of either when it cannot say."""
        try:
            peers = self._book.peers()
        except Exception:
            LOGGER.exception("Could not read the peers")
            peers = []
        try:
            zones = list(self._zones() or [])
        except Exception:
            LOGGER.exception("Could not read the zones")
            zones = []
        return peers, zones

    # Ownership (section 4)

    @staticmethod
    def _categories(mode):
        return ("keyboard", "mouse") if mode == "both" else (mode,)

    def _sources_enabled(self):
        try:
            return self._independent_sources() is True
        except Exception:
            LOGGER.exception("Could not read independent input sources")
            return False

    def _source_allowed(self, link, mode):
        try:
            sources = self._input_sources()
            return isinstance(sources, dict) and all(
                sources.get(category, "") in ("", protocol.id_text(link.peer_id))
                for category in self._categories(mode))
        except Exception:
            LOGGER.exception("Could not read selected input sources")
            return False

    def input_sources_changed(self):
        """Apply destination source selections immediately, releasing incompatible leases.

        `independent_sources()` is off by default. When enabled, `input_sources()` selects
        each `keyboard`/`mouse` category: empty means automatic, `local` refuses remote
        ownership, and a peer id pins it. Providers must be lock-free app settings reads.
        A wire focus owns its categories atomically, so changing either category of a
        `both` lease ends that whole lease. Changing the switch ends every old lease.
        Local hardware is never disabled by these incoming source selections.
        """
        with self._lock:
            enabled = self._sources_enabled()
            if enabled != self._independent_mode:
                after = self._end_all_locked(why="not_allowed")
                self._independent_mode = enabled
            elif enabled:
                after = []
                for link, mode in list(self._lease_modes.items()):
                    if not self._source_allowed(link, mode):
                        after += self._end_locked(link, why="input_sources")
            else:
                after = []
        self._run(after)

    def _sync_source_owner_locked(self):
        previous = self._owner
        self._owner = self._category_owners["mouse"] or self._category_owners["keyboard"]
        self._input_mode = ("both" if all(self._category_owners.values()) else
                            "keyboard" if self._category_owners["keyboard"] is not None else
                            "mouse" if self._category_owners["mouse"] is not None else "both")
        if previous is not self._owner:
            if self._owner is not None:
                self._visit += 1
                self._clipboard_mark = (
                self._clipboard_stamp()
                if self._clipboard_preferences().get("send_enabled", True)
                else None
            )
            self._clipboard_returns.clear()
            self._owner_events.append(self.owner)

    def _end_all_locked(self, why=None):
        after = []
        links = []
        seen = set()
        for item in (*self._lease_modes, *self._shared_drivers_map().values(),
                     *([] if self._owner is None else [self._owner])):
            if id(item) not in seen:
                seen.add(id(item))
                links.append(item)
        for link in links:
            after += self._end_locked(link, why=why)
        return after

    def _on_focus(self, link: _Link, message) -> None:
        if not self._check_available():
            return
        if self._sources_enabled() != self._independent_mode:
            self.input_sources_changed()
        focus = protocol.read_focus(message, link.own_id)
        if focus is None:
            return
        physical_context = self._physical_context(link, focus) if focus["here"] else None
        after = []
        with self._lock:
            generation = self._generation
        peers, zones = self._settings_now() if focus["here"] else ((), ())
        with self._lock:
            if link.closed.is_set() or focus["route"] <= link.route:
                return
            if not focus["here"]:
                if (self._owner is link or link in self._lease_modes
                        or id(link) in self._shared_drivers_map()):
                    link.route = focus["route"]
                    after = self._end_locked(link, let_go=True)
            else:
                why = self._refusal_locked(link, focus)
                if why is None and 'display_peer' in focus:
                    models = zone_models([focus['display_peer']], peers, {link.peer_id}, focus['resistance_px'])
                    if len(models) != 1:
                        why = ('malformed', None)
                        self._claiming = None
                if why is not None:
                    reason, other = why
                    edge = focus.get("edge") if focus.get("edge") in crossing.EDGES else "none"
                    LOGGER.info("crossing focus result=refused reason=%s edge=%s", reason, edge)
                    link.post(protocol.refuse_msg(focus["route"], reason, other=other))
                    if self._blocked_take_callback is not None and link.peer_id in self._blocked_home:
                        self._blocked_take_callback(link.peer_id)
                    return
                if ((self._owner is link or link in self._lease_modes)
                        and self.beam_endpoint is not None and self.beam_endpoint.runtime is not None):
                    self.beam_endpoint.runtime.cancel_source(protocol.id_text(link.peer_id))
                shared_take = focus.get("shared_pointer") is True and self._shared_pointer_capable(link)
                shared_drivers = self._shared_drivers_map()
                if self._independent_mode:
                    previous_owners = list(dict.fromkeys(
                        self._category_owners[category] for category in self._categories(focus.get("inputs", "both"))
                        if self._category_owners[category] not in (None, link)))
                elif shared_take and self._owner is not None and id(self._owner) in shared_drivers:
                    previous_owners = []
                else:
                    previous_owners = []
                    seen_prev = set()
                    for item in (*shared_drivers.values(),
                                 *([] if self._owner in (None, link) else [self._owner])):
                        if item is not link and id(item) not in seen_prev:
                            seen_prev.add(id(item))
                            previous_owners.append(item)
                for previous in previous_owners:
                    message = protocol.switch_v6(previous.route, previous.peer_id)
                    message["data"]["taken_over_by"] = protocol.id_text(link.peer_id)
                    previous.post(message)
                    self._sent_home_at[previous.peer_id] = time.monotonic()
                    after += self._end_locked(previous)
                link.route = focus["route"]
                if focus.get("inputs") != "keyboard":
                    link.physical_context = physical_context
                after += self._own_locked(link, focus, peers, zones)
                if (self._keyboard_sync_enabled()
                        and protocol.INPUT_LANGUAGE_CAPABILITY in getattr(link, "caps", ())
                        and protocol.INPUT_LANGUAGE_CAPABILITY in getattr(link, "own_caps", ())
                        and focus.get("inputs", "both") in ("both", "keyboard")):
                    language = focus.get("input_language")
                    if language is not None:
                        after.append(lambda lang=language: self._request_keyboard_language(lang))
                # The reciprocal span is installed before acknowledgement; landing runs outside
                # the lock afterwards, as with an ordinary focus.
                answer = protocol.accept_msg(focus["route"])
                if (protocol.CROSSING_HOLD_CAPABILITY in link.caps
                        and protocol.CROSSING_HOLD_CAPABILITY in link.own_caps
                        and focus.get("inputs", "both") in ("both", "mouse")):
                    answer["data"]["crossing_local_held"] = bool(self.local_crossing_paused())
                if 'display_peer' in focus:
                    if len(self._armed) != 1 or self._armed[0][0] != link.peer_id:
                        after += self._end_locked(link)
                        answer = protocol.refuse_msg(focus['route'], 'malformed')
                    else:
                        answer['data']['display_peer'] = True
                if "inputs" in focus:
                    answer["data"]["inputs"] = focus["inputs"]
                posted = link.post(answer)
                edge = focus.get("edge") if focus.get("edge") in crossing.EDGES else "none"
                if answer["type"] == protocol.MSG_ACCEPT:
                    LOGGER.info("crossing focus result=accepted edge=%s", edge)
                else:
                    LOGGER.info("crossing focus result=refused reason=malformed edge=%s", edge)
                if posted and answer['type'] == protocol.MSG_ACCEPT and self._owner is link:
                    self._sync_audio_owner_locked()
            stale = focus["here"] and generation != self._generation
        self._run(after)
        if stale:
            self._rearm_fresh()

    def _refusal_locked(self, link: _Link, focus: dict):
        """Section 4's decision order, after the stale route (steps 2 to 7). The take is made
        visible (`driven`) before `away()` is read, and stays so until it is refused or becomes
        the ownership; `away()` is called under the lock, so it must be a plain read."""
        if focus["malformed"]:
            return "malformed", None
        if self._reverse_reserved():
            return "busy", None
        if 'headless_binding' in focus:
            index = self._resolve_headless_input_display_locked(link, focus['headless_binding'])
            if index is None:
                return "not_allowed", None
            focus['display'] = index
            focus['display_peer'] = dict(focus['display_peer'], display=index)
        mode = focus.get("inputs", "both")
        old_mode = self._lease_modes.get(link) if self._independent_mode else (
            self._input_mode if self._owner is link else None)
        if old_mode is not None and mode != old_mode:
            return "malformed", None
        if not link.allow_drive or not self._book.group_input_allowed(link.peer_id):
            return "not_allowed", None
        permission = self._input_permission()
        if permission:
            return permission, None
        if self._independent_mode and not self._source_allowed(link, mode):
            return "input_sources", None
        if 'display_peer' in focus:
            zone = focus['display_peer']
            required = ('displays', protocol.DISPLAY_PEER_CAPABILITY)
            if (any(cap not in link.caps or cap not in link.own_caps for cap in required)
                    or zone['peer'] != protocol.id_text(link.peer_id)
                    or link.platform not in ('macos', 'windows', 'linux')
                    or type(link.port) is not int or not 1 <= link.port <= 65535
                    or self._owner is link):
                return 'malformed', None
            try:
                screens = self._desktop_module().display_map()
                screen = screens.get(zone['display'])
                if not isinstance(screen, crossing.Rect) or screen.width <= 0 or screen.height <= 0:
                    return 'malformed', None
            except Exception:
                return 'malformed', None
        shared_take = focus.get("shared_pointer") is True and self._shared_pointer_capable(link)
        shared_drivers = self._shared_drivers_map()
        self._claiming = link
        try:
            away = self._away()
            busy = bool(away)
        except Exception:
            LOGGER.exception("Could not tell whether this machine's input is elsewhere")
            busy = False
            away = None
        why = None
        other = None
        sent_home_at = self._sent_home_at.get(link.peer_id) if focus["edge"] is not None else None
        if busy and not shared_take:
            why = "busy"
            if isinstance(away, bytes) and len(away) == protocol.MACHINE_ID_SIZE:
                other = away
        elif old_mode is None and id(link) not in shared_drivers and self._input_is_blocked():
            why = "sent_home"
            self._blocked_home.setdefault(link.peer_id, None)
        elif sent_home_at is not None and time.monotonic() - sent_home_at < SENT_HOME_SECONDS:
            why = "sent_home"
        elif self._independent_mode:
            for category in self._categories(mode):
                owner = self._category_owners[category]
                if owner not in (None, link) and (
                        focus["stay"] or time.monotonic() - self._lease_input_at[owner] < IDLE_TAKEOVER_SECONDS):
                    why, other = "owned", owner.peer_id
                    break
            if why is None and focus["stay"] and link not in self._lease_modes:
                why = "malformed"
        elif self._owner is not None and self._owner is not link:
            if shared_take and id(self._owner) in shared_drivers and not focus["stay"]:
                pass
            elif (focus["stay"] or self._owner_input_at is None
                    or time.monotonic() - self._owner_input_at < IDLE_TAKEOVER_SECONDS):
                why = "owned"
                other = self._owner.peer_id
        elif focus["stay"] and self._owner is not link and id(link) not in shared_drivers:
            why = "malformed"
        if why is not None:
            self._claiming = None
            return why, other
        self._sent_home_at.pop(link.peer_id, None)
        return None

    def _own_locked(self, link: _Link, focus: dict, peers, zones) -> list:
        if self._independent_mode:
            return self._own_sources_locked(link, focus, peers, zones)
        shared_take = focus.get("shared_pointer") is True and self._shared_pointer_capable(link)
        shared_drivers = self._shared_drivers_map()
        if shared_take:
            if (self._owner is not None and self._owner is not link
                    and id(self._owner) in shared_drivers and focus.get("edge") is None):
                # Collaborative secondary driver joins quietly without moving the cursor or
                # disrupting existing drivers' zones and held keys (Issue #37).
                if id(link) not in shared_drivers:
                    link.visit_route = focus["route"]
                    shared_drivers[id(link)] = link
                self._claiming = None
                return []
            shared_drivers[id(link)] = link
        else:
            shared_drivers.pop(id(link), None)
        began = self._owner is not link
        if began:
            link.visit_route = focus["route"]
            link.crossing_hold = False
            link.crossing_hold_request = 0
            link.crossing_hold_state = None
        if began and self.beam_endpoint is not None and self.beam_endpoint.runtime is not None:
            self.beam_endpoint.runtime.stop_all()
        self._input_mode = focus.get("inputs", "both")
        # The owner is set before the claim is dropped, so `driven` never reads false between.
        self._owner = link
        self._claiming = None
        self._reach = frozenset(peer for peer in focus["reach"] if peer not in (link.peer_id, link.own_id))
        self._resistance = focus["resistance_px"]
        if began:
            self._display_peer_zone = focus.get('display_peer')
            self._display_peer_topology = (dict(self._desktop_module().display_map())
                                           if self._display_peer_zone is not None else None)
            self._headless_input_binding = focus.get('headless_binding')
            self._headless_input_display = focus.get('display') if self._headless_input_binding is not None else None
            self._owner_input_at = time.monotonic()
            self._notch_return_zone = self._notch_zone_for_focus(link.peer_id, focus)
            display, side = focus.get("display"), focus.get("side")
            self._way_back = ((protocol.id_text(link.peer_id), display, side)
                              if focus.get("edge") is not None and display is not None
                              and side in crossing.EDGES else None)
        self._arm_locked(peers, zones, link.peer_id if began else None, landed=focus.get("edge") is not None)
        after = []
        if began:
            self._visit += 1
            had_pointer_style = self.pointer_style.snapshot() is not None
            self.pointer_style.clear()
            returns = getattr(self, "_clipboard_returns", None)
            if returns is not None:
                returns.clear()
            channel = getattr(self, "clipboard_channel", None)
            if channel is not None:
                after.append(lambda: channel.forget())
            if had_pointer_style:
                after.append(lambda: self._callback("pointer_style", None))
            self._clipboard_mark = (
                self._clipboard_stamp()
                if self._clipboard_preferences().get("send_enabled", True)
                else None
            )
            self._sent_home_for_lock = False
            self._locked_since = None
            self._owner_events.append(link.peer_id)
        if not focus["stay"]:
            # Held until the unlock has been asked for, so the lock check cannot send this owner
            # home in the moment between its arrival and the provider's chance to clear the lock.
            visit = self._visit
            self._arriving_visit = visit
            after.append(lambda: self._land(link, focus, visit))
        return after

    def _own_sources_locked(self, link, focus, peers, zones):
        began = link not in self._lease_modes
        if began:
            link.visit_route = focus["route"]
            link.crossing_hold = False
            link.crossing_hold_request = 0
            link.crossing_hold_state = None
        mode = focus.get("inputs", "both")
        if began and self.beam_endpoint is not None and self.beam_endpoint.runtime is not None:
            self.beam_endpoint.runtime.stop_all()
        self._lease_modes[link] = mode
        for category in self._categories(mode):
            self._category_owners[category] = link
        self._sync_source_owner_locked()
        self._claiming = None
        if began:
            self._lease_input_at[link] = time.monotonic()
        if mode in ("both", "mouse"):
            self._reach = frozenset(peer for peer in focus["reach"] if peer not in (link.peer_id, link.own_id))
            self._resistance = focus["resistance_px"]
            if began:
                display, side = focus.get("display"), focus.get("side")
                self._notch_return_zone = self._notch_zone_for_focus(link.peer_id, focus)
                self._way_back = ((protocol.id_text(link.peer_id), display, side)
                                  if focus.get("edge") is not None and display is not None
                                  and side in crossing.EDGES else None)
            self._arm_locked(peers, zones, link.peer_id if began else None, landed=focus.get("edge") is not None)
        after = []
        if began:
            after.append(lambda: self.clipboard_channel.forget(link.peer_id))
            self._sent_home_for_lock = False
            self._locked_since = None
        if not focus["stay"]:
            visit = self._visit
            self._arriving_visit = visit
            after.append(lambda: self._land(link, focus, visit))
        return after

    def _sync_audio_owner_locked(self):
        service = getattr(self, '_audio_service', None)
        confirm = getattr(service, 'confirm_control', None)
        end = getattr(service, 'end_control', None)
        if confirm is None or end is None:
            return
        link = self._owner
        previous = getattr(self, '_audio_owner', None)
        if previous is not None and previous is not link:
            end(previous, previous.session)
        self._audio_owner = link
        if link is not None and link.visit_route:
            confirm(link, link.session, link.visit_route, role='controlled')

    def _end_locked(self, link: Optional[_Link], let_go: bool = False, why: Optional[str] = None) -> list:
        after = self._end_ownership_locked(link, let_go, why)
        if getattr(self, '_audio_owner', None) is not self._owner:
            self._sync_audio_owner_locked()
        return after

    def _end_ownership_locked(self, link: Optional[_Link], let_go: bool = False, why: Optional[str] = None) -> list:
        """Ends `link`'s ownership, if it holds it (section 4): its keys and buttons released before
        anything else is injected, its zones dropped; on a let-go the clipboard, when something
        other than a `clipboard` message changed it; otherwise, with `why` and the link up, a
        `refuse`. Returns what is left to do without the lock."""
        if link in self._lease_modes:
            return self._end_source_locked(link, let_go, why)
        shared_drivers = self._shared_drivers_map()
        was_shared = id(link) in shared_drivers
        if was_shared:
            shared_drivers.pop(id(link), None)
            if self._owner is not link:
                link.crossing_hold = False
                link.visit_route = 0
                link.crossing_hold_state = None
                self._release_locked(link, let_go)
                self._clipboard_returns.pop(link.peer_id, None)
                after = [lambda: self.clipboard_channel.forget(link.peer_id)]
                if why is not None and not link.closed.is_set():
                    link.post(protocol.refuse_msg(link.route, why))
                return after
            if shared_drivers:
                link.crossing_hold = False
                link.visit_route = 0
                link.crossing_hold_state = None
                self._release_locked(link, let_go)
                self._clipboard_returns.pop(link.peer_id, None)
                promoted = next(iter(shared_drivers.values()))
                self._owner = promoted
                self._owner_events.append(promoted.peer_id)
                after = [
                    lambda: self.clipboard_channel.forget(link.peer_id),
                    self._rearm_fresh,
                ]
                if why is not None and not link.closed.is_set():
                    link.post(protocol.refuse_msg(link.route, why))
                return after
        if link is None or self._owner is not link:
            return []
        link.crossing_hold = False
        link.visit_route = 0
        link.crossing_hold_state = None
        if self.beam_endpoint is not None and self.beam_endpoint.runtime is not None:
            self.beam_endpoint.runtime.cancel_source(protocol.id_text(link.peer_id))
        stamp = self._clipboard_stamp() if let_go else None
        self._owner = None
        self._owner_input_at = None
        self._reach = frozenset()
        self._way_back = None
        self._display_peer_zone = None
        self._notch_return_zone = None
        self._notch_return_model = None
        self._display_peer_topology = None
        self._headless_input_binding = None
        self._headless_input_display = None
        self._arriving_visit = None
        self._disarm_locked()
        self._cancel_forced_locked()
        had_pointer = self._input_mode != "keyboard"
        kept_drag = self._release_locked(link, let_go)
        self.pointer_style.clear()
        self._owner_events.append(None)
        self._clipboard_returns.pop(link.peer_id, None)
        switcher = getattr(self, "_layout_switcher", None)
        if switcher is not None:
            switcher.cancel_pending()
        after = [
            lambda: self.clipboard_channel.forget(link.peer_id),
            lambda: self._callback("pointer_style", None),
        ]
        if let_go:
            visit, epoch = self._visit, self._clipboard_send_epoch
            if had_pointer and not kept_drag:
                after.append(lambda visit=visit: self._park_on_leave(visit))
            after.append(lambda: self._clipboard_later(lambda: self._clipboard_back(link, visit, stamp, epoch)))
        elif why is not None and not link.closed.is_set():
            link.post(protocol.refuse_msg(link.route, why))
        return after

    def _end_source_locked(self, link, let_go, why):
        link.crossing_hold = False
        link.visit_route = 0
        link.crossing_hold_state = None
        stamp = self._clipboard_stamp() if let_go else None
        if self.beam_endpoint is not None and self.beam_endpoint.runtime is not None:
            self.beam_endpoint.runtime.cancel_source(protocol.id_text(link.peer_id))
        pointer = self._category_owners["mouse"] is link
        kept_drag = self._release_locked(link, let_go)
        del self._lease_modes[link]
        self._lease_input_at.pop(link, None)
        timer = self._source_forced.pop(link, None)
        if timer is not None:
            timer.cancel()
        for category, owner in self._category_owners.items():
            if owner is link:
                self._category_owners[category] = None
        if pointer:
            self.pointer_style.clear()
            self._reach = frozenset()
            self._way_back = None
            self._notch_return_zone = None
            self._notch_return_model = None
            self._disarm_locked()
        self._arriving_visit = None
        self._sync_source_owner_locked()
        self._clipboard_returns.pop(link.peer_id, None)
        if self._category_owners["keyboard"] is None:
            switcher = getattr(self, "_layout_switcher", None)
            if switcher is not None:
                switcher.cancel_pending()
        after = [lambda: self.clipboard_channel.forget(link.peer_id)]
        if pointer:
            after.append(lambda: self._callback("pointer_style", None))
        if let_go and self._owner is None:
            visit, epoch = self._visit, self._clipboard_send_epoch
            if pointer and not kept_drag:
                after.append(lambda visit=visit: self._park_on_leave(visit))
            after.append(lambda: self._clipboard_later(lambda: self._clipboard_back(link, visit, stamp, epoch)))
        elif why is not None and not link.closed.is_set():
            link.post(protocol.refuse_msg(link.route, why))
        return after

    def send_home(self) -> bool:
        """Sends the owner home from here (section 5): its shortcut, a menu, a direction switch
        turned off, or Windows locking. False when nobody drives this machine. If the owner has not
        let go within FORCED_END_SECONDS, its ownership ends by force."""
        return self._send_home(None)

    def send_home_blocked(self) -> bool:
        with self._lock:
            before = dict(self._sent_home_at)
            sent = self._send_home(None)
            for peer, when in self._sent_home_at.items():
                if before.get(peer) != when:
                    self._blocked_home[peer] = when
            return sent

    def input_permission_changed(self) -> None:
        with self._lock:
            why = self._input_permission()
            if why is None:
                return
            after = self._end_all_locked(why=why)
            self.cancel_key_routes()
            for link in self._links.values():
                self._release_key_routes_locked(link)
        self._run(after)

    def session_left(self, wait=0.3) -> None:
        self.input_permission_changed()
        deadline = time.monotonic() + wait
        with self._lock:
            links = list(self._links.values())
        while any(link.outbox and not link.closed.is_set() for link in links) and time.monotonic() < deadline:
            time.sleep(0.01)
        if links:
            time.sleep(0.02)
        self.stop()

    def input_unblocked(self) -> list:
        with self._lock:
            held, self._blocked_home = self._blocked_home, {}
            for peer, when in held.items():
                if when is not None and self._sent_home_at.get(peer) == when:
                    del self._sent_home_at[peer]
            return list(held)

    def _input_is_blocked(self) -> bool:
        if self._input_blocked is None:
            return False
        try:
            return self._input_blocked() is True
        except Exception:
            LOGGER.exception("Could not tell whether Windows blocks input here")
            return False

    def _send_home(self, expected: Optional[_Link]) -> bool:
        with self._lock:
            if self._independent_mode:
                links = list(self._lease_modes) if expected is None else (
                    [expected] if expected in self._lease_modes else [])
                for link in links:
                    if self._category_owners["mouse"] is link:
                        self._disarm_locked()
                    self._sent_home_at[link.peer_id] = time.monotonic()
                    link.post(protocol.switch_v6(link.route, link.peer_id))
                    previous = self._source_forced.pop(link, None)
                    if previous is not None:
                        previous.cancel()
                    timer = threading.Timer(FORCED_END_SECONDS, self._forced_source_end, args=(link,))
                    timer.daemon = True
                    self._source_forced[link] = timer
                    timer.start()
                return bool(links)
            shared = list(self._shared_drivers_map().values())
            if expected is None and len(shared) > 1:
                self._disarm_locked()
                for driver in shared:
                    self._sent_home_at[driver.peer_id] = time.monotonic()
                    driver.post(protocol.switch_v6(driver.route, driver.peer_id))
                self._cancel_forced_locked()
                primary = self._owner
                timer = threading.Timer(FORCED_END_SECONDS, lambda: self._forced_end(primary, timer))
                timer.daemon = True
                self._forced = timer
                timer.start()
                return True
            link = self._owner
            if link is None or (expected is not None and link is not expected):
                return False
            self._disarm_locked()
            self._sent_home_at[link.peer_id] = time.monotonic()
            LOGGER.info("Sending %s's input home from here", link.name)
            link.post(protocol.switch_v6(link.route, link.peer_id))
            self._cancel_forced_locked()
            timer = threading.Timer(FORCED_END_SECONDS, lambda: self._forced_end(link, timer))
            timer.daemon = True
            self._forced = timer
            timer.start()
            return True

    def _forced_source_end(self, link):
        with self._lock:
            if self._source_forced.get(link) is not threading.current_thread() or link not in self._lease_modes:
                return
            self._sent_home_at[link.peer_id] = time.monotonic()
            after = self._end_locked(link, why="sent_home")
        self._run(after)

    def _forced_end(self, link: _Link, timer) -> None:
        with self._lock:
            if self._forced is not timer or self._owner is not link:
                return
            LOGGER.info("%s did not let go after being sent home; its ownership ends here", link.name)
            for driver in list(self._shared_drivers_map().values()) or [link]:
                self._sent_home_at[driver.peer_id] = time.monotonic()
            after = self._end_all_locked(why="sent_home") if self._shared_drivers_map() else self._end_locked(link, why="sent_home")
        self._run(after)

    def _cancel_forced_locked(self) -> None:
        if self._forced is not None:
            self._forced.cancel()
            self._forced = None

    def peers_changed(self) -> None:
        """Brings the links in step with the peers list after the app changed it: a removed peer's
        links close at once, ending its ownership first; a peer whose `allow_drive` changed is sent
        `accepts`, and turned off, loses its ownership with `refuse {why: "not_allowed"}`."""
        with self._lock:
            self._generation += 1
        peers, _ = self._settings_now()
        self._sync_beam_peers(peers)
        by_key_id = {}
        for peer in peers:
            found = _entry_key_id(peer)
            if found is not None:
                by_key_id[found] = peer
        after = []
        with self._lock:
            for link in list(self._links.values()):
                link.beam_client.invalidate()
                link.context_generation += 1
                with link.cond:
                    link.outbox = collections.deque(item for item in link.outbox if not isinstance(item, _ContextDelivery))
                peer = by_key_id.get(link.key_id)
                if peer is None or peer.get("id") != protocol.id_text(link.peer_id):
                    after += self._end_locked(link)
                    LOGGER.info("%s was removed; its link is closed", link.name)
                    link.close()
                    continue
                if peer.get("in_use", True) is not True:
                    after += self._end_locked(link)
                    link.close()
                    LOGGER.info("%s is not in use; its link is closed", link.name)
                    continue
                allow_drive = (self.server_endpoint is None and peer.get("allow_drive") is True
                               and self._book.group_input_allowed(link.peer_id))
                link.reverse_allowed = self._book.group_input_allowed(link.peer_id)
                if self._context_capable(link) and not context_wire.permissions(peer.get("desktop_context"))["enabled"]:
                    self.send_context(link, link.context_generation, {}, {})
                if allow_drive != link.allow_drive:
                    link.allow_drive = allow_drive
                    if not allow_drive:
                        after += self._end_locked(link, why="not_allowed")
                    link.post(protocol.accepts_msg(allow_drive))
        self._run(after)
        self._rearm_fresh()

        self.beam_changed()
        self.key_routes_changed()

    def _setup_allowed(self, link, *, outgoing=False, capability=setup_once.CAPABILITY):
        with self._lock:
            current = self._links.get(link.peer_id) is link and not link.closed.is_set()
        return (current and self.server_endpoint is None and link.session is not None
                and not getattr(link, "_secure_endpoint", False) and not getattr(link, "via_tunnel", False)
                and setup_once.transport_allowed(
                    self._book, link.peer_id, link.key_id, link.platform,
                    link.own_caps, link.caps, outgoing=outgoing, capability=capability))

    def send(self, peer: bytes, message: dict) -> bool:
        """Sends `message` on the link `peer` opened to this machine: False when there is none."""
        if message.get('type') == pip.MESSAGE:
            with self._lock:
                link = self._links.get(peer)
            return bool(link is not None and self._screen_allowed(link)
                        and self._screen_view_service.may_send(link.session, message) and link.post(message))
        if self.server_endpoint is not None:
            with self._lock:
                link = self._links.get(peer)
                kind = message.get('type')
                if kind == protocol.MSG_PING:
                    return link is not None and link.post(message)
                return (isinstance(kind, str) and kind.startswith('server_')
                        and link is not None and self._server_allowed(link, outgoing=True)
                        and link.post(message))
        if message.get('type') in ('screen_view_request', 'screen_view_result', 'screen_view_cancel'):
            with self._lock:
                link = self._links.get(peer)
            return bool(link is not None and self._screen_stream_may_send(link, message) and link.post(message))
        if message.get('type') in _VIDEO_TYPES:
            from core.video_contract import validate
            try:
                message = validate(message)
            except (TypeError, ValueError):
                return False
            with self._lock:
                link = self._links.get(peer)
            return bool(link is not None and self._video_may_send(link, message) and link.post(message))
        if message.get('type') == 'app_beam':
            with self._lock:
                link = self._links.get(peer)
            return bool(link is not None and self._app_beam_allowed(link)
                        and self._app_beam_service.may_send(link.session, message) and link.post(message))
        if message.get('type') == portal_wire.MESSAGE:
            message = portal_wire.read(message)
            with self._lock:
                link = self._links.get(peer)
            return (message is not None and link is not None
                    and self._portal_may_send(link, message) and link.post(message))
        with self._lock:
            link = self._links.get(peer)
            kind = message.get("type")
            if kind == 'node_mode':
                from .node_runtime import CAPABILITY as NODE_CAPABILITY
                return (link is not None and NODE_CAPABILITY in link.caps
                        and NODE_CAPABILITY in link.own_caps
                        and getattr(self._book, 'node_session', None) is not None
                        and self._book.group_payload_allowed(peer, message, outgoing=True)
                        and link.post(message))
            from core.group_runtime import CAPABILITY, MESSAGE_TYPES
            if kind in MESSAGE_TYPES:
                return (link is not None and CAPABILITY in link.caps and CAPABILITY in link.own_caps
                        and link.post(message))
            if not self._book.group_payload_allowed(peer, message, outgoing=True):
                return False
            if kind == setup_once.MESSAGE:
                return (link is not None and setup_once.read(message) is not None
                        and self._setup_allowed(link, outgoing=True, capability=setup_once.capability(message)) and link.post(message))
            if kind == 'desk_power':
                from core.desk_power import transport_allowed
                return bool(link is not None and not link.closed.is_set()
                            and transport_allowed(link.own_caps, link.caps, message,
                                                  secure=getattr(link, '_secure_endpoint', False))
                            and link.post(message))
            if isinstance(kind, str) and kind.startswith('beam_'):
                if link is None or not self._beam_allowed(link):
                    return False
                owner = (protocol.id_text(link.own_id) if kind in beam_wire.RESPONSE_TYPES
                         else protocol.id_text(link.peer_id))
                message = beam_wire.read(message, owner_id=owner)
                if message is None:
                    return False
                if kind in beam_wire.REQUEST_TYPES:
                    message = link.beam_client.prepare(message)
                    if message is None:
                        return False
            if kind == context_wire.MESSAGE:
                # Context always goes through the consent-bound queue, never the generic sender.
                return False
            if kind == shortcuts_wire.MESSAGE:
                return False
            if kind in phone_layout.LEGACY_WIRE_TYPES:
                return False
            if kind == clipboard_core.MESSAGE and link is not None:
                if (clipboard_core.CAPABILITY not in link.caps or clipboard_core.CAPABILITY not in link.own_caps
                        or not clipboard_core.valid_message(message)):
                    return False
                if message["data"]["kind"] in ("offer", "chunk", "finish") and not self._clipboard_return_allowed(link):
                    return False
            if kind == protocol.MSG_CLIPBOARD and link is not None and not self._clipboard_return_allowed(link):
                return False
            if kind == protocol.MSG_FILE and link is not None:
                if (not self._file_allowed(link)
                        or protocol.read_file(message, link.file_frame_budget()) is None):
                    return False
            if kind == protocol.MSG_FILE_DRAG and link is not None:
                required = protocol.FILE_DRAG_REQUIRED
                if (any(cap not in link.caps or cap not in link.own_caps for cap in required)
                        or protocol.read_file_drag(message) is None):
                    return False
            if kind == protocol.MSG_DESKTOP_ACTION:
                if (link is None or protocol.DESKTOP_ACTION_CAPABILITY not in link.caps
                        or protocol.DESKTOP_ACTION_CAPABILITY not in link.own_caps
                        or protocol.read_desktop_action(message) is None):
                    return False
            if kind == protocol.MSG_SHARED_FOCUS:
                if (link is None or protocol.SHARED_POINTER_CAPABILITY not in link.caps
                        or protocol.SHARED_POINTER_CAPABILITY not in link.own_caps
                        or protocol.read_shared_focus(message) is None):
                    return False
            return link is not None and link.post(message)

    def _video_allowed(self, link):
        with self._lock:
            entry = self._book.find(link.key_id)
            return bool(self._video_service is not None
                and self._links.get(link.peer_id) is link and not link.closed.is_set()
                and not getattr(link, '_secure_endpoint', False) and not getattr(link, 'via_tunnel', False)
                and 'video-v1' in link.caps and 'video-v1' in link.own_caps
                and isinstance(entry, dict) and entry.get('id') == protocol.id_text(link.peer_id)
                and entry.get('in_use', True) is True
                and self._book.group_payload_allowed(link.peer_id, {'type': 'video_offer'}))

    def _video_may_send(self, link, message):
        if self._screen_stream_may_send(link, message):
            return True
        if not self._video_allowed(link):
            return False
        try:
            return self._video_service.may_send(link, message) is True
        except Exception:
            return False

    def _screen_stream_allowed(self, link):
        if getattr(self, '_screen_stream_service', None) is None:
            return False
        with self._lock:
            entry = self._book.find(link.key_id)
            return bool(self._links.get(link.peer_id) is link and not link.closed.is_set()
                and not getattr(link, '_secure_endpoint', False) and not getattr(link, 'via_tunnel', False)
                and all(cap in link.caps and cap in link.own_caps for cap in ('video-v1', 'screen-view-v1'))
                and isinstance(entry, dict) and entry.get('id') == protocol.id_text(link.peer_id)
                and entry.get('in_use', True) is True
                and self._book.group_payload_allowed(link.peer_id, {'type': 'video_offer'}))

    def _screen_stream_may_send(self, link, message):
        return bool(self._screen_stream_allowed(link)
            and self._screen_stream_service.may_send(link.peer_id, message, session=link.session))

    def _app_beam_allowed(self, link):
        from . import app_beam
        with self._lock:
            return bool(self._app_beam_service is not None and self._app_beam_service.enabled
                and self._links.get(link.peer_id) is link and not link.closed.is_set()
                and link.platform in app_beam.DESKTOPS and type(link.port) is int and link.port > 0
                and not getattr(link, '_secure_endpoint', False) and not getattr(link, 'via_tunnel', False)
                and app_beam.CAPABILITY in link.caps and app_beam.CAPABILITY in link.own_caps
                and self._book.group_payload_allowed(link.peer_id, {'type': app_beam.MESSAGE}))

    def _screen_allowed(self, link):
        with self._lock:
            source = (feature_flags.PHONE_VIDEO_ENABLED and link.platform == 'ios'
                      and type(link.port) is int and link.port == 0)
            desktop = (link.platform in portal_wire.DESKTOPS and type(link.port) is int and link.port > 0)
            if (self._screen_view_service is None or self._links.get(link.peer_id) is not link
                    or link.closed.is_set() or not (source or desktop)
                    or getattr(link, '_secure_endpoint', False) or getattr(link, 'via_tunnel', False)
                    or pip.CAPABILITY not in link.caps or pip.CAPABILITY not in link.own_caps):
                return False
            entry = self._book.find(link.key_id)
            return bool(isinstance(entry, dict) and entry.get('id') == protocol.id_text(link.peer_id)
                and entry.get('in_use', True) is True
                and self._book.group_payload_allowed(link.peer_id, {'type': pip.MESSAGE}))

    def _screen_consent(self, pending):
        if pending and not self.screen_consent_available():
            raise RuntimeError("Remote input is active")

    def screen_consent_available(self):
        with self._lock:
            return (not self.driven and not self._pending_releases
                    and not any(link.held or link.key_route_held or link.pointer_gesture
                                for link in self._links.values()))

    def _interrupt_screen_consent(self):
        # Invalidate the pending answer before injection, without taking a capture lock.
        if getattr(self._book, "setup_consent_active", False) is True:
            self._book.setup_consent_active = False
        for service in (getattr(self, "_screen_view_service", None),
                        getattr(self, "_screen_stream_service", None)):
            if service is not None and service.consent_pending.is_set():
                service.consent_pending.clear()

    def _portal_allowed(self, link):
        if self._portal_peek_service is None:
            return False
        with self._lock:
            if (self._links.get(link.peer_id) is not link or link.closed.is_set()
                    or link.platform not in portal_wire.DESKTOPS
                    or type(link.port) is not int or link.port <= 0
                    or getattr(link, '_secure_endpoint', False) or getattr(link, 'via_tunnel', False)
                    or portal_wire.CAPABILITY not in link.caps
                    or portal_wire.CAPABILITY not in link.own_caps):
                return False
            entry = self._book.find(link.key_id)
            return bool(isinstance(entry, dict) and entry.get('id') == protocol.id_text(link.peer_id)
                and entry.get('in_use', True) is True
                and self._book.group_payload_allowed(link.peer_id, {'type': portal_wire.MESSAGE}))

    def _portal_may_send(self, link, message):
        if not self._portal_allowed(link):
            return False
        try:
            return self._portal_peek_service.may_send(link.session, message, link.session) is True
        except Exception:
            return False

    def _portal_post(self, link, message):
        return self._portal_allowed(link) and self.send(link.peer_id, message)

    def _beam_allowed(self, link):
        if not self._book.group_payload_allowed(link.peer_id, {"type": "beam_menu"}):
            return False
        with self._lock:
            if (self._links.get(link.peer_id) is not link or link.closed.is_set()
                    or not beam_wire.negotiated_capability(link.own_caps, link.caps)):
                return False
            entry = self._book.find(link.key_id)
            return (isinstance(entry, dict) and entry.get('id') == protocol.id_text(link.peer_id)
                    and entry.get('in_use', True) is True)

    def _server_allowed(self, link, *, outgoing=False):
        with self._lock:
            if (self.server_endpoint is None or self._links.get(link.peer_id) is not link
                    or link.closed.is_set() or link.platform not in ('ios', 'android')
                    or 'server_v2' not in link.caps or 'server_v2' not in link.own_caps
                    or not self._book.group_payload_allowed(link.peer_id,
                        {'type': 'server_menu' if outgoing else 'server_menu_get'}, outgoing=outgoing)):
                return False
            entry = self._book.find(link.key_id)
            return bool(entry and entry.get('id') == protocol.id_text(link.peer_id)
                        and entry.get('in_use', True) is True and entry.get('server_key'))

    def _on_server(self, link, message):
        if not self._server_allowed(link):
            return
        entry = self._book.find(link.key_id)
        authority = entry['server_key']

        def live():
            with self._lock:
                current = self._book.find(link.key_id)
                return (self._server_allowed(link) and current is not None
                        and current.get('server_key') == authority)

        def post(result):
            with self._lock:
                return live() and self._server_allowed(link, outgoing=True) and link.post(result)

        # Each Link object gets an unpredictable epoch; reconnects cannot reuse confirmation.
        if not hasattr(link, 'server_epoch'):
            import secrets
            link.server_epoch = secrets.token_hex(16)
        reply = self.server_endpoint.receive(protocol.id_text(link.key_id), link.server_epoch,
            entry, message, live=live,
            post=post,
            guard=lambda: self._lock)
        if reply is not None and live():
            post(reply)

    def _on_beam(self, link, message):
        if not self._beam_allowed(link):
            return
        kind = message.get('type')
        if kind in beam_wire.REQUEST_TYPES and self.beam_endpoint is not None:
            clean = beam_wire.read(message, direction='to_owner', owner_id=protocol.id_text(link.own_id))
            if clean is None:
                return
            with self._lock:
                if not self._beam_allowed(link):
                    return
                visit = self._visit
            def current():
                with self._lock:
                    entry = self._book.find(link.key_id)
                    return bool(self._beam_allowed(link) and self._owner is link
                        and self._visit == visit and link.route == clean['data'].get('route_generation')
                        and link.allow_drive and entry.get('allow_drive') is True
                        and not self._unlocking.is_set() and self._arriving_visit is None
                        and not self._away())
            def respond(reply):
                if self._beam_allowed(link): self.send(link.peer_id, reply)
            # Admission queues a worker; native work never runs on this reader or under its lock.
            reply = self.beam_endpoint.receive(protocol.id_text(link.peer_id), clean,
                capability=beam_wire.negotiated_capability(link.own_caps, link.caps),
                allow_drive=link.allow_drive, context=current, respond=respond)
            if reply is not None:
                respond(reply)
                if reply['type'] == 'beam_menu':
                    link.beam_sets.add(reply['data']['set_id'])
            if kind in ('beam_put', 'beam_delete'):
                self.beam_endpoint.changed()
        elif kind in beam_wire.RESPONSE_TYPES:
            clean = link.beam_client.receive(message)
            if clean is not None and self._beam_callback is not None:
                self._beam_callback(link.peer_id, clean)

    def beam_changed(self):
        """Notify disclosed sets and the owner's explicitly chosen readable default."""
        if self.beam_endpoint is None:
            return
        with self._lock:
            revision = self.beam_endpoint.store.collection_revision
            for link in self._links.values():
                sets = set(link.beam_sets)
                default = self.beam_endpoint.store.menu_snapshot(protocol.id_text(link.peer_id))
                if default is not None:
                    sets.add(default['set_id'])
                for set_id in sets:
                    self.send(link.peer_id, beam_wire.message('beam_changed', dict(
                        owner_id=protocol.id_text(link.own_id), set_id=set_id, collection_revision=revision)))

    def _desktop_action_allowed(self, link):
        with self._lock:
            if self._beam_input_fenced():
                return False
            if (self._links.get(link.peer_id) is not link or link.closed.is_set()
                    or not link.allow_drive or link.port == 0 or link.platform in ("ios", "android")
                    or protocol.DESKTOP_ACTION_CAPABILITY not in link.caps
                    or protocol.DESKTOP_ACTION_CAPABILITY not in link.own_caps):
                return False
            entry = self._book.find(link.key_id)
            return (isinstance(entry, dict) and entry.get("id") == protocol.id_text(link.peer_id)
                    and entry.get("in_use", True) is True and entry.get("allow_drive") is True)

    def _beam_input_fenced(self):
        endpoint = self.beam_endpoint
        return bool(endpoint is not None and endpoint.runtime is not None and endpoint.runtime.input_fenced)

    def _file_allowed(self, link):
        if not self._book.group_payload_allowed(link.peer_id, {"type": protocol.MSG_FILE}):
            return False
        # File consent is independent of input permissions, but unpair/in-use changes
        # revoke it immediately, including callbacks from a replaced connection.
        with self._lock:
            if (self._links.get(link.peer_id) is not link or link.closed.is_set()
                    or protocol.FILE_CAPABILITY not in link.caps
                    or protocol.FILE_CAPABILITY not in link.own_caps):
                return False
            try:
                entry = self._book.find(link.key_id)
            except Exception:
                return False
            return (isinstance(entry, dict) and entry.get("id") == protocol.id_text(link.peer_id)
                    and entry.get("in_use", True) is True)

    @staticmethod
    def _phone_layout_allowed(link):
        return (link.platform in {"ios", "android"} and link.port == 0
                and phone_layout.CAPABILITY in link.caps
                and phone_layout.CAPABILITY in link.own_caps)

    @staticmethod
    def _context_capable(link):
        return (link.platform in {"ios", "android"} and link.port == 0
                and context_wire.CAPABILITY in link.caps and context_wire.CAPABILITY in link.own_caps)

    def _context_policy(self, link):
        try:
            if not self._book.group_payload_allowed(link.peer_id, {"type": context_wire.MESSAGE}):
                return None
            entry = self._book.find(link.key_id)
            if (not isinstance(entry, dict) or entry.get("id") != protocol.id_text(link.peer_id)
                    or entry.get("in_use", True) is not True):
                return None
            return context_wire.permissions(entry.get("desktop_context"))
        except Exception:
            return None

    def context_targets(self):
        with self._lock:
            result = []
            for link in self._links.values():
                if self._context_capable(link) and not link.closed.is_set():
                    policy = self._context_policy(link)
                    if policy is not None:
                        result.append((link, link.context_generation, policy))
            return result

    @staticmethod
    def _shortcuts_capable(link):
        return (link.platform in shortcuts_wire.PHONES and link.port == 0
                and shortcuts_wire.CAPABILITY in link.caps and shortcuts_wire.CAPABILITY in link.own_caps)

    def send_shortcuts(self, only=None):
        """Send the desktop's shortcut list to `only`, or to every capable phone link."""
        if self._shortcuts_provider is None:
            return
        try:
            doc = self._shortcuts_provider()
        except Exception:
            LOGGER.exception("Could not read the desktop shortcuts")
            return
        with self._lock:
            links = [only] if only is not None else list(self._links.values())
            for link in links:
                if (self._links.get(link.peer_id) is link and not link.closed.is_set()
                        and self._shortcuts_capable(link)):
                    link.post(shortcuts_wire.message(protocol.id_text(link.own_id), doc))

    def send_context(self, link, generation, snapshot, policy):
        with self._lock:
            if (self._links.get(link.peer_id) is not link or link.closed.is_set()
                    or not self._context_capable(link) or generation != link.context_generation):
                return False
            current = self._context_policy(link)
            if current is None:
                return False
            policy = context_wire.permissions(policy)
            effective = {key: current[key] and policy[key] for key in context_wire.PERMISSION_KEYS}
            link.context_seq += 1
            message = context_wire.message(snapshot, effective, link.context_seq)
            with link.cond:
                link.outbox = collections.deque(item for item in link.outbox if not isinstance(item, _ContextDelivery))
                return link.post(_ContextDelivery(generation, message))

    def _context_for_send(self, link, delivery):
        with self._lock:
            if (self._links.get(link.peer_id) is not link or link.closed.is_set()
                    or delivery.generation != link.context_generation or not self._context_capable(link)):
                return None
            policy = self._context_policy(link)
            return context_wire.redact(delivery.message, policy) if policy is not None else None

    # The clipboard (section 5)

    @property
    def clipboard_send_epoch(self) -> int:
        return self._clipboard_send_epoch

    def clipboard_settings_changed(self) -> int:
        """Invalidate queued outgoing clipboard returns, purge queued outgoing clipboard frames
        when sending is off, and refresh the visit's clipboard mark on mid-visit re-enable."""
        prefs = self._clipboard_preferences()
        send_enabled = bool(prefs.get("send_enabled", True))
        with self._lock:
            self._clipboard_send_epoch += 1
            epoch = self._clipboard_send_epoch
            self._clipboard_returns.clear()
            if not send_enabled:
                self._clipboard_mark = None
                for link in self._links.values():
                    discard = getattr(link, "discard_clipboard", None)
                    if discard is not None:
                        discard()
            elif self._owner is not None:
                # A copy made while sending was off must not become this visit's return clipboard.
                self._clipboard_mark = self._clipboard_stamp()
        if not send_enabled:
            channel = getattr(self, "clipboard_channel", None)
            if channel is not None:
                channel.forget()
        return epoch

    def _clipboard_preferences(self):
        provider = getattr(self, "_clipboard_settings_provider", None)
        if provider is None:
            return {}
        try:
            settings = provider()
            if isinstance(settings, dict):
                return settings
            raise ValueError("Clipboard privacy settings must be an object")
        except Exception:
            LOGGER.exception("Could not read clipboard privacy settings")
            return {"send_enabled": False, "receive_enabled": False}

    def _clipboard_allowed(self, peer, token):
        if not self._book.group_payload_allowed(peer, {"type": clipboard_core.MESSAGE}):
            return False
        if not self._clipboard_preferences().get("receive_enabled", True):
            return False
        # Native adapters repeat this check immediately before publishing, including queued GUI writes.
        return (isinstance(token, tuple) and len(token) == 3 and self._owner is token[0]
                and self._visit == token[1] and self._links.get(peer) is token[0]
                and not token[0].closed.is_set() and self._clipboard_stamp() == token[2])

    def _apply_clipboard_bundle(self, peer, bundle, token):
        deadline = time.monotonic() + CLIPBOARD_RETRY_WINDOW_SECONDS
        for attempt in range(CLIPBOARD_RETRY_ATTEMPTS):
            if attempt and time.monotonic() >= deadline:
                break
            if not self._clipboard_allowed(peer, token):
                return False
            clipboard = self._clipboard_module()
            try:
                applied = clipboard_core.apply_bundle(
                    clipboard, bundle, expected_stamp=token[2],
                    allowed=lambda: self._clipboard_allowed(peer, token))
            except Exception:
                applied = False
                if attempt == CLIPBOARD_RETRY_ATTEMPTS - 1:
                    LOGGER.exception("Could not set the rich clipboard a peer sent")
            if applied:
                write_stamp = getattr(clipboard, "write_stamp", None)
                stamp = write_stamp() if write_stamp is not None else self._clipboard_stamp()
                with self._lock:
                    if (self._owner is not token[0] or self._visit != token[1]
                            or self._links.get(peer) is not token[0] or token[0].closed.is_set()
                            or not self._clipboard_preferences().get("receive_enabled", True)
                            or not self._book.group_payload_allowed(peer, {"type": clipboard_core.MESSAGE})):
                        return False
                    self._clipboard_mark = stamp
                return True
            if attempt < CLIPBOARD_RETRY_ATTEMPTS - 1:
                time.sleep(CLIPBOARD_RETRY_SECONDS)
        LOGGER.warning("Could not set the rich clipboard a peer sent")
        return False

    def _clipboard_return_allowed(self, link):
        if not self._book.group_payload_allowed(link.peer_id, {"type": clipboard_core.MESSAGE}, outgoing=True):
            return False
        token = self._clipboard_returns.get(link.peer_id)
        if token is None:
            return False
        epoch_ok = len(token) < 4 or token[3] is None or token[3] == self._clipboard_send_epoch
        return (token[0] is link and self._links.get(link.peer_id) is link
                and not link.closed.is_set() and self._visit == token[1] and self._owner is None
                and self._clipboard_stamp() == token[2] and epoch_ok
                and self._clipboard_preferences().get("send_enabled", True))

    def _on_clipboard(self, link: _Link, message) -> None:
        read = protocol.read_clipboard(message)
        if read is None:
            return
        text = read["text"] if read["text"] and "clipboard" in link.own_caps else None
        image = read["image"] if "clipboard_image" in link.own_caps else None
        if text is None and image is None:
            return
        with self._lock:
            if self._owner is not link or not self._clipboard_preferences().get("receive_enabled", True):
                return
            visit = self._visit
        self._clipboard_later(lambda: self._set_clipboard(link, visit, text, image), (id(link), visit))

    def _clipboard_later(self, job, write=None) -> None:
        with self._clipboard_jobs_lock:
            if write is not None and self._clipboard_jobs and self._clipboard_jobs[-1][1] == write:
                self._clipboard_jobs.pop()
            self._clipboard_jobs.append((job, write))
            if self._clipboard_running:
                return
            self._clipboard_running = True
        try:
            threading.Thread(target=self._clipboard_worker, name="Beamer-v6-clipboard", daemon=True).start()
        except BaseException:
            with self._clipboard_jobs_lock:
                self._clipboard_running = False
            raise

    def _clipboard_worker(self) -> None:
        while True:
            with self._clipboard_jobs_lock:
                if not self._clipboard_jobs:
                    self._clipboard_running = False
                    return
                job, _ = self._clipboard_jobs.popleft()
            try:
                job()
            except Exception:
                LOGGER.exception("A clipboard job failed")

    def _set_clipboard(self, link: _Link, visit: int, text, image) -> None:
        """A write begins only while its sender still owns this machine in the visit it was sent in;
        one already in flight when the ownership ends is not taken back, as it cannot be."""
        initial_stamp = self._clipboard_stamp()
        clipboard = self._clipboard_module()
        deadline = time.monotonic() + CLIPBOARD_RETRY_WINDOW_SECONDS
        for attempt in range(CLIPBOARD_RETRY_ATTEMPTS):
            if attempt and time.monotonic() >= deadline:
                break
            with self._lock:
                if (self._owner is not link or self._visit != visit or link.closed.is_set()
                        or not self._clipboard_preferences().get("receive_enabled", True)
                        or not self._book.group_payload_allowed(link.peer_id, {"type": protocol.MSG_CLIPBOARD})):
                    return
            if attempt and (initial_stamp is None or self._clipboard_stamp() != initial_stamp):
                return
            try:
                written = clipboard.set_contents(text, image)
            except Exception:
                written = False
                if attempt == CLIPBOARD_RETRY_ATTEMPTS - 1:
                    LOGGER.exception("Could not set the clipboard %s sent", link.name)
            if written:
                # The adapter's own write stamp must not absorb a local copy made just after it.
                write_stamp = getattr(clipboard, "write_stamp", None)
                stamp = write_stamp() if write_stamp is not None else self._clipboard_stamp()
                with self._lock:
                    if self._visit == visit:
                        self._clipboard_mark = stamp
                return
            if attempt < CLIPBOARD_RETRY_ATTEMPTS - 1:
                time.sleep(CLIPBOARD_RETRY_SECONDS)
        LOGGER.warning("Could not set the clipboard %s sent", link.name)

    def _clipboard_stamp(self):
        stamp = getattr(self._clipboard_module(), "change_stamp", None)
        if stamp is None:
            return None
        try:
            return stamp()
        except Exception:
            LOGGER.exception("Could not read the clipboard's change stamp")
            return None

    def _clipboard_back(self, link: _Link, visit: int, stamp, epoch=None) -> None:
        """A let-go owner gets this machine's clipboard only when something other than its own
        `clipboard` messages changed it during the visit, so an idle machine gives nothing away;
        and never once another ownership has begun or the clipboard changed while it was read, so
        what it gets is never the next owner's or a copy made after letting go. Nor when the
        clipboard stamp could not be read as the visit began or ended (a Wayland session not up
        yet): what changed during it cannot be told. The mark is read here, after any write the
        owner had queued has updated it."""
        with self._lock:
            if self._visit != visit or (epoch is not None and self._clipboard_send_epoch != epoch):
                return
            mark = self._clipboard_mark
        if stamp is None or mark is None or stamp == mark:
            return
        if not self._book.group_payload_allowed(link.peer_id, {"type": clipboard_core.MESSAGE}, outgoing=True):
            self.clipboard_channel.note("blocked", "send", detail="pairing", peer=link.peer_id)
            return
        deadline = time.monotonic() + CLIPBOARD_RETRY_WINDOW_SECONDS
        for attempt in range(CLIPBOARD_RETRY_ATTEMPTS):
            if attempt and time.monotonic() >= deadline:
                LOGGER.warning("Could not read the clipboard for %s", link.name)
                self.clipboard_channel.note("error", "send", detail="read", peer=link.peer_id)
                return
            with self._lock:
                if (self._visit != visit or self._owner is not None or link.closed.is_set()
                        or self._links.get(link.peer_id) is not link
                        or (epoch is not None and self._clipboard_send_epoch != epoch)
                        or not self._book.group_payload_allowed(
                            link.peer_id, {"type": clipboard_core.MESSAGE}, outgoing=True)):
                    return
            if not self._clipboard_preferences().get("send_enabled", True):
                self.clipboard_channel.note("blocked", "send", detail=N_("Sending clipboard is off."), peer=link.peer_id)
                return
            # A retry belongs to the same copy, never a local copy made after letting go.
            if self._clipboard_stamp() != stamp:
                return
            try:
                bundle = clipboard_core.read_bundle(
                    self._clipboard_module(), self._clipboard_preferences(),
                    legacy=clipboard_core.CAPABILITY not in link.caps)
            except Exception:
                if attempt == CLIPBOARD_RETRY_ATTEMPTS - 1:
                    LOGGER.exception("Could not read the clipboard for %s", link.name)
            else:
                break
            if attempt < CLIPBOARD_RETRY_ATTEMPTS - 1:
                time.sleep(CLIPBOARD_RETRY_SECONDS)
        else:
            LOGGER.warning("Could not read the clipboard for %s", link.name)
            self.clipboard_channel.note("error", "send", detail="read", peer=link.peer_id)
            return
        if bundle.get("blocked"):
            self.clipboard_channel.note("blocked", "send", detail=bundle["reason"], peer=link.peer_id)
            return
        with self._lock:
            self._clipboard_returns[link.peer_id] = (link, visit, stamp, epoch)
            allowed = self._clipboard_return_allowed(link)
        if not allowed:
            return
        if bundle.get("files"):
            self._callback("clipboard_files", link.peer_id, bundle["files"])
            return
        caps = link.caps.intersection(link.own_caps)
        self.clipboard_channel.send(link.peer_id, bundle, caps)

    # Keyboard layout sync (#47) and cursor centering (#77)

    def _keyboard_sync_enabled(self) -> bool:
        provider = getattr(self, "_keyboard_sync_provider", None)
        if callable(provider):
            try:
                return bool(provider())
            except Exception:
                LOGGER.exception("Could not read keyboard_sync setting")
                return False
        return bool(getattr(self, "_keyboard_sync", False))

    def _cursor_centering_mode(self) -> str:
        provider = getattr(self, "_cursor_centering_provider", None)
        if callable(provider):
            try:
                return crossing.normalise_cursor_centering(provider())
            except Exception:
                LOGGER.exception("Could not read cursor_centering setting")
                return crossing.CURSOR_CENTERING_DEFAULT
        return crossing.normalise_cursor_centering(getattr(self, "cursor_centering", crossing.CURSOR_CENTERING_DEFAULT))

    def _centre_pointer_on_leave_enabled(self) -> bool:
        provider = getattr(self, "_centre_pointer_on_leave_provider", None)
        if callable(provider):
            try:
                return crossing.normalise_centre_pointer_on_leave(provider())
            except Exception:
                LOGGER.exception("Could not read centre_pointer_on_leave setting")
                return crossing.CENTRE_POINTER_ON_LEAVE_DEFAULT
        return crossing.normalise_centre_pointer_on_leave(
            getattr(self, "centre_pointer_on_leave", crossing.CENTRE_POINTER_ON_LEAVE_DEFAULT)
        )

    def _park_on_leave(self, visit: int) -> None:
        """Park this computer's pointer at the centre of the screen it left from once remote
        control cleanly ends, without fighting a newer arrival or moving while driven."""
        if not self._centre_pointer_on_leave_enabled() or not self._check_available():
            return
        try:
            with self._lock:
                still_left = (self._visit == visit and self._owner is None
                              and not self._lease_modes and not self._away())
            if not still_left:
                return
            desktop = self._desktop_module()
            monitors = desktop.monitors()
            pointer = desktop.cursor_position()
            point = crossing.leave_park_position(monitors, pointer)
            if point is None:
                return
            x, y = point

            def place_if_current(place):
                with self._lock:
                    if (self._visit == visit and self._owner is None
                            and not self._lease_modes and not self._away()):
                        return place()
                return None

            place_with_callback = getattr(desktop, "set_cursor_position_with_callback", None)
            if place_with_callback is None:
                place_if_current(lambda: desktop.set_cursor_position(x, y))
            else:
                place_with_callback(x, y, None, place_if_current=place_if_current)
        except Exception:
            LOGGER.exception("Could not centre the pointer on leave")

    def _get_layout_switcher(self):
        switcher = getattr(self, "_layout_switcher", None)
        if switcher is None:
            switcher = keyboard_sync.AsyncLayoutSwitcher(
                select_language=lambda lang: bool(
                    getattr(self._injector_module(), "sync_keyboard_language", lambda _l: False)(lang)
                ),
                current_language=lambda: getattr(
                    self._injector_module(), "current_keyboard_language", lambda: None
                )(),
                on_result=self._on_keyboard_sync_result,
            )
            self._layout_switcher = switcher
            self._owns_layout_switcher = True
        return switcher

    def _request_keyboard_language(self, language: str) -> bool:
        """Queue a non-blocking OS input-source switch off the receiver's lock."""
        try:
            return bool(self._get_layout_switcher().request(language))
        except Exception:
            LOGGER.exception("Could not queue keyboard input language switch")
            return False

    def _on_keyboard_sync_result(self, code: str, ok: bool) -> None:
        if ok:
            return
        now = time.monotonic()
        if now - getattr(self, "_keyboard_sync_notice_at", float("-inf")) >= 30.0:
            self._keyboard_sync_notice_at = now
            self._set_status(
                ServerState.CONNECTED,
                tr("Could not select the {language} keyboard layout. Enable it in your operating system or select it manually.").format(
                    language=code.upper()
                ),
            )

    # Landing and the lock screen

    def _land(self, link: _Link, focus: dict, visit: int) -> None:
        """Places the pointer where a take by a zone says (or centres it when cursor_centering
        applies), or says where it is for a shortcut/resume arrival, then clears Windows' lock
        screen out of the way; nothing, once that visit is over."""
        if not self._check_available():
            return
        try:
            with self._lock:
                current = self._visit == visit and (self._owner is link or link in self._lease_modes)
            if not current:
                return
            desktop = self._desktop_module()
            from core import screen_options

            provider = self._screen_landing_provider
            overrides = provider() if provider is not None else None
            centering = screen_options.landing_mode(overrides, focus.get("display"), self._cursor_centering_mode())

            def _place_pointer(x: int, y: int) -> None:
                def placed() -> None:
                    # Windows can defer the warp until GameInput releases the foreground.
                    with self._lock:
                        if self._visit == visit and self._owner is link:
                            for _peer, model in self._armed:
                                model.start_grace()

                def place_if_current(place):
                    after = []
                    with self._lock:
                        if self._visit == visit and self._owner is link:
                            if self._headless_input_binding is not None and not self._display_peer_valid_locked():
                                after = self._cancel_display_peer_locked(link)
                            else:
                                return place()
                    self._run(after)
                    return None

                place_with_callback = getattr(desktop, "set_cursor_position_with_callback", None)
                if place_with_callback is None:
                    def place():
                        desktop.set_cursor_position(x, y)
                        placed()
                    place_if_current(place)
                else:
                    place_with_callback(x, y, placed, place_if_current=place_if_current)

            if focus.get("inputs") == "keyboard":
                pass
            elif focus["edge"] is not None:
                display_map = getattr(desktop, "display_map", lambda: {})()
                x, y = crossing.arrival_position(
                    desktop.monitors(), focus["edge"], focus["offset"],
                    focus.get("display"), focus.get("side"), display_map,
                    centering=centering,
                )
                _place_pointer(x, y)
                LOGGER.info("%s's pointer arrived at this machine's %s edge", link.name,
                            focus.get("side") if focus.get("display") else focus["edge"])
                self._arrival_feedback(link, visit, focus["edge"], x, y)
            else:
                x, y = desktop.cursor_position()
                if focus.get("resume"):
                    LOGGER.info("%s's input resumed after reconnect; pointer stays at (%d, %d)", link.name, x, y)
                else:
                    display = focus.get("display")
                    if display is None and overrides:
                        display = screen_options.display_at(getattr(desktop, "display_map", lambda: {})(), (x, y))
                        centering = screen_options.landing_mode(overrides, display, self._cursor_centering_mode())
                    if crossing.should_centre_arrival(centering, via_edge=False):
                        monitors = desktop.monitors()
                        display_map = getattr(desktop, "display_map", lambda: {})()
                        target = crossing.shortcut_arrival_position(
                            monitors, (x, y), centering=centering,
                            display=display, display_map=display_map,
                        )
                        if target is not None:
                            x, y = target
                            _place_pointer(x, y)
                    LOGGER.info("%s's input arrived by its shortcut; pointer stays at (%d, %d)", link.name, x, y)
                    self._arrival_feedback(link, visit, None, x, y)
        except Exception:
            LOGGER.exception("Could not land %s's pointer", link.name)
        try:
            self._begin_unlock(link)
        finally:
            with self._lock:
                if self._arriving_visit == visit:
                    self._arriving_visit = None

    def _arrival_current(self, link, visit):
        with self._lock:
            return self._visit == visit and (self._owner is link or link in self._lease_modes)

    def _arrival_feedback(self, link, visit, edge, x, y):
        current = lambda: self._arrival_current(link, visit)
        if not current():
            return
        if self._callbacks.get('arrival_peer') is not None:
            self._callback('arrival_peer', link.peer_id, edge, x, y, current)
        else:
            self._callback('arrival', edge, x, y)

    def _begin_unlock(self, link: _Link) -> None:
        unlock = self._unlock
        if unlock is None or self._unlocking.is_set():
            return
        try:
            if unlock.is_locked() is not True:
                return
        except Exception:
            LOGGER.exception("Could not tell whether this machine is locked")
            return
        self._unlocking.set()
        LOGGER.info("%s's input arrived at a locked machine; asking the provider to unlock", link.name)
        self._set_status(ServerState.CONNECTED, tr("Unlocking Windows…"))
        threading.Thread(target=self._unlock_worker, args=(unlock, link), name="Beamer-v6-unlock", daemon=True).start()

    def _unlock_worker(self, unlock, link: _Link) -> None:
        try:
            unlocked = unlock.ensure_unlocked()
        except Exception:
            LOGGER.exception("The unlock failed")
            unlocked = False
        finally:
            self._unlocking.clear()
        # An unlock outlives an owner whose link ended during it: that end has reported, and a
        # failure must not say CONNECTED over it.
        if unlocked or self._owner is not link:
            self._report()
        else:
            self._set_status(ServerState.CONNECTED, tr("Windows is locked — unlock it at the PC"))

    def _home_if_locked(self, link: _Link) -> None:
        """An owner left driving a machine on its lock screen is sent home,
        once per visit, after two checks LOCK_CHECK_SECONDS apart, and never while an unlock is in
        flight or the owner is arriving."""
        if self._unlock is None or self._owner is not link:
            return
        if self._unlocking.is_set() or self._arriving_visit is not None:
            self._locked_since = None
            return
        now = time.monotonic()
        if now - self._lock_checked_at < LOCK_CHECK_SECONDS:
            return
        self._lock_checked_at = now
        try:
            locked = self._unlock.is_locked() is True
        except Exception:
            locked = False
        if not locked:
            self._locked_since = None
            return
        if self._locked_since is None:
            self._locked_since = now
            return
        if self._hands_over_to_secure_path(link):
            return
        if not self._sent_home_for_lock:
            LOGGER.info("This machine is locked while %s drives it; sending its input home", link.name)
            self._sent_home_for_lock = self._send_home(None if self._independent_mode else link)

    def _hands_over_to_secure_path(self, link: _Link) -> bool:
        """With the secure desktop service running and this peer approved, a locked PC keeps its owner:
        the lock cover is dismissed from the Mac and the sign-in screen then moves the link to the
        service. Any doubt counts as not approved, so the owner goes home as in 1.5.19."""
        if self._secure_handover is None:
            return False
        try:
            return self._secure_handover(link.peer_id) is True
        except Exception:
            return False

    # Plumbing

    def _input_permission(self) -> Optional[str]:
        try:
            front = getattr(self, "_session_front", None)
            if front is not None and not front():
                return "sent_home"
            granted = getattr(self, "_accessibility_granted", None)
            if granted is not None and not granted():
                return "accessibility"
            ready = getattr(self._injector_module(), "can_receive_input", None)
            return None if ready is None or ready() is True else "remote_desktop"
        except Exception:
            LOGGER.exception("Could not check input injection readiness")
            return "not_allowed"

    def _injector_module(self):
        if self._injector is not None:
            return self._injector
        import input_injector
        return input_injector

    def _desktop_module(self):
        if self._desktop is not None:
            return self._desktop
        import desktop_win
        return desktop_win

    def _clipboard_module(self):
        if self._clipboard is not None:
            return self._clipboard
        import clipboard_win
        return clipboard_win

    def _callback(self, name: str, *args) -> None:
        callback = self._callbacks[name]
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            LOGGER.exception("The %s callback failed", name)

    def _run(self, steps) -> None:
        """What an ownership change leaves to do without the lock: the owner callbacks it queued,
        first and in order, then `steps`."""
        self._tell_owner()
        for step in steps:
            try:
                step()
            except Exception:
                LOGGER.exception("A step after an ownership change failed")
        self._tell_owner()

    def _tell_owner(self) -> None:
        # One thread at a time delivers, so the order queued under the lock is the order heard.
        with self._notify_lock:
            while True:
                with self._lock:
                    if not self._owner_events:
                        return
                    peer = self._owner_events.popleft()
                self._callback("owner", peer)

    def _report(self) -> None:
        with self._lock:
            links = list(self._links.values())
            port = self._port
        names = []
        if links:
            peers = self._settings_now()[0]
            names = sorted(peerlist.label_for(peers, peer_id=protocol.id_text(link.peer_id)) or link.name for link in links)
        if names:
            self._set_status(ServerState.CONNECTED, tr("Connected to {names}").format(names=trc("list", ", ").join(names)))
        else:
            self._set_status(ServerState.WAITING, tr("Waiting on port {port}").format(port=port))

    def _set_status(self, state: ServerState, detail: str) -> None:
        try:
            self._status_callback(state, detail)
        except Exception:
            LOGGER.exception("Status callback failed")
