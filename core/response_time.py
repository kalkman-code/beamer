"""Local, monotonic round-trip samples carried by optional ping probes."""

import threading
import time


FRESH_SECONDS = 3.0
MAX_RESPONSE_MS = int(FRESH_SECONDS * 1000)
_MAX_PROBE_ID = 2**31 - 1


class ResponseTime:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._next_id = 0
        self._pending = None
        self._sample = None
        self._jitter = None

    def new_probe(self):
        now = self._clock()
        with self._lock:
            if self._pending is not None:
                if now - self._pending[1] < FRESH_SECONDS:
                    return None
                self._pending = None
            self._next_id += 1
            if self._next_id > _MAX_PROBE_ID:
                self._next_id = 1
            return self._next_id

    def sent(self, identifier):
        now = self._clock()
        with self._lock:
            self._pending = (identifier, now)

    def echoed(self, identifier):
        now = self._clock()
        with self._lock:
            pending = self._pending
            if pending is None or pending[0] != identifier:
                return False
            self._pending = None
            sent_at = pending[1]
            if now - sent_at > FRESH_SECONDS:
                return False
            elapsed = max(0.0, now - sent_at)
            previous = self._sample
            self._jitter = (abs(elapsed - previous[1])
                            if previous is not None and now - previous[0] <= FRESH_SECONDS else None)
            self._sample = (now, elapsed)
            return True

    def report(self, milliseconds):
        """Record a fresh round trip reported by the paired computer."""
        if type(milliseconds) is not int or not 0 <= milliseconds <= MAX_RESPONSE_MS:
            return False
        now = self._clock()
        with self._lock:
            previous = self._sample
            self._jitter = (abs(milliseconds / 1000 - previous[1])
                            if previous is not None and now - previous[0] <= FRESH_SECONDS else None)
            self._sample = (now, milliseconds / 1000)
        return True

    @property
    def response_time_ms(self):
        with self._lock:
            if self._sample is None:
                return None
            at, elapsed = self._sample
            if self._clock() - at > FRESH_SECONDS:
                self._sample = None
                return None
            return round(elapsed * 1000)

    @property
    def jitter_ms(self):
        """Absolute change between the last two fresh round trips, not one-way jitter."""
        with self._lock:
            if (self._sample is None or self._jitter is None
                    or self._clock() - self._sample[0] > FRESH_SECONDS):
                return None
            return round(self._jitter * 1000)

    def reset(self):
        with self._lock:
            self._pending = None
            self._sample = None
            self._jitter = None
