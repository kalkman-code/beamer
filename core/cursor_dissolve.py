"""Captured pointer pixels and a bounded, independent cursor-hide lifetime."""

from dataclasses import dataclass
import logging
import math
import threading


LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Snapshot:
    width: int
    height: int
    rgba: bytes
    hotspot: tuple = (0, 0)
    scale: float = 1.0

    def __post_init__(self):
        if (not isinstance(self.width, int) or not isinstance(self.height, int)
                or not 0 < self.width <= 1024 or not 0 < self.height <= 1024
                or len(self.rgba) != self.width * self.height * 4
                or not math.isfinite(self.scale) or self.scale <= 0
                or len(self.hotspot) != 2 or not all(math.isfinite(v) for v in self.hotspot)):
            raise ValueError("invalid cursor snapshot")
        object.__setattr__(self, "rgba", bytes(self.rgba))


class Lifetime:
    """Own only the dissolve hide reason; an old watchdog cannot end a new crossing."""

    def __init__(self, capture, hide, show):
        self.capture, self.hide, self.show = capture, hide, show
        self.snapshot = None
        self._lock = threading.RLock()
        self._generation = 0
        self._timer = None
        self._active = False
        self._restore_retries = 0

    @property
    def active(self):
        with self._lock:
            return self._active

    def begin(self, snapshot=None):
        with self._lock:
            if not self.finish():
                return None
            self.snapshot = None
            try:
                snapshot = self.capture() if snapshot is None else snapshot
                if not isinstance(snapshot, Snapshot):
                    return None
                self.snapshot = snapshot
                self._generation += 1
                generation = self._generation
                self._restore_retries = 0
                self._active = True
                self.hide("dissolve")
                self._timer = threading.Timer(0.5, self._expire, args=(generation,))
                self._timer.daemon = True
                self._timer.start()
            except Exception:
                self.finish()
                self.snapshot = None
            return self.snapshot

    def _expire(self, generation):
        with self._lock:
            if generation == self._generation:
                self._timer = None
                self.finish()

    def finish(self):
        with self._lock:
            if self._active:
                try:
                    self.show("dissolve")
                except Exception:
                    if not self._restore_retries:
                        LOGGER.exception("Could not restore the cursor after Dissolve; retrying independently")
                    self._restore_retries += 1
                    if self._timer is None:
                        self._generation += 1
                        self._timer = threading.Timer(0.25, self._expire, args=(self._generation,))
                        self._timer.daemon = True
                        self._timer.start()
                    return False
                self._active = False
            self._generation += 1
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            return True
