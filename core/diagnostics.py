"""Volatile desktop reporting data, constructed from allowed scalars only.

Callers supply actual running-app metadata and aggregate outcomes, never input
events, exceptions, peer objects or logs. A numeric secret can look like a build
number: format checks cannot replace that source boundary. This module performs
no file access or upload; the support UI owns explicit selection and preview.
"""

from collections import deque
import math
import re
import threading
import time


_MAX_EVENTS = 128
_WINDOW_MS = 300000
_MAX_COUNT = 10000
_PLATFORMS = frozenset(("macos", "windows", "linux"))
_CODES = frozenset(("connection_transition", "pairing_result", "permission_result", "operation_summary"))
_FEATURES = frozenset(("pairing", "connection", "trackpad", "keyboard", "air_mouse", "shortcuts",
                       "presenter", "media", "beam", "settings", "unknown"))
_STATES = frozenset(("disconnected", "pairing", "connecting", "connected", "reconnecting", "unknown"))
_ERRORS = frozenset(("none", "timeout", "permission_denied", "network_unavailable", "authentication_failed",
                     "version_mismatch", "peer_unavailable", "cancelled", "invalid_message", "unknown"))
_MODES = frozenset(("present", "media", "mouse", "pad", "type", "deck", "demo", "unknown"))
_OUTCOMES = frozenset(("never_attempted", "connected", "disconnected", "failed", "cancelled", "unknown"))
_APP_VERSION = re.compile(r"[0-9]{1,4}(\.[0-9]{1,4}){1,2}(-(alpha|beta|rc)\.[0-9]{1,4})?")
_APP_BUILD = re.compile(r"[0-9]{1,12}")
_OS_VERSION = re.compile(r"[0-9]{1,5}(\.[0-9]{1,5}){0,2}")


def _choice(value, allowed):
    return value if type(value) is str and value in allowed else "unknown"


def _formatted(value, pattern, limit):
    return value if type(value) is str and len(value) <= limit and pattern.fullmatch(value) else None


def _bounded(value, limit):
    return max(0, min(value, limit)) if type(value) is int else 0


class DiagnosticBuffer:
    """Thread-safe ring for aggregate outcomes, with detached schema-v1 exports.

    Times come only from the monotonic clock, in seconds. Exports rebase to the
    first retained event and end at the snapshot time. Expiry/count evictions
    contribute to a saturating lifetime dropped count; no uptime is exported.
    """

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._events = deque()
        self._dropped = 0
        self._last_now = 0

    def _now(self):
        seconds = self._clock()
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Invalid diagnostic clock")
        # A substituted clock must never make retained events run backwards.
        self._last_now = max(self._last_now, int(seconds * 1000))
        return self._last_now

    def _expire(self, now):
        while self._events and self._events[0][0] < now - _WINDOW_MS:
            self._events.popleft()
            self._dropped = min(self._dropped + 1, _MAX_COUNT)

    def record(self, *, code, feature="unknown", from_state="unknown", to_state="unknown",
               error="none", count=1, duration_ms=0):
        """Record one summary/transition; no per-input samples or free-text fields.

        Unrecognised state/error/feature values become unknown immediately;
        malformed counts/durations become zero. Unsupported event codes fail
        with a fixed message that contains none of the supplied value.
        """
        if type(code) is not str or code not in _CODES:
            raise ValueError("Invalid diagnostic event code")
        event = {
            "code": code,
            "feature": _choice(feature, _FEATURES),
            "from_state": _choice(from_state, _STATES),
            "to_state": _choice(to_state, _STATES),
            "error": _choice(error, _ERRORS),
            "count": _bounded(count, _MAX_COUNT),
            "duration_ms": _bounded(duration_ms, _WINDOW_MS),
        }
        with self._lock:
            now = self._now()
            self._expire(now)
            if len(self._events) == _MAX_EVENTS:
                self._events.popleft()
                self._dropped = min(self._dropped + 1, _MAX_COUNT)
            self._events.append((now, event))

    def export(self, *, platform, app_version=None, app_build=None, os_version=None,
               feature="unknown", mode="unknown", last_connection_outcome="unknown",
               wire_version=None, include_diagnostics=False):
        """Construct a closed, JSON-ready desktop artefact for local preview.

        Supply the running bundle's version/build and numeric OS release, not a
        whole bundle/settings dictionary. Windows/Linux build stays None unless
        their running artefact provides one. Peer/mobile data stays separate.
        The caller owns preview, attachment removal, saving and manual delivery;
        selecting diagnostics here is not authorisation to send anything.
        """
        if type(platform) is not str or platform not in _PLATFORMS:
            raise ValueError("Invalid desktop platform")
        if type(include_diagnostics) is not bool:
            raise ValueError("Invalid diagnostics selection")
        payload = {
            "schema_version": 1,
            "producer": {
                "platform": platform,
                "app_version": _formatted(app_version, _APP_VERSION, 32),
                "app_build": _formatted(app_build, _APP_BUILD, 12),
                "os_version": _formatted(os_version, _OS_VERSION, 19),
                "device_category": "desktop",
                "feature": _choice(feature, _FEATURES),
                "mode": _choice(mode, _MODES),
                "last_connection_outcome": _choice(last_connection_outcome, _OUTCOMES),
                "wire_version": wire_version if type(wire_version) is int and 1 <= wire_version <= 255 else None,
            },
            "desktops": [],
        }
        with self._lock:
            now = self._now()
            self._expire(now)
            if include_diagnostics:
                start = self._events[0][0] if self._events else now
                payload["diagnostics"] = {
                    "window_ms": now - start,
                    "dropped_events": self._dropped,
                    "events": [{"elapsed_ms": stamp - start, **event} for stamp, event in self._events],
                }
        return payload
