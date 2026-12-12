"""Fresh local-session observations for file drops, independent of screen capture consent."""
import threading
import time


def _session_safe():
    from portal_capture_qt import _linux_safe
    return _linux_safe()


class SessionSafety:
    def __init__(self, check=None, *, clock=time.monotonic):
        self._check, self._clock = check or _session_safe, clock
        self._lock = threading.Lock()
        self._stop = None
        self._thread = None
        self._observation = (False, float("-inf"))

    def start(self):
        with self._lock:
            if self._stop is not None and not self._stop.is_set():
                return
            stopping = self._stop = threading.Event()
            self._observation = (False, float("-inf"))
        def observe():
            while not stopping.is_set():
                try:
                    safe = self._check() is True
                except Exception:
                    safe = False
                with self._lock:
                    if self._stop is stopping and not stopping.is_set():
                        self._observation = (safe, self._clock())
                stopping.wait(.5)
        self._thread = threading.Thread(target=observe, daemon=True, name="Beamer-pinned-session")
        self._thread.start()

    def safe(self):
        with self._lock:
            safe, when = self._observation
            return bool(self._stop is not None and not self._stop.is_set()
                        and safe and self._clock() - when < .75)

    def stop(self):
        with self._lock:
            if self._stop is not None:
                self._stop.set()
            self._observation = (False, float("-inf"))

    def close(self):
        self.stop()
