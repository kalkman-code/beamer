"""Wi-Fi pauses on a Mac: AWDL taking the radio off channel, read from round trips already measured.

AWDL (AirDrop, Handoff, AirPlay discovery) shares the Wi-Fi radio. On a MacBook using 5 GHz Wi-Fi,
the radio left the channel for 50 to 100 ms every 0.524 s, so most input
round trips stayed at a few milliseconds and about one in ten waited 50 to 100 ms or more (Beamer:
median 5.9 ms, 95th percentile 87.6 ms; ping: 9.5 % over 50 ms). With `awdl0` down the tail went.

The watch sees only that shape: a low median with a tail of such delays, in at least
FIRE_WINDOWS of the last FIRE_OF windows, on a route that leaves by Wi-Fi while `awdl0` is
active. A slow link (high median), one bad window, Ethernet or an inactive `awdl0` never fire it.
It sends nothing and asks about the radio only for a window with enough input to judge.
"""

from __future__ import annotations

import collections
import math

WINDOW_SECONDS = 10.0
MIN_SAMPLES = 20             # fewer trips than this in a window say nothing either way
LOW_MEDIAN = 0.020           # AWDL leaves most trips fast; a slow median is some other trouble
TAIL_FROM = 0.040            # a trip that waited out an off-channel visit
TAIL_SHARE = (0.04, 0.40)    # measured about 0.08 to 0.16; a link mostly over 40 ms is just slow
TAIL_COUNT = 3               # AWDL visits about 19 times in 10 s: one stray slow trip is not it
TAIL_MEDIAN_UPTO = 0.200     # off-channel visits last 50 to 100 ms; second-long stalls are not AWDL
FIRE_WINDOWS = 3
FIRE_OF = 4
CLEAR_WINDOWS = 3            # consecutive windows without the shape
GAP_SECONDS = 60.0           # judged windows further apart than this are not one sustained pattern
FORGET_SECONDS = 300.0       # no window to judge for this long: the hint no longer describes now

# Why a watch cleared, for the log only.
IDLE = "no input measured for five minutes"
NOT_WIFI = "route not on Wi-Fi with AWDL active"
STOPPED = "the pattern stopped"
CLOSED = "the link closed"


def figures(samples):
    """(count, median, 95th percentile, share at or over TAIL_FROM) of round trips in seconds."""
    ordered = sorted(samples)
    count = len(ordered)
    if not count:
        return 0, 0.0, 0.0, 0.0
    tail = sum(1 for sample in ordered if sample >= TAIL_FROM)
    return count, ordered[count // 2], ordered[math.ceil(count * 0.95) - 1], tail / count


def shaped(samples):
    """Whether one window's round trips have the AWDL shape."""
    count, median, _p95, share = figures(samples)
    if count < MIN_SAMPLES or median >= LOW_MEDIAN or not TAIL_SHARE[0] <= share <= TAIL_SHARE[1]:
        return False
    tail = sorted(sample for sample in samples if sample >= TAIL_FROM)
    return len(tail) >= TAIL_COUNT and tail[len(tail) // 2] <= TAIL_MEDIAN_UPTO


class Watch:
    """One link's watch. `window` is fed each window's round trips and returns "started",
    "cleared" or None; `reason` says why it last cleared."""

    def __init__(self):
        self.active = False
        self.reason = ""
        self.last = (0, 0.0, 0.0, 0.0)
        self._recent = collections.deque(maxlen=FIRE_OF)
        self._clean = 0
        self._judged_at = None

    @property
    def hits(self):
        return sum(self._recent)

    @property
    def judged(self):
        return len(self._recent)

    def reset(self):
        self.__init__()

    def window(self, now, samples, on_wifi_with_awdl):
        """`on_wifi_with_awdl()` is asked for a window with enough trips to judge, and while the
        hint shows, so a route moved to Ethernet clears it without input."""
        if len(samples) < MIN_SAMPLES:
            if not self.active:
                return None
            if self._judged_at is not None and now - self._judged_at >= FORGET_SECONDS:
                return self._clear(IDLE)
            if on_wifi_with_awdl() is not True:
                return self._clear(NOT_WIFI)
            return None
        if not self.active and self._judged_at is not None and now - self._judged_at > GAP_SECONDS:
            self._recent.clear()
        self._judged_at = now
        self.last = figures(samples)
        if on_wifi_with_awdl() is not True:
            self._recent.clear()
            self._clean = 0
            return self._clear(NOT_WIFI) if self.active else None
        hit = shaped(samples)
        self._recent.append(hit)
        if not self.active:
            if self.hits >= FIRE_WINDOWS:
                self.active, self._clean = True, 0
                return "started"
            return None
        self._clean = 0 if hit else self._clean + 1
        if self._clean >= CLEAR_WINDOWS:
            return self._clear(STOPPED)
        return None

    def _clear(self, reason):
        self.active, self.reason = False, reason
        self._recent.clear()
        self._clean = 0
        return "cleared"
