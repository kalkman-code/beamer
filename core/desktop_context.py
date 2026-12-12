"""One bounded background collector for all locally consenting phone links."""

import hashlib
import json
import threading
import time

from core import desktop_context_wire as wire
from core import feature_flags


class DesktopContextFeed:
    def __init__(self, server, adapter, clock=time.monotonic):
        self.server = server
        self.adapter = adapter
        self._clock = clock
        self._sent = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None

    def start(self):
        if not feature_flags.PHONE_FEATURES:
            return
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._wake.clear()
            self._thread = threading.Thread(target=self._run, name="Beamer-context", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
            if not self._thread.is_alive():
                self._thread = None

    def changed(self):
        self._wake.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception:
                # Native failures clear on the next sample; context must never take input down.
                self._sent.clear()
            self._wake.wait(1.0)
            self._wake.clear()

    def poll(self):
        targets = self.server.context_targets()
        live = {(link, generation) for link, generation, _ in targets}
        self._sent = {key: value for key, value in self._sent.items() if key in live}
        active = [policy for _, _, policy in targets if policy["enabled"]]
        sample = {}
        if active:
            try:
                sample = self.adapter.snapshot(
                    include_window_title=any(p["window_titles"] for p in active),
                    include_media=any(p["media"] for p in active),
                    include_presentation=any(p["presentation"] for p in active),
                    include_notes=any(p["notes"] for p in active))
            except Exception:
                sample = {}
        if self._stop.is_set():
            return
        now = self._clock()
        for link, generation, policy in targets:
            content = wire.message(sample, policy, 1)
            fingerprint = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).digest()
            previous, sent_at = self._sent.get((link, generation), (None, float("-inf")))
            if fingerprint != previous or now - sent_at >= 5:
                if self.server.send_context(link, generation, sample, policy):
                    self._sent[(link, generation)] = (fingerprint, now)
