"""Qt timer intervals matched to the screen displaying a widget."""

import math
import time
import weakref
from types import MethodType

from core.design_policy import LIVE_RATE, MIN_RATE, PREVIEW_RATE
from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from widget_screen import widget_screen

_DIVISOR = 1


def set_divisor(n: int) -> None:
    global _DIVISOR
    _DIVISOR = n


def divisor() -> int:
    return _DIVISOR


def refresh_rate(widget=None) -> float:
    """Refresh rate of the widget's associated screen, with geometry as a fallback.

    With no widget, use the fastest screen: an overlay starts before moving to its crossing.
    """
    screen = widget_screen(widget) if widget is not None else None
    screens = [screen] if screen is not None else QGuiApplication.screens()
    rates = [float(each.refreshRate()) for each in screens]
    # Missing/placeholder refresh metadata must not request a one-second timer.
    return max((rate for rate in rates if math.isfinite(rate) and rate >= MIN_RATE),
               default=float(LIVE_RATE))


# Thumbnails share the conservative community-design preview ceiling.
PREVIEW_MAX_RATE = PREVIEW_RATE


def frame_interval_ms(widget=None, max_rate=None) -> int:
    return max(1, math.ceil(1000.0 * _frame_period(widget, max_rate)))


def _frame_period(widget=None, max_rate=None):
    rate = refresh_rate(widget)
    if max_rate is not None:
        rate = min(rate, max_rate)
    return max(1, _DIVISOR) / rate


class FrameTimer(QTimer):
    """A live clock retaining fractional milliseconds and excluding render work from its period."""

    def __init__(self, parent, tick, period):
        super().__init__(parent)
        self.period = period
        self._running = False
        self._tick = weakref.WeakMethod(tick) if isinstance(tick, MethodType) else tick
        self.setSingleShot(True)
        self.setTimerType(Qt.TimerType.PreciseTimer)
        self.setInterval(math.ceil(period * 1000))
        self.timeout.connect(self._fire)

    def start(self):
        self._running = True
        self._deadline = time.monotonic() + self.period
        self._arm()

    def stop(self):
        self._running = False
        super().stop()

    def _arm(self):
        super().start(max(0, math.ceil((self._deadline - time.monotonic()) * 1000)))

    def _fire(self):
        tick = self._tick() if isinstance(self._tick, weakref.WeakMethod) else self._tick
        if tick is None:
            self.stop()
            return
        try:
            tick()
        finally:
            if self._running:
                self._deadline += self.period
                now = time.monotonic()
                # Millisecond rounding can leave the next frame slightly late
                # even with sub-budget work. Deliver it on the next event turn.
                # A whole missed period rebases instead of queuing old frames.
                if now - self._deadline >= self.period:
                    self._deadline = now + self.period
                self._arm()


def frame_timer(parent: QObject, tick, widget=None, max_rate=None) -> QTimer:
    if max_rate is None:
        return FrameTimer(parent, tick, _frame_period(widget))
    timer = QTimer(parent)
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.setInterval(frame_interval_ms(widget, max_rate))
    timer.timeout.connect(tick)
    return timer


def start_paced(timer: QTimer, widget=None, max_rate=None) -> None:
    if isinstance(timer, FrameTimer):
        timer.period = _frame_period(widget, max_rate)
    else:
        timer.setInterval(frame_interval_ms(widget, max_rate))
    timer.start()
