"""Reuse portal acceptance against an owned virtual KWin and a private session bus."""

import os
import sys
import threading
import time

import wayland_proof as proof


class KdeHand(proof.Hand):
    def __init__(self):
        sys.path.insert(0, os.environ["BEAMER_KDE_PROTOCOL_DIR"])
        from pywayland.client import Display
        from fake_input import OrgKdeKwinFakeInput
        self.display = Display(os.environ["WAYLAND_DISPLAY"])
        self.display.connect()
        registry = self.display.get_registry()
        def global_object(registry, ident, name, version):
            if name == "org_kde_kwin_fake_input":
                self.input = registry.bind(ident, OrgKdeKwinFakeInput, min(version, 6))
        registry.dispatcher["global"] = global_object
        self.display.roundtrip()
        self.display.roundtrip()
        self.input.authenticate("Beamer isolated proof", "Only the job's virtual KWin")
        self._lock = threading.RLock()
        self.flush()

    def flush(self):
        self.display.flush()
        self.display.roundtrip()

    def key(self, code, down):
        with self._lock:
            self.input.keyboard_key(code, int(down))
            self.flush()

    def move(self, dx, dy):
        with self._lock:
            self.input.pointer_motion(float(dx), float(dy))
            self.flush()

    def to(self, x, y):
        with self._lock:
            self.input.pointer_motion_absolute(float(x), float(y))
            self.flush()
        time.sleep(0.1)

    def button(self, code, down):
        with self._lock:
            self.input.button(code, int(down))
            self.flush()

    def wheel(self, steps):
        with self._lock:
            self.input.axis(0, float(steps * 10))
            self.flush()

    def answer_later(self, chords, delay=2.5, gap=0.8):
        # RemoteDesktop defaults to remembering; Tab/Space used to turn it off.
        # InputCapture's separate dialog still needs its opt-in checkbox selected.
        answer = [(15,), (57,), (28,)] if chords == proof.CAPTURE_ANSWER else [(28,)]
        return super().answer_later(answer, delay=delay, gap=gap)


proof.Hand = KdeHand

if __name__ == "__main__":
    proof.register_proof_identity()
    try:
        proof.main()
    except Exception as error:
        proof.check("KDE native portal proof completes", False, str(error))
    print(f"{len(proof.failures)} failed" if proof.failures else "all passed", flush=True)
    raise SystemExit(min(len(proof.failures), 100))
