"""Administrator-pinned authority and the input-only secure desktop v6 listener.

This module has no Windows imports. Protected storage, reading the fixed source
settings file and proving the active console's Winlogon desktop belong to the
worker. A source settings file can revoke a protected grant, never create one.
"""

import copy
import errno
import hmac
import ipaddress
import math
import os
import socket
import threading
import time

from . import protocol, receiver, return_edge


SECURE_PORT = 24822
MAX_FRAME_BYTES = 4096
# The listener checks its grants about six times per input message. Reading and parsing a 43 KB
# settings file each time cost 8.6 ms a pointer move on the PC, more than a 125 Hz stream leaves,
# so typing at the sign-in screen lagged (GitHub #65). A revocation is seen within this time.
SOURCE_RECHECK_SECONDS = 0.25
DESKTOP_PLATFORMS = frozenset({"windows", "macos", "linux"})
_PAYLOAD_FIELDS = {"machine_id", "name", "source_settings", "peers"}
_GRANT_FIELDS = {"id", "token", "platform", "in_use", "allow_drive"}
_OPTIONAL_GRANT_FIELDS = {"side"}
_ZONE_KINDS = frozenset({"edge", "part", "corner"})
_MAX_ZONES = 128
_INPUT_TYPES = frozenset({
    protocol.MSG_KEYDOWN, protocol.MSG_KEYUP, protocol.MSG_MOUSEMOVE,
    protocol.MSG_MOUSEDOWN, protocol.MSG_MOUSEUP, protocol.MSG_SCROLL,
})
_MESSAGE_TYPES = _INPUT_TYPES | {protocol.MSG_FOCUS, protocol.MSG_PING}
_DEFAULT_SPEEDS = (1.0, 1.0, False)


def _remote_source(host):
    if not isinstance(host, str):
        return False
    try:
        address = ipaddress.IPv4Address(host)
        if address.is_loopback or address.is_multicast or address.is_reserved or address.packed[0] == 0:
            return False
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            try:
                probe.bind((str(address), 0))
            except OSError as exc:
                return exc.errno in (errno.EADDRNOTAVAIL, 10049)
    except (OSError, ValueError):
        return False
    return False


def _input_speeds(settings):
    """Pointer speed and scrolling as the user set them in the source settings, else the defaults."""
    def speed(name):
        value = settings.get(name, 1.0)
        try:
            # float() first: an integer too large for a float overflows and falls back too.
            number = float(value) if type(value) in (int, float) else None
        except OverflowError:
            number = None
        return number if number is not None and math.isfinite(number) else 1.0
    return speed("pointer_speed"), speed("scroll_speed"), settings.get("reverse_scroll") is True


def _sanitise_zone(zone, allowed_ids):
    """Return a validated copy of one crossing zone for an approved peer, or None."""
    if not isinstance(zone, dict):
        return None
    peer = zone.get("peer")
    kind = zone.get("kind")
    if not isinstance(peer, str) or peer not in allowed_ids or kind not in _ZONE_KINDS:
        return None
    cleaned = {"peer": peer, "kind": kind}
    if zone.get("off") is True:
        cleaned["off"] = True
    if "side" in zone and zone["side"] is not None:
        if zone["side"] not in return_edge.EDGES:
            return None
        cleaned["side"] = zone["side"]
    if "display" in zone and zone["display"] is not None:
        display = zone["display"]
        if not isinstance(display, str) or not display or not display.isascii():
            return None
        cleaned["display"] = display
    if "target_display" in zone and zone["target_display"] is not None:
        target_display = zone["target_display"]
        if not isinstance(target_display, str) or not target_display or not target_display.isascii():
            return None
        cleaned["target_display"] = target_display
    if "target_side" in zone and zone["target_side"] is not None:
        if zone["target_side"] not in return_edge.EDGES:
            return None
        cleaned["target_side"] = zone["target_side"]
    for span_key in ("contact_span", "target_span"):
        if span_key in zone and zone[span_key] is not None:
            normalise = (return_edge.normalise_contact_span
                         if span_key == "contact_span" else return_edge._normalised_span)
            span = normalise(zone[span_key])
            if span is None:
                return None
            cleaned[span_key] = list(span)
    if kind == "part":
        parts = zone.get("parts")
        if not isinstance(parts, list):
            return None
        valid_parts = [part for part in parts if isinstance(part, str) and part in return_edge.PARTS]
        if not valid_parts:
            return None
        cleaned["parts"] = valid_parts
    elif kind == "corner":
        corner = zone.get("corner")
        edge = zone.get("edge")
        if corner not in return_edge.CORNERS or edge not in corner.split("_"):
            return None
        cleaned["corner"] = corner
        cleaned["edge"] = edge
    return cleaned


