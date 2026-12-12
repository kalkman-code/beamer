"""Opt-in desktop locking and expiring display-awake leases over existing paired links.

Call on the adapter's owning thread. The adapter must supply current authenticated-link and
bilateral capability checks; a paired id or allow_drive alone never authorises this service.
"""

import logging
import time

from core import feature_flags, protocol
from core.i18n import N_

LOGGER = logging.getLogger("Beamer")
CAPABILITY = "desk_power_v1"
MESSAGE = "desk_power"
LEASE_SECONDS = 15
MAX_LEASE_SECONDS = 30
RENEW_SECONDS = 5
ACTIVE_SECONDS = 30
LOCK_COOLDOWN = 5
_DESKTOPS = frozenset(("mac", "macos", "darwin", "windows", "win32", "pc", "linux", "x11", "wayland"))
_RIGHTS = ("allow_lock", "allow_awake", "lock_with_desk", "keep_awake")
# Shown on a paired computer's card: "it" is that computer, as in "It drives this PC"; "this
# computer" and "this screen" are the one the user sits at.
_PERMISSION_CHOICES = (
    ("allow_lock", N_("Allow it to lock this computer"), "LOCK_ALL_ENABLED"),
    ("lock_with_desk", N_("Lock it with the desk"), "LOCK_ALL_ENABLED"),
    ("allow_awake", N_("Allow it to keep this screen awake"), "PEER_AWAKE_ENABLED"),
    ("keep_awake", N_("Keep its screen awake"), "PEER_AWAKE_ENABLED"),
)


def permissions(entry):
    data = entry.get("desk_power", {}) if isinstance(entry, dict) else {}
    return {key: isinstance(data, dict) and data.get(key) is True for key in _RIGHTS}


def permission_choices():
    return [(key, title) for key, title, flag in _PERMISSION_CHOICES if getattr(feature_flags, flag, False)]


def write_permissions(settings, token, key, value):
    """Update a fresh local settings snapshot; its adapter owns locking and atomic persistence."""
    if type(value) is not bool or key not in {field for field, _title in permission_choices()}:
        raise ValueError("Power permission is unavailable or invalid")
    rows = [entry for entry in settings.get("peers", [])
            if isinstance(entry, dict) and entry.get("token") == token]
    if len(rows) != 1:
        raise ValueError("That computer is no longer paired")
    entry = rows[0]
    if entry.get("platform") not in _DESKTOPS or entry.get("port") == 0:
        raise ValueError("Power permissions require a paired desktop computer")
    grant = permissions(entry)
    grant[key] = value
    entry["desk_power"] = grant
    return dict(grant)


def read(value):
    if not isinstance(value, dict) or set(value) != {"type", "data"} or value.get("type") != MESSAGE:
        return None
    data = value.get("data")
    if not isinstance(data, dict):
        return None
    action = data.get("action")
    if action in ("lock", "release") and set(data) == {"action"}:
        return action, None
    seconds = data.get("lease_seconds")
    if (action == "awake" and set(data) == {"action", "lease_seconds"}
            and type(seconds) is int and 1 <= seconds <= MAX_LEASE_SECONDS):
        return action, seconds
    return None


def message(action, lease_seconds=None):
    data = {"action": action}
    if lease_seconds is not None:
        data["lease_seconds"] = lease_seconds
    result = {"type": MESSAGE, "data": data}
    if read(result) is None:
        raise ValueError("Invalid desk power action")
    return result


def transport_allowed(own_caps, peer_caps, payload, *, secure=False):
    parsed = read(payload)
    if secure or parsed is None or CAPABILITY not in own_caps or CAPABILITY not in peer_caps:
        return False
    return (feature_flags.LOCK_ALL_ENABLED if parsed[0] == "lock"
            else feature_flags.PEER_AWAKE_ENABLED)


