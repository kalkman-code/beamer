"""GUI-thread lifecycle for the separate power and presenter experiments."""

import queue
import threading

from core import desk_power, feature_flags


class Services:
    def __init__(self, power, lens_factory, owner, safe):
        self.power, self._lens_factory, self._owner, self._safe = power, lens_factory, owner, safe
        self._inbox = queue.Queue(maxsize=32)
        self._activity = threading.Event()
        self._presenter = None
        self._lens_owner = None
        self._closed = False

    def activity(self):
        self._activity.set()

    def receive(self, peer, payload, current):
        parsed = desk_power.read(payload)
        if self._closed or parsed is None or not callable(current):
            return
        if not (feature_flags.LOCK_ALL_ENABLED if parsed[0] == "lock" else feature_flags.PEER_AWAKE_ENABLED):
            return
        try:
            self._inbox.put_nowait((peer, desk_power.message(*parsed), current))
        except queue.Full:
            pass

    def set_enabled(self, enabled):
        if self._closed:
            return False
        if enabled and (not feature_flags.PRESENTER_LENS_ENABLED or not self._safe()):
            return False
        if self._presenter is None:
            if not enabled:
                return True
            self._presenter = self._lens_factory()
        accepted = self._presenter.set_enabled(enabled)
        if accepted and enabled:
            self._lens_owner = self._owner()
        return accepted

    def tick(self):
        if self._closed:
            return
        try:
            safe = self._safe() is True
        except Exception:
            safe = False
        self.power.tick(available=safe)
        if self._activity.is_set():
            self._activity.clear()
            if safe:
                self.power.activity()
        for _ in range(32):
            try:
                peer, payload, current = self._inbox.get_nowait()
            except queue.Empty:
                break
            try:
                if safe and current() is True:
                    self.power.receive(peer, payload)
            except Exception:
                # A dead/replaced transport cannot authorise a queued native action.
                continue
        if self._presenter is not None and self._presenter.active:
            if not safe or not feature_flags.PRESENTER_LENS_ENABLED or self._owner() != self._lens_owner:
                self._presenter.set_enabled(False)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.power.close()
        if self._presenter is not None:
            self._presenter.close()
        while not self._inbox.empty():
            try:
                self._inbox.get_nowait()
            except queue.Empty:
                break