class GrantPolicy:
    """Validate a decrypted administrator snapshot and intersect it with settings.

    ``payload`` has exactly ``machine_id`` (the canonical v6 ID), ``name``,
    ``source_settings`` (an absolute file path), and ``peers``. Each peer has
    ID, paired token, desktop platform, ``in_use=True``, ``allow_drive=True``,
    and optionally a return ``side`` edge. Invalid snapshots raise ValueError
    before listening.

    ``source_load()`` reads the source_settings path, chosen by the protected
    snapshot rather than a peer. It returns the ordinary settings dictionary or
    raises; missing, unreadable or malformed settings confer no authority.
    Callers must bound that read and reject reparse points. Neither this class
    nor the listener ever writes source settings or the protected snapshot.
    """

    def __init__(self, payload, source_load, *, app_version):
        if not callable(source_load):
            raise ValueError("a source settings reader is required")
        if not isinstance(payload, dict) or set(payload) != _PAYLOAD_FIELDS:
            raise ValueError("invalid secure input snapshot")
        machine_id = protocol.read_id(payload.get("machine_id"))
        path = payload.get("source_settings")
        peers = payload.get("peers")
        if (machine_id is None or not protocol.valid_name(payload.get("name"))
                or not isinstance(path, str) or not os.path.isabs(path) or "\0" in path
                or not isinstance(peers, list) or not 1 <= len(peers) <= protocol.MAX_PEERS):
            raise ValueError("invalid secure input snapshot")
        ids, tokens = set(), set()
        for peer in peers:
            if (not isinstance(peer, dict)
                    or not (_GRANT_FIELDS <= set(peer) <= (_GRANT_FIELDS | _OPTIONAL_GRANT_FIELDS))
                    or ("side" in peer and peer["side"] not in return_edge.EDGES)
                    or protocol.read_id(peer.get("id")) is None
                    or peer["id"] == payload["machine_id"]
                    or not protocol.is_paired_token(peer.get("token"))
                    or not isinstance(peer.get("platform"), str)
                    or peer.get("platform") not in DESKTOP_PLATFORMS
                    or peer.get("in_use") is not True or peer.get("allow_drive") is not True
                    or peer["id"] in ids or peer["token"] in tokens):
                raise ValueError("invalid secure input grant")
            ids.add(peer["id"])
            tokens.add(peer["token"])
        self._grants = copy.deepcopy(peers)
        self._machine_id = machine_id
        self._machine_text = payload["machine_id"]
        self._name = payload["name"]
        self._source_settings = path
        self._source_load = source_load
        self._app_version = app_version
        self._speeds = _DEFAULT_SPEEDS

    @property
    def machine_id(self):
        return self._machine_id

    @property
    def source_settings(self):
        return self._source_settings

    def identity(self):
        return {"id": self._machine_id, "name": self._name, "platform": "windows",
                "app": self._app_version, "caps": []}

    def _matches_pairing(self, peer, grant):
        return hmac.compare_digest(peer["token"], grant["token"])

    def _read_current(self):
        try:
            current = self._source_load()
            if (not isinstance(current, dict) or current.get("machine_id") != self._machine_text
                    or not isinstance(current.get("peers"), list)):
                return None, []
            self._speeds = _input_speeds(current)
            by_id, tokens = {}, set()
            for peer in current["peers"]:
                if not isinstance(peer, dict):
                    return None, []
                ident, token = peer.get("id"), peer.get("token")
                if not isinstance(ident, str) or not isinstance(token, str) or ident in by_id or token in tokens:
                    return None, []
                by_id[ident] = peer
                tokens.add(token)
            allowed = []
            for grant in self._grants:
                peer = by_id.get(grant["id"])
                if (peer is not None and peer.get("in_use", True) is True
                        and peer.get("allow_drive") is True and protocol.linkable(peer)
                        and peer.get("platform") == grant["platform"]
                        and self._matches_pairing(peer, grant)):
                    effective = copy.deepcopy(grant)
                    side = peer.get("side")
                    if side in return_edge.EDGES:
                        effective["side"] = side
                    if peer.get("left_out") is True:
                        effective["left_out"] = True
                    allowed.append(effective)
            return current, allowed
        except Exception:
            return None, []

    def peers(self):
        """Fresh copies of effective grants; source changes can only remove them."""
        _, allowed = self._read_current()
        return allowed

    def zones(self):
        """Validated crossing zones for currently effective grants from source settings."""
        current, allowed = self._read_current()
        if current is None or not allowed:
            return []
        raw = current.get("zones")
        if not isinstance(raw, list):
            return []
        allowed_ids = {peer["id"] for peer in allowed}
        found = []
        for zone in raw[:_MAX_ZONES]:
            cleaned = _sanitise_zone(zone, allowed_ids)
            if cleaned is not None:
                found.append(cleaned)
        return found

    def input_speeds(self):
        """(pointer, scroll, reverse) from the last source read that named this machine.

        These only scale input an approved peer already sends; they confer no authority.
        """
        return self._speeds

    def permits(self, peer_id, key_id, platform):
        for peer in self.peers():
            if (peer["id"] == protocol.id_text(peer_id) and peer["platform"] == platform
                    and hmac.compare_digest(protocol.key_id(peer["token"]), key_id)):
                return True
        return False


