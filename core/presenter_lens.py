"""Local presenter magnification; pixels never leave the receiving process."""

import math
import threading
from dataclasses import dataclass

from core import feature_flags


@dataclass(frozen=True)
class Plan:
    source: tuple
    lens: tuple


def overlaps(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def geometry(point, screens, *, zoom=2.0, radius=96):
    """Keep a bounded crop and its offset lens on one display, without self-capture."""
    if (type(zoom) not in (int, float) or not math.isfinite(zoom) or not 1.5 <= zoom <= 4
            or type(radius) is not int or not 48 <= radius <= 144
            or not isinstance(point, (tuple, list)) or len(point) != 2
            or any(type(n) not in (int, float) or not math.isfinite(n) for n in point)):
        return None
    x, y = point
    for screen in screens:
        if (not isinstance(screen, (tuple, list)) or len(screen) != 4
                or any(type(n) not in (int, float) or not math.isfinite(n) for n in screen)):
            continue
        left, top, width, height = (int(n) for n in screen)
        diameter, crop = radius * 2, max(1, round(radius * 2 / zoom))
        if not (left <= x < left + width and top <= y < top + height) or min(width, height) < diameter:
            continue
        sx = max(left, min(round(x - crop / 2), left + width - crop))
        sy = max(top, min(round(y - crop / 2), top + height - crop))
        source = (sx, sy, crop, crop)
        lx = max(left, min(round(x - radius), left + width - diameter))
        ly = max(top, min(round(y - radius), top + height - diameter))
        candidates = [(sx + crop + 12, ly), (sx - diameter - 12, ly),
                      (lx, sy + crop + 12), (lx, sy - diameter - 12)]
        for cx, cy in candidates:
            lens = (cx, cy, diameter, diameter)
            if (left <= cx and top <= cy and cx + diameter <= left + width
                    and cy + diameter <= top + height and not overlaps(source, lens)):
                return Plan(source, lens)
    return None


def _launch(work):
    worker = threading.Thread(target=work, name='Beamer-presenter-lens', daemon=True)
    worker.start()
    return worker


class Lens:
    """Call on the UI thread. The native capture adapters bound each worker's lifetime."""

    def __init__(self, capture_factory, overlay, dispatch, *, launch=_launch):
        self.capture_factory, self.overlay, self.dispatch = capture_factory, overlay, dispatch
        self.launch = launch
        self.capture = None
        self.active = False
        self.status = 'off'
        self.zoom, self.radius = 2.0, 96
        self._generation = 0
        self._busy = False
        self._closed = False
        self._worker = None

    def set_enabled(self, enabled, *, zoom=2.0, radius=96):
        if (enabled is not True or self._closed
                or not getattr(feature_flags, 'PRESENTER_LENS_ENABLED', False)):
            self._disable()
            return enabled is not True
        if geometry((500, 400), [(0, 0, 2000, 1600)], zoom=zoom, radius=radius) is None:
            return False
        self.zoom, self.radius = zoom, radius
        if self.active:
            return True
        try:
            self.capture = self.capture_factory()
            self.capture.set_enabled(True)
            if not self.capture.available():
                self._disable()
                self.status = 'unavailable'
                return False
        except Exception:
            self._disable()
            self.status = 'unavailable'
            return False
        self._generation += 1
        self.active, self.status = True, 'ready'
        return True

    def _disable(self):
        self.active = False
        self._generation += 1
        self.status = 'off'
        self.overlay.hide()
        if self.capture is not None:
            self.capture.stop()
            self.capture = None

    def tick(self):
        if not getattr(feature_flags, 'PRESENTER_LENS_ENABLED', False):
            self._disable()
        if not self.active or self._busy:
            return
        self._busy = True
        try:
            point, screens = self.overlay.locate()
            plan = geometry(point, screens, zoom=self.zoom, radius=self.radius)
            if plan is None or not self.overlay.prepare(plan):
                self.overlay.hide()
                self._busy = False
                return
        except Exception:
            self.overlay.hide()
            self.status = 'unavailable'
            self._busy = False
            return
        generation, capture = self._generation, self.capture
        def work():
            try:
                frame = capture.capture(plan.source)
            except Exception:
                frame = None
            self.dispatch(lambda: self._complete(generation, capture, frame, plan))
        self._worker = self.launch(work)

    def _complete(self, generation, capture, frame, plan):
        self._busy = False
        if (generation != self._generation or not self.active or self._closed
                or not getattr(feature_flags, 'PRESENTER_LENS_ENABLED', False)):
            return
        try:
            if frame is not None and capture.safe() and self.overlay.present(frame, plan):
                self.status = 'active'
                return
        except Exception:
            pass
        self.status = 'unavailable'
        self.overlay.hide()

    def close(self):
        self._closed = True
        self._disable()
        self.overlay.close()
        if isinstance(self._worker, threading.Thread) and self._worker is not threading.current_thread():
            self._worker.join(.7)
