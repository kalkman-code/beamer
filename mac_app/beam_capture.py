"""Mac-specific event policy for the shared, GUI-free Beam capture gate."""

from dataclasses import dataclass
from enum import Enum
import threading
from typing import Iterable

from core.beam_gestures import BeamCaptureGate, CaptureResult, GateEvent


ESCAPE_KEYCODE = 0x35
_MODIFIER_KEYCODES = frozenset({0x36, 0x37, 0x38, 0x3A, 0x3B, 0x3C, 0x3D, 0x3E})
_RESERVED_KEYCODES = _MODIFIER_KEYCODES | frozenset({ESCAPE_KEYCODE, 0x24, 0x30, 0x31, 0x33, 0x35, 0x4C})


class CaptureDisposition(str, Enum):
    PASS = "pass"
    CONSUME = "consume"


@dataclass(frozen=True)
class BeamInputEvent:
    kind: str
    identifier: int | str | None = None
    down: bool | None = None
    point: tuple[float, float] | None = None
    repeat: bool = False
    injected: bool = False


@dataclass(frozen=True)
class BeamInputResult:
    disposition: CaptureDisposition
    capture: CaptureResult | None = None
    release_pending: bool = False


class BeamMacCapture:
    """Filter a dedicated physical trigger before crossing or ordinary input routing."""

    def __init__(self, *, clock):
        self.clock = clock
        self.gate = BeamCaptureGate(enabled=False, clock=clock)
        self.trigger_kind = None
        self.trigger_id = None
        self._held = set()
        self._suppressed_until_up = set()
        self._suppressed_triggers = set()
        self._release_pending = False
        self._lock = threading.RLock()

    @property
    def enabled(self):
        return self.gate.enabled and self.trigger_kind is not None

    @property
    def held_inputs(self):
        return frozenset(self._held)

    @property
    def context(self):
        return self.gate.context

    def should_filter(self, event):
        token = f"{event.kind}:{event.identifier}"
        return (self.enabled or token in self._held or token in self._suppressed_triggers
                or token in self._suppressed_until_up)

    def configure(self, kind, identifier, *, enabled, switch_keycode=None):
        if kind not in ("button", "key"):
            raise ValueError("Beam trigger must be a button or key")
        if type(identifier) is not int:
            raise ValueError("Beam trigger identifier must be an integer")
        if kind == "button" and identifier < 3:
            raise ValueError("Beam requires a dedicated button beyond left, right and middle")
        if kind == "key":
            if not 0 <= identifier <= 127 or identifier in _RESERVED_KEYCODES:
                raise ValueError("Beam key is reserved or outside the macOS keycode range")
            if switch_keycode is not None and identifier == switch_keycode:
                raise ValueError("Beam key conflicts with Beamer's switch key")
        with self._lock:
            self.cancel("disabled")
            self.trigger_kind = kind
            self.trigger_id = identifier
            self.gate.enabled = bool(enabled)

    def handle(self, event, *, context, held_inputs: Iterable[str], now=None, dragging=False,
               defer_completion=False, allow_start=True):
        with self._lock:
            return self._handle(event, context=context, held_inputs=held_inputs, now=now,
                                dragging=dragging, defer_completion=defer_completion,
                                allow_start=allow_start)

    def _handle(self, event, *, context, held_inputs, now, dragging, defer_completion, allow_start):
        if event.injected:
            return BeamInputResult(CaptureDisposition.PASS)
        token = f"{event.kind}:{event.identifier}"
        if token in self._suppressed_triggers:
            if event.down is False:
                self._suppressed_triggers.discard(token)
                self._held.discard(token)
                self.gate.trigger_up(trigger_id=token, now=now)
            return BeamInputResult(CaptureDisposition.CONSUME)
        if event.kind in ("key", "button") and event.down is False and token in self._suppressed_until_up:
            self._suppressed_until_up.discard(token)
            self._held.discard(token)
            return BeamInputResult(CaptureDisposition.CONSUME)
        if not self.enabled:
            if event.kind in ("key", "button") and event.down is False:
                self._held.discard(token)
            return BeamInputResult(CaptureDisposition.PASS)

        matching_trigger = event.kind == self.trigger_kind and event.identifier == self.trigger_id
        if self.gate.is_active:
            if self._release_pending:
                return BeamInputResult(CaptureDisposition.CONSUME)
            if matching_trigger and event.down is False:
                self._held.discard(token)
                if defer_completion:
                    self._release_pending = True
                    return BeamInputResult(CaptureDisposition.CONSUME, release_pending=True)
                return BeamInputResult(CaptureDisposition.CONSUME, self.gate.trigger_up(
                    trigger_id=self._trigger_token(), now=now))
            if event.kind == "escape" and event.down is True:
                return self._cancel_and_pass("escape")
            if event.kind in ("move", "drag"):
                if dragging or event.kind == "drag":
                    return self._cancel_and_consume("drag")
                capture = self.gate.pointer(event.point, now=now)
                if capture == GateEvent.CANCELLED:
                    self._suppressed_triggers.add(self._trigger_token())
                return BeamInputResult(CaptureDisposition.CONSUME, CaptureResult(capture))
            if matching_trigger:
                return BeamInputResult(CaptureDisposition.CONSUME)
            if event.kind in ("key", "button", "scroll", "escape", "other") and event.down is not False:
                if event.kind in ("key", "button") and event.down is True:
                    self._suppressed_until_up.add(token)
                return self._cancel_and_consume("second_input")
            return BeamInputResult(CaptureDisposition.CONSUME)

        if event.kind in ("key", "button") and event.down is not None:
            token = f"{event.kind}:{event.identifier}"
            if event.down:
                self._held.add(token)
            else:
                self._held.discard(token)

        if not matching_trigger or event.down is not True:
            return BeamInputResult(CaptureDisposition.PASS)
        if not allow_start:
            return BeamInputResult(CaptureDisposition.PASS)
        if dragging:
            return BeamInputResult(CaptureDisposition.PASS)
        held = set(held_inputs) | (self._held - {self._trigger_token()})
        result = self.gate.trigger_down(
            context,
            held_inputs=held,
            injected=event.injected,
            trigger_id=self._trigger_token(),
            now=now,
        )
        if result != GateEvent.ARMED:
            self._suppressed_triggers.add(self._trigger_token())
        return BeamInputResult(CaptureDisposition.CONSUME, CaptureResult(result))

    def finish(self, *, now=None):
        with self._lock:
            if not self._release_pending:
                return CaptureResult(GateEvent.IGNORED)
            self._release_pending = False
            return self.gate.trigger_up(trigger_id=self._trigger_token(), now=now)

    def expire(self, *, now=None):
        with self._lock:
            result = self.gate.expire(now=now)
            if result.event == GateEvent.CANCELLED:
                if not self._release_pending:
                    self._suppressed_triggers.add(self._trigger_token())
                self._release_pending = False
            return result

    def neutral(self, point, *, away_from_edge, now=None):
        with self._lock:
            return self.gate.neutral(point, away_from_edge=away_from_edge,
                                     held_inputs=self._held, now=now)

    def complete_rearm(self, *, now=None):
        with self._lock:
            return self.gate.complete_rearm(now=now)

    def context_changed(self, context):
        with self._lock:
            release_pending = self._release_pending
            result = self.gate.context_changed(context)
            if result == GateEvent.CANCELLED:
                if not release_pending:
                    self._suppressed_triggers.add(self._trigger_token())
                self._release_pending = False
            return result

    def cancel(self, reason):
        with self._lock:
            if self.gate.is_active and not self._release_pending:
                self._suppressed_triggers.add(self._trigger_token())
            self._release_pending = False
            return self.gate.cancel(reason)

    def _trigger_token(self):
        return f"{self.trigger_kind}:{self.trigger_id}"

    def _cancel_and_pass(self, reason):
        self._suppressed_triggers.add(self._trigger_token())
        return BeamInputResult(CaptureDisposition.PASS, CaptureResult(self.gate.cancel(reason), reason=reason))

    def _cancel_and_consume(self, reason):
        self._suppressed_triggers.add(self._trigger_token())
        return BeamInputResult(CaptureDisposition.CONSUME, CaptureResult(self.gate.cancel(reason), reason=reason))
