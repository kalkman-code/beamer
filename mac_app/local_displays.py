"""Crossings between this Mac's own displays. macOS moves the pointer across them by itself, so the
crossing engine, which only watches the edge that leads to another machine, never sees it. This
watches the pointer and, when it slides from one display onto another, says where it left and where
it landed, so the overlay can play the chosen effect's departure on one and its arrival on the other.

Geometry is Quartz global points, (x, y, w, h) with the origin at the primary display's top left.
Main thread only.
"""

import math
import time

try:
    import AppKit
except ImportError:  # pragma: no cover - pure geometry & watcher tests run without PyObjC
    AppKit = None

import desktop_mac

OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}
# Two movement events further apart than this are a warp, as an arrival from another machine or a
# switch makes, not the pointer sliding over a shared edge.
MAX_STEP_PX = 400.0
# Minimum time before re-triggering on the same display seam, preventing jitter/double-fires.
DEBOUNCE_S = 0.15
# Cooldown after an active LocalScreens crossing or arrival so the passive monitor stays quiet.
ACTIVE_SUPPRESS_S = 0.25
MOVED = (
    (AppKit.NSEventMaskMouseMoved | AppKit.NSEventMaskLeftMouseDragged
     | AppKit.NSEventMaskRightMouseDragged | AppKit.NSEventMaskOtherMouseDragged)
    if AppKit is not None else 0
)


def display_index(point, displays):
    if point is None:
        return None
    x, y = point
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    for index, (dx, dy, dw, dh) in enumerate(displays):
        if dx <= x < dx + dw and dy <= y < dy + dh:
            return index
    return None


def crossing_between(previous, point, displays):
    """(exit_point, exit_edge, entry_point, entry_edge) when the step from `previous` to `point`
    moves the pointer onto another display, else None. The exit point is where the step meets the
    edge of the display it left; through a corner the sideways edge wins."""
    if previous is None or point is None:
        return None
    if not (math.isfinite(previous[0]) and math.isfinite(previous[1])
            and math.isfinite(point[0]) and math.isfinite(point[1])):
        return None
    left_from, landed_on = display_index(previous, displays), display_index(point, displays)
    if left_from is None or landed_on is None or left_from == landed_on:
        return None
    if math.dist(previous, point) > MAX_STEP_PX:
        return None
    x, y = point
    dx, dy, dw, dh = displays[left_from]
    if x >= dx + dw:
        edge = "right"
    elif x < dx:
        edge = "left"
    elif y >= dy + dh:
        edge = "bottom"
    else:
        edge = "top"
    exit_point = (min(max(x, dx), dx + dw - 1), min(max(y, dy), dy + dh - 1))
    return exit_point, edge, (x, y), OPPOSITE[edge]


class LocalDisplayWatcher:
    """Calls `on_cross(exit_point, exit_edge, entry_point, entry_edge)` for every slide between two
    of this Mac's displays while `enabled()` is true and not suppressed by active own-screen
    resistance. One global monitor for other apps' windows and one local for Beamer's own, as
    NSEvent splits them."""

    def __init__(self, on_cross, enabled, logger, *, suppressed=None,
                 debounce_s=DEBOUNCE_S, active_suppress_s=ACTIVE_SUPPRESS_S,
                 clock=time.monotonic, cursor_position=None, monitors_provider=None):
        self.on_cross = on_cross
        self.enabled = enabled
        self.logger = logger
        self.suppressed = suppressed
        self.debounce_s = max(0.0, float(debounce_s))
        self.active_suppress_s = max(0.0, float(active_suppress_s))
        self.clock = clock
        self._cursor_position = cursor_position or desktop_mac.cursor_position
        self._monitors_provider = monitors_provider or desktop_mac.monitors
        self.previous = None
        self.displays = []
        self.monitors = []
        self.observer = None
        self._last_seam = None
        self._last_cross_at = None
        self._suppressed_until = 0.0

    def start(self):
        self._read_displays()
        if AppKit is None:
            return
        mask = (AppKit.NSEventMaskMouseMoved | AppKit.NSEventMaskLeftMouseDragged
                | AppKit.NSEventMaskRightMouseDragged | AppKit.NSEventMaskOtherMouseDragged)
        self.monitors = [
            AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, self._moved),
            AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(mask, self._moved_local),
        ]
        self.observer = AppKit.NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
            AppKit.NSApplicationDidChangeScreenParametersNotification, None,
            AppKit.NSOperationQueue.mainQueue(), lambda _note: self._read_displays(),
        )

    def stop(self):
        if AppKit is not None:
            for monitor in self.monitors:
                if monitor is not None:
                    AppKit.NSEvent.removeMonitor_(monitor)
            if self.observer is not None:
                AppKit.NSNotificationCenter.defaultCenter().removeObserver_(self.observer)
        self.monitors = []
        self.observer = None
        self.reset()

    def reset(self):
        self.previous = None
        self._last_seam = None
        self._last_cross_at = None

    def note_active_crossing(self, hold_s=None):
        """Record an active LocalScreens crossing or remote arrival so the passive monitor
        never double-fires on the resulting pointer move."""
        duration = self.active_suppress_s if hold_s is None else max(0.0, float(hold_s))
        self._suppressed_until = max(self._suppressed_until, self.clock() + duration)
        self.previous = None

    def _read_displays(self):
        self.displays = [(r.x, r.y, r.width, r.height) for r in self._monitors_provider()]
        self.previous = None

    def _moved_local(self, event):
        self._moved(event)
        return event

    def _moved(self, _event):
        try:
            if (self.suppressed is not None and self.suppressed()) or not self.enabled() or len(self.displays) < 2:
                self.previous = None
                return
            now = self.clock()
            point = self._cursor_position()
            if now < self._suppressed_until:
                self.previous = point
                return
            previous = self.previous
            found = crossing_between(previous, point, self.displays)
            self.previous = point
            if found is None:
                return
            seam = frozenset((display_index(previous, self.displays),
                              display_index(point, self.displays)))
            if (self._last_cross_at is not None and self._last_seam == seam
                    and (now - self._last_cross_at) < self.debounce_s):
                return
            self._last_seam = seam
            self._last_cross_at = now
            self.on_cross(*found)
        except Exception:
            self.logger.exception("local display crossing failed")