class CachedSource:
    """A ``source_load`` that reads the settings file only when it has changed.

    ``stamp()`` identifies the file as it is now (and makes any path checks); ``read()`` parses it.
    Within ``recheck`` seconds of the last good check the parsed value is returned with no file
    access; after that the stamp is taken again and the file is read only if the stamp differs.
    A failed stamp or read is raised and never cached, so the policy fails closed at once.
    """

    def __init__(self, read, stamp, *, clock=None, recheck=None):
        self._read = read
        self._stamp = stamp
        self._clock = clock or time.monotonic
        self._recheck = SOURCE_RECHECK_SECONDS if recheck is None else recheck
        self._lock = threading.Lock()
        self._checked = None
        self._seen = None
        self._value = None

    def __call__(self):
        with self._lock:
            now = self._clock()
            if self._checked is not None and 0 <= now - self._checked < self._recheck:
                return self._value
            self._checked = None
            try:
                stamp = self._stamp()
                if stamp != self._seen or self._value is None:
                    self._value = self._read()
                    self._seen = stamp
            except BaseException:
                self._seen = self._value = None
                raise
            self._checked = now
            return self._value


class _GrantBook(receiver.PeerBook):
    def __init__(self, policy):
        self._policy = policy
        super().__init__(lambda: {"peers": policy.peers(), "zones": policy.zones()}, lambda _settings: None)

    def peers(self):
        return self._policy.peers()

    read = peers

    def zones(self):
        return self._policy.zones()

    def admit(self, key_id, own_id, peer_id, changes):
        entry = self.find(key_id)
        if entry is None:
            return receiver.GONE, None
        if own_id != self._policy.machine_id or peer_id == own_id or entry["id"] != protocol.id_text(peer_id):
            return receiver.WRONG_ID, None
        if changes.get("platform") != entry["platform"]:
            return receiver.IN_USE_OFF, None
        return receiver.ADMITTED, entry

    def store_paired(self, peer, ids):
        return None

    def mark_dormant(self, token, reason):
        return False


class _NoClipboard:
    @staticmethod
    def change_stamp():
        return None


