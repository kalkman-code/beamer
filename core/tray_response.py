"""Bound tray work to existing ping events; never schedule a refresh clock."""

import threading
import time


class TrayResponseCounter:
    def __init__(self, callback, clock=time.monotonic):
        self._callback = callback
        self._clock = clock
        self._lock = threading.Lock()
        self._enabled = False
        self._requested_at = None
        self._sampled_at = None
        self._sample = None

    @property
    def enabled(self):
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled):
        with self._lock:
            enabled = bool(enabled)
            if enabled == self._enabled:
                return
            self._enabled = enabled
            self._requested_at = None
            self._sampled_at = None
            self._sample = None

    def request(self, *_args):
        """Reserve the shared peer budget before waking the UI thread."""
        with self._lock:
            if not self._enabled:
                return False
            now = self._clock()
            if self._requested_at is not None and now - self._requested_at < 1:
                return False
            self._requested_at = now
        self._callback()
        return True

    def sample(self, milliseconds, connected):
        with self._lock:
            if not self._enabled or not connected:
                self._sampled_at = None
                self._sample = None
                return None
            now = self._clock()
            if self._sampled_at is None or now - self._sampled_at >= 1:
                self._sampled_at = now
                self._sample = milliseconds if type(milliseconds) is int and milliseconds >= 0 else None
            return self._sample