class Runtime:
    def __init__(self, peers, send, *, current, capable, group_allowed, native=None, clock=time.monotonic):
        if native is None:
            from core.desk_power_native import NativePower
            native = NativePower()
        self._peers, self._send = peers, send
        self._current, self._capable, self._group_allowed = current, capable, group_allowed
        self.native, self.clock = native, clock
        self._leases = {}
        self._sent = {}
        self._locks = {}
        self._activity = None
        self._awake = False
        self._closed = False
        self._available = True

    def _entries(self):
        try:
            return self._peers()
        except Exception:
            LOGGER.warning("Desk power settings are unavailable", exc_info=True)
            return []

    def _entry(self, peer):
        if not isinstance(peer, bytes) or len(peer) != 16:
            return None
        ident = protocol.id_text(peer)
        matches = [row for row in self._entries() if isinstance(row, dict) and row.get("id") == ident]
        if len(matches) != 1:
            return None
        entry = matches[0]
        if (entry.get("platform") not in _DESKTOPS or entry.get("port") == 0
                or entry.get("in_use", True) is not True or entry.get("dormant") is True):
            return None
        return entry

    def _allowed(self, peer, right, payload, *, outgoing=False):
        try:
            entry = self._entry(peer)
            return (entry is not None and permissions(entry)[right] and self._current(peer) is True
                    and self._capable(peer) is True
                    and self._group_allowed(peer, payload, outgoing=outgoing) is True)
        except Exception:
            LOGGER.warning("Desk power authority check failed", exc_info=True)
            return False

    def _post(self, peer, payload):
        try:
            return self._send(peer, payload) is True
        except Exception:
            LOGGER.warning("Could not send desk power action", exc_info=True)
            return False

    def _set_awake(self, wanted):
        if wanted == self._awake:
            return True
        try:
            if self.native.awake(wanted) is not True:
                return False
            self._awake = wanted
            return True
        except Exception:
            LOGGER.warning("Could not change desk display assertion", exc_info=True)
            return False

    def _lock_local(self):
        self._leases.clear()
        self._set_awake(False)
        try:
            return self.native.lock() is True
        except Exception:
            LOGGER.warning("Could not lock this desktop", exc_info=True)
            return False

    def receive(self, peer, payload):
        parsed = read(payload)
        if self._closed or not self._available or parsed is None:
            return False
        action, seconds = parsed
        if action == "lock":
            if (not getattr(feature_flags, "LOCK_ALL_ENABLED", False)
                    or not self._allowed(peer, "allow_lock", payload)):
                return False
            now = self.clock()
            previous = self._locks.get(peer)
            if previous is not None and now - previous < LOCK_COOLDOWN:
                return False
            self._locks[peer] = now
            return self._lock_local()
        if (not getattr(feature_flags, "PEER_AWAKE_ENABLED", False)
                or not self._allowed(peer, "allow_awake", payload)):
            return False
        if action == "release":
            self._leases.pop(peer, None)
            return self._set_awake(bool(self._leases))
        self._leases[peer] = self.clock() + seconds
        if self._set_awake(True):
            return True
        self._leases.pop(peer, None)
        return False

    def activity(self):
        """Record physical activity only; incoming peer input cannot sustain reference leases."""
        if not self._closed:
            self._activity = self.clock()

    def tick(self, available=True):
        if self._closed:
            return
        self._available = available is True
        now = self.clock()
        enabled = getattr(feature_flags, "PEER_AWAKE_ENABLED", False)
        awake = message("awake", LEASE_SECONDS)
        for peer, until in list(self._leases.items()):
            if (not enabled or not available or now >= until
                    or not self._allowed(peer, "allow_awake", awake)):
                self._leases.pop(peer, None)
        self._set_awake(bool(self._leases))
        active = (enabled and available and self._activity is not None
                  and 0 <= now - self._activity < ACTIVE_SECONDS)
        selected = set()
        if active:
            for row in self._entries():
                peer = protocol.read_id(row.get("id")) if isinstance(row, dict) else None
                if peer is not None and self._allowed(peer, "keep_awake", awake, outgoing=True):
                    selected.add(peer)
        for peer in set(self._sent) - selected:
            self._post(peer, message("release"))
            self._sent.pop(peer, None)
        for peer in selected:
            if peer not in self._sent or now - self._sent[peer] >= RENEW_SECONDS:
                if self._post(peer, awake):
                    self._sent[peer] = now

    def lock_all(self):
        result = {"local": False, "peers": {}}
        if self._closed or not getattr(feature_flags, "LOCK_ALL_ENABLED", False):
            return result
        payload = message("lock")
        for row in self._entries():
            peer = protocol.read_id(row.get("id")) if isinstance(row, dict) else None
            if peer is not None and self._allowed(peer, "lock_with_desk", payload, outgoing=True):
                result["peers"][protocol.id_text(peer)] = self._post(peer, payload)
        self._activity = None
        for peer in list(self._sent):
            self._post(peer, message("release"))
        self._sent.clear()
        result["local"] = self._lock_local()
        return result

    def disconnect(self, peer):
        self._leases.pop(peer, None)
        self._sent.pop(peer, None)
        self._set_awake(bool(self._leases))

    def close(self):
        if self._closed:
            self._set_awake(False)
            return
        self._closed = True
        for peer in self._sent:
            self._post(peer, message("release"))
        self._sent.clear()
        self._leases.clear()
        self._set_awake(False)
