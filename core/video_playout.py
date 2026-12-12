"""Headless video worker policy. The owner schedules ticks at least every 50 ms.

Native decode/flush/presentation run elsewhere. A ticket is permission to attempt
one decode, not permission to display; finish_decode must fence every completion.
Remote capture timestamps are opaque and never compared with this local clock.
"""

from dataclasses import dataclass
import time

from core import video_contract as v
from core.video_wire import ASSEMBLY_SECONDS, EncodedFrame, _locked


@dataclass(frozen=True)
class DecodeTicket:
    frame: EncodedFrame
    generation: int
    deadline: float


class VideoReceiver:
    def __init__(self, channel, budget, *, clock=time.monotonic):
        self._lock = channel._lock
        self.channel, self.budget, self.clock = channel, budget, clock
        self._binding = channel.binding
        self.stream = self._binding['stream']
        self._last = None
        self._active = None
        self._closed = False
        self.generation = 0
        self.needs_keyframe = True
        self._losses = channel.assembly_losses
        self._feedback_at = -float('inf')
        self._serial = self._received = self._lost = 0
        self._delay_ms = 0
        budget.add(self.stream, self._binding['source'], self._binding['destination'], self._binding['profile'])
        try:
            channel.attach_worker(self._close, sending=False)
        except ValueError:
            budget.remove(self.stream)
            raise

    def _reset(self):
        self.generation += 1
        self._last = None
        self.needs_keyframe = True

    @_locked
    def _close(self):
        self._closed = True
        self._active = None
        self._reset()
        self.budget.remove(self.stream)

    @_locked
    def tick(self):
        if self._closed:
            return
        try:
            self.channel.expire()
        except ValueError:
            self._close()
            return
        losses = self.channel.assembly_losses
        if losses != self._losses:
            self._lost = min(1000, self._lost + losses - self._losses)
            self._losses = losses
            self._reset()
        if self._active is not None and self.clock() >= self._active.deadline:
            # Keep the worker slot occupied until the native completion returns.
            # A timeout cannot cancel a driver or justify starting another worker.
            if self._active.generation == self.generation:
                self._lost = min(1000, self._lost + 1)
                self._delay_ms = min(1000, round((self.clock() - self._active.frame.arrived_at) * 1000))
                self._reset()

    @_locked
    def open(self, packet, address):
        self.tick()
        if self._closed:
            return
        try:
            self.channel.open(packet, address, ordered=True,
                              admit=lambda payload, wire, now: self.budget.receive(self.stream, payload, wire, now))
        except ValueError:
            # Forgery/replay is rejected by the channel; it cannot force a reset
            # of an otherwise usable reference chain.
            self.tick()
            return False
        self.tick()
        return True

    @_locked
    def begin_decode(self):
        self.tick()
        if self._closed or self._active is not None:
            return None
        try:
            frame = self.channel.pop_frame(None if self._last is None else self._last + 1)
        except ValueError:
            self._close()
            return None
        if frame is None:
            return None
        now = self.clock()
        deadline = frame.arrived_at + ASSEMBLY_SECONDS
        if now + .03 >= deadline:
            self._lost = min(1000, self._lost + 1)
            self._reset()
            return None
        if frame.keyframe:
            self.generation += 1
        self._active = DecodeTicket(frame, self.generation, deadline)
        return self._active

    @_locked
    def finish_decode(self, ticket, *, success=True):
        self.tick()
        if ticket is not self._active or ticket is None:
            return False
        self._active = None
        if (self._closed or not success or ticket.generation != self.generation
                or self.clock() >= ticket.deadline):
            if ticket.generation == self.generation:
                self._lost = min(1000, self._lost + 1)
            self._reset()
            return False
        self._last = ticket.frame.frame
        self.needs_keyframe = False
        self._received = min(1000, self._received + 1)
        self._delay_ms = min(1000, max(0, round((self.clock() - ticket.frame.arrived_at) * 1000)))
        return True

    @_locked
    def feedback(self):
        self.tick()
        now = self.clock()
        if self._closed or now - self._feedback_at < .25:
            return None
        self._feedback_at = now
        self._serial += 1
        lost = min(self._lost, 1000 - self._received)
        result = dict({k: self._binding[k] for k in v.COMMON - {'type'}},
                      type='video_feedback', serial=self._serial,
                      received=self._received, lost=lost, delay_ms=self._delay_ms,
                      keyframe=self.needs_keyframe)
        self._received = self._lost = 0
        return v.validate(result)