class _SecureReceiver(receiver.LinkResponder):
    _shows_pairing_kept = False

    def __init__(self, policy, *, injector, desktop, available, status_callback):
        self._policy = policy
        self._desktop_available = available
        self._speeds = None
        self._armed_signature = None
        book = _GrantBook(policy)
        super().__init__(
            book, policy.identity, status_callback=status_callback,
            injector=injector, desktop=desktop, clipboard=_NoClipboard(),
            zones=book.zones,
            available=self._ready, max_frame_bytes=MAX_FRAME_BYTES,
        )

    def _handshake(self, connection, host, accepted):
        if _remote_source(host) is not True:
            return None
        return super()._handshake(connection, host, accepted)

    def _arm_locked(self, peers, zones, arrival_peer=None, landed=False):
        owner = self._category_owners["mouse"] if self._independent_mode else self._owner
        if owner is not None and self._input_mode != "keyboard":
            signature = (
                owner.peer_id, self._input_mode, peers, zones, self._reach,
                self._resistance, self._way_back, self._notch_return_zone,
                self._display_peer_zone,
            )
            # The worker polls peers_changed() every 200 ms to detect grant removal.
            # Skipping identical re-arms keeps accumulated edge-push pressure intact.
            if arrival_peer is None and self._zones_live and signature == self._armed_signature:
                return
        else:
            signature = None
        super()._arm_locked(peers, zones, arrival_peer=arrival_peer, landed=landed)
        self._armed_signature = copy.deepcopy(signature) if (self._zones_live and signature is not None) else None

    def _disarm_locked(self):
        self._armed_signature = None
        super()._disarm_locked()

    def _zones_locked(self, link, read, after, geometry=None):
        if not self._armed or self._crossings_held_locked(link):
            return False
        if not self._check_link(link):
            return True
        try:
            return super()._zones_locked(link, read, after, geometry=geometry)
        except Exception:
            after.extend(self._end_locked(link))
            link.close()
            self._set_status(receiver.ServerState.ERROR, "Secure input desktop geometry failed")
            return True

    def _apply_motion_path_locked(self, link, read, after):
        if not self._check_link(link):
            return
        try:
            super()._apply_motion_path_locked(link, read, after)
        except Exception:
            after.extend(self._end_locked(link))
            link.close()
            self._set_status(receiver.ServerState.ERROR, "Secure input desktop geometry failed")

    def peers_changed(self):
        # The worker polls every 200 ms: close stale links as soon as Winlogon leaves,
        # even when the driver is briefly idle after clicking a UAC prompt.
        if not self._check_available():
            return
        super().peers_changed()

    def _ready(self):
        try:
            return self._desktop_available() is True and bool(self._policy.peers())
        except Exception:
            return False

    def _check_link(self, link):
        if (not link.closed.is_set() and self._ready()
                and self._policy.permits(link.peer_id, link.key_id, link.platform)):
            return True
        with self._lock:
            self._end_locked(link)
            link.close()
        return False

    def _dispatch(self, link, message):
        kind = message.get("type") if isinstance(message, dict) else None
        if kind not in _MESSAGE_TYPES:
            with self._lock:
                after = self._end_locked(link)
                link.close()
            self._run(after)
            return
        if self._check_link(link):
            self._follow_speeds()
            super()._dispatch(link, message)

    def _follow_speeds(self):
        # Without this the secure desktop ran at 1.0 whatever the user chose.
        # _check_link has just read the source settings, so the speeds are as fresh as the grant.
        speeds = self._policy.input_speeds()
        if speeds != self._speeds:
            # Under the responder lock, so another link's message never straddles the swap.
            with self._lock:
                self._speeds = speeds
                self.input_scale = receiver.InputScale(*speeds)

    def _inject_locked(self, link, read, pointer_gesture=False, *, scaled=False, geometry=None):
        if read["type"] in _INPUT_TYPES and self._check_link(link):
            try:
                super()._inject_locked(link, read, pointer_gesture=pointer_gesture, scaled=scaled,
                                       geometry=geometry)
            except Exception:
                self._end_locked(link)
                link.close()
                self._set_status(receiver.ServerState.ERROR, "Secure input injection failed")

    def _release_locked(self, link, let_go=False):
        # Secure input never carries a file drag, so even let-go releases every hold.
        # The ordinary receiver's exception logs include key names and backend
        # exception text, either of which can contain privileged typed input.
        link.pointer_gesture.clear()
        failed = False
        for (kind, name), us in reversed(list(link.held.items())):
            try:
                if kind == "key":
                    self._injector.inject_key(name, down=False, us=us)
                else:
                    self._injector.inject_mouse_button(name, down=False)
            except Exception:
                failed = True
        link.held.clear()
        try:
            release_all = getattr(self._injector, "release_all", None)
        except Exception:
            release_all = None
            failed = True
        try:
            if release_all is not None:
                release_all()
        except Exception:
            failed = True
        if failed:
            self._set_status(receiver.ServerState.ERROR, "Secure input release failed")

    def _refusal_locked(self, link, focus):
        if not self._check_link(link):
            return "not_allowed", None
        return super()._refusal_locked(link, focus)

    def _home_if_locked(self, link):
        # The writer's idle heartbeat also revokes peers that send nothing.
        self._check_link(link)

    def _land(self, link, focus, visit):
        # Focus grants ownership only. It never changes a desktop or clears a lock.
        with self._lock:
            if self._arriving_visit == visit:
                self._arriving_visit = None

    def _clipboard_back(self, link, *_visit_stamp_epoch):
        # Nothing goes back from the secure desktop's clipboard, whatever the base receiver passes.
        return None


def create_receiver(policy, *, injector, desktop, available, status_callback):
    """Create an input-only LinkResponder; the caller owns start(port) and stop().

    ``available()`` must return the boolean True only for the worker's own active
    console session on Winlogon. Exceptions, other values or revoked settings end
    ownership and links, releasing held input. ``injector`` must bind each input
    thread to that worker desktop before injection and release. These dependencies
    are required: the privileged listener never falls back to user-app modules.
    """
    if (not isinstance(policy, GrantPolicy) or injector is None or desktop is None
            or not callable(available) or not callable(status_callback)):
        raise ValueError("secure input requires policy, injector, desktop and state callbacks")
    return _SecureReceiver(policy, injector=injector, desktop=desktop, available=available,
                           status_callback=status_callback)
