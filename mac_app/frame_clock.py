"""Frame callbacks on the display refresh, with a common-mode timer fallback."""

import AppKit
import Quartz
import time
from core.design_policy import LIVE_RATE, MIN_RATE, PREVIEW_RATE, FrameGate

# Thumbnails share the conservative community-design preview ceiling.
PREVIEW_MAX_RATE = PREVIEW_RATE

_DIVISOR = 1


def set_divisor(n):
    global _DIVISOR
    _DIVISOR = n


def divisor():
    return _DIVISOR


class _Fire(AppKit.NSObject):
    def fire_(self, _sender):
        if self.gate is None or self.gate.ready(time.monotonic()):
            self.callback()


class FrameClock:
    """Calls `callback()` on the display refresh where macOS provides a display link."""

    def __init__(self, view, callback, max_rate=None):
        self.view = view
        self.callback = callback
        self.max_rate = max_rate
        self.screen = None
        self.source = None

    def start(self):
        if self.source is not None:
            return
        target = _Fire.alloc().init()
        target.callback = self.callback
        runloop = AppKit.NSRunLoop.mainRunLoop()
        window = None if self.view is None else self.view.window()
        # Overlays bind the crossing screen before their first panel exists. With
        # no association yet, use the fastest screen rather than cap ProMotion.
        screen = self.screen or (window.screen() if window is not None else max(
            AppKit.NSScreen.screens() or [None], key=lambda each: getattr(each, "maximumFramesPerSecond", lambda: 0)() if each else 0)
        )
        rate = int(getattr(screen, 'maximumFramesPerSecond', lambda: LIVE_RATE)())
        if rate < MIN_RATE:
            rate = LIVE_RATE
        if self.max_rate is not None:
            rate = min(rate, self.max_rate)
        link_owner = screen if self.view is None else self.view
        if (screen is not None and (self.view is None or window is not None)
                and hasattr(link_owner, "displayLinkWithTarget_selector_")
                and hasattr(screen, "maximumFramesPerSecond")):
            link = link_owner.displayLinkWithTarget_selector_(target, "fire:")
            target_rate = max(1, rate // _DIVISOR)
            target.minimum_interval = 1.0 / target_rate
            # Native display callbacks are already paced. Gating their Python entry
            # times again loses frames when a callback arrives slightly early.
            preview_cap = self.max_rate is not None and self.max_rate <= PREVIEW_MAX_RATE
            target.gate = FrameGate(target_rate) if preview_cap or _DIVISOR > 1 else None
            link.setPreferredFrameRateRange_(Quartz.CAFrameRateRangeMake(target_rate, target_rate, target_rate))
            link.addToRunLoop_forMode_(runloop, AppKit.NSRunLoopCommonModes)
            self.source = link
        else:
            # Older macOS still reports the screen rate even without the display-link API.
            target.minimum_interval = max(1, _DIVISOR) / max(1, rate)
            target.gate = None
            timer = AppKit.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
                target.minimum_interval, target, "fire:", None, True
            )
            runloop.addTimer_forMode_(timer, AppKit.NSRunLoopCommonModes)
            self.source = timer

    def stop(self):
        source, self.source = self.source, None
        if source is not None:
            source.invalidate()

    def is_alive(self):
        return self.source is not None
