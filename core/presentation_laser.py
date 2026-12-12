"""Session-scoped pointer overlay; never inject a key or move the cursor.

The owner calls configure from current pairing/input/consent state, then handle
and tick on the GUI thread. Only a valid on event renews the short lease.
"""

import math
import time

CAPABILITY = "presentation_laser_v1"
MESSAGE_TYPE = "presentation_laser"
LEASE_SECONDS = 2.0


def parse_event(message):
    if (not isinstance(message, dict) or getattr(message, "malformed", False)
            or set(message) != {"type", "data"}):
        return None
    data = message["data"]
    if (message["type"] != MESSAGE_TYPE or not isinstance(data, dict)
            or set(data) != {"on"} or type(data["on"]) is not bool):
        return None
    return data["on"]


class LaserController:
    def __init__(self, *, show, hide, position, clock=time.monotonic):
        self.show = show
        self.hide = hide
        self.position = position
        self.clock = clock
        self._peer = None
        self._deadline = None

    @property
    def active(self):
        return self._deadline is not None

    def configure(self, *, peer, allowed):
        current = peer if allowed is True and isinstance(peer, str) and peer else None
        if current != self._peer:
            self._clear()
        self._peer = current

    def handle(self, peer, message):
        on = parse_event(message)
        if on is None or self._peer is None or peer != self._peer:
            return False
        if not on:
            self._clear()
            return True
        self._deadline = self.clock() + LEASE_SECONDS
        return self.tick()

    def tick(self):
        if self._deadline is None:
            return False
        if self.clock() >= self._deadline:
            self._clear()
            return False
        try:
            x, y = self.position()
            if not math.isfinite(x) or not math.isfinite(y):
                raise ValueError("invalid pointer position")
            self.show((x, y))
            return True
        except Exception:
            self._clear()
            return False

    def _clear(self):
        active = self.active
        self._deadline = None
        if active:
            self.hide()

    def close(self):
        self.configure(peer=None, allowed=False)
