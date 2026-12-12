"""Receiver pointer lead, in already-scaled motion units.

Delivered input always lands at once. On steady travel the shown point runs ahead of it by
velocity x LEAD_SECONDS (at most LEAD_DISTANCE units) and is redrawn every frame between
reports, so a stroke advances per refresh instead of per report. What this hides is the
report interval, the network and the wait for the next refresh: replaying live input traces with
tools/cursor_live.py cut trail p95 from 21 to 7 units, with stop
overshoot of 2. A barrier repays the whole offset at once (flush). Relative input has no stop
message, so a stop costs at most one report interval of lead before it settles.
"""

import math


FRAME = 1 / 120
LEAD_SECONDS = .008
LEAD_DISTANCE = 24
WINDOW_SECONDS = .024
HOLD_SPACINGS = 1.0
SETTLE_SECONDS = .08
CATCHUP_SECONDS = .016
GAP_SECONDS = .03


class Motion:
    def __init__(self, *, prediction=True, lead=LEAD_SECONDS, window=WINDOW_SECONDS,
                 hold=HOLD_SPACINGS, settle=SETTLE_SECONDS):
        self.prediction = prediction
        self.lead, self.window, self.hold, self.settle = lead, window, hold, settle
        self.truth = self.output = (0, 0)
        self.history = []
        self.velocity = self.next_at = self.last_at = None
        self.spacing = .008
        self.glide = None

    @property
    def offset(self):
        return tuple(a-b for a, b in zip(self.output, self.truth))

    def _place(self, point):
        point = tuple(round(v) for v in point)
        delta = tuple(a-b for a, b in zip(point, self.output))
        self.output = point
        return delta

    def flush(self):
        correction = tuple(-v for v in self.offset)
        self.truth = self.output = (0, 0)
        self.history, self.velocity, self.next_at, self.last_at, self.glide = [], None, None, None, None
        self.spacing = .008
        return correction

    def _ahead(self, now):
        # An overdue report holds the lead where it is; it never extends past one spacing.
        reach = self.lead + min(max(0.0, now-self.last_at), self.hold*self.spacing)
        lead = tuple(v*reach for v in self.velocity)
        length = math.hypot(*lead)
        if length > LEAD_DISTANCE:
            lead = tuple(v*LEAD_DISTANCE/length for v in lead)
        # Truncation keeps a diagonal within the vector cap after quantisation.
        return tuple(a+math.trunc(b) for a, b in zip(self.truth, lead))

    def receive(self, dx, dy, now):
        self.truth = (self.truth[0]+dx, self.truth[1]+dy)
        gap = None if self.last_at is None else now-self.last_at
        if gap is None or gap > 2.5*self.spacing or gap < self.spacing/3:
            # A late report, or one bunched behind it, carries travel from a hole: velocity
            # starts again here, or the burst reads as speed and overshoots the stop (15 px live).
            self.history = []
        if gap is not None and gap < GAP_SECONDS:
            # Every report but a hole teaches the cadence, so 1000 Hz and 60 Hz senders, and a
            # fast stroke after a slow one, are learnt rather than rejected for ever.
            self.spacing = .8*self.spacing + .2*gap
        self.last_at, self.glide = now, None
        # Three reports at any cadence up to GAP_SECONDS fit the window.
        window = max(self.window, 2.5*self.spacing)
        self.history = [h for h in self.history if now-h[0] <= window+1e-9] + [(now, self.truth)]
        before, steady = self.output, False
        self.velocity = None
        if self.prediction and len(self.history) >= 3 and now-self.history[0][0] >= min(window/2, 2*self.spacing):
            first, span = self.history[0][1], now-self.history[0][0]
            velocity = tuple((a-b)/span for a, b in zip(self.truth, first))
            # Steady travel only: the newest report must agree with the window's direction,
            # and a slowing hand is believed at once: never lead faster than its newest rate.
            if dx*velocity[0]+dy*velocity[1] > 0:
                scale = min(1, math.hypot(dx, dy)/gap/math.hypot(*velocity))
                self.velocity = tuple(v*scale for v in velocity)
                steady = scale >= .5
        if self.velocity is None:
            self.next_at = None
            return self._place(self.truth)
        self.next_at = now+FRAME
        ahead = self._ahead(now)
        if steady:
            # Uneven reports on a steady stroke must not step the shown point back: keep it until
            # truth or the new lead passes it (bounded by the previous lead, so by the cap).
            # A real slowdown (newest rate under half) repays the lead at once, so stops stay tight.
            ahead = tuple(b if (a-b)*v < 0 else a for a, b, v in zip(ahead, before, self.velocity))
        return self._place(ahead)

    def tick(self, now):
        if self.next_at is None or now+1e-9 < self.next_at:
            return 0, 0
        if self.glide is None and now-self.last_at >= self.settle-1e-9:
            self.glide = (now, now+CATCHUP_SECONDS, self.output)
        if self.glide is not None:
            start, end, origin = self.glide
            fraction = min(1, max(0, (now-start)/(end-start)))
            delta = self._place(tuple(a+(b-a)*fraction for a, b in zip(origin, self.truth)))
            if now+1e-9 >= end:
                self.glide = self.next_at = self.velocity = None
                self.history = []
            else:
                self.next_at = min(end, now+FRAME)
            return delta
        delta = self._place(self._ahead(now))
        held = now-self.last_at >= self.hold*self.spacing
        self.next_at = self.last_at+self.settle if held else now+FRAME
        return delta
