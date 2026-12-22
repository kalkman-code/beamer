"""Fast event filtering for dedicated Windows/X11 Beam triggers.

Hook callbacks only update the bounded core gate and enqueue an immutable trace. Matching and the
result callback run on a worker so neither native hook thread performs recognition or networking.
"""

from __future__ import annotations

import queue
import logging
import os
import threading
import sys
from typing import Callable

from core.beam_gestures import (
    BeamCaptureGate,
    CaptureContext,
    CaptureResult,
    CaptureTrace,
    GateEvent,
    MODEL_VERSION,
)

LOGGER = logging.getLogger(__name__)


_ALLOWED_BUTTONS = {"middle", "back", "forward"}
def beam_gesture_capability(platform: str = sys.platform, environ: object = os.environ) -> tuple[bool, str]:
    """Report whether local global hold gestures are available on this display session."""
    if not platform.startswith("linux"):
        return True, ""
    values = environ if hasattr(environ, "get") else {}
    kind = str(values.get("XDG_SESSION_TYPE", "")).lower()
    if kind not in ("x11", "wayland"):
        kind = "x11" if values.get("DISPLAY") and not values.get("WAYLAND_DISPLAY") else "wayland"
    if kind == "wayland":
        return False, (
            'Wayland cannot start Beam by holding a mouse button anywhere. Use the action list, keyboard shortcut or another computer.'
        )
    return True, ""


def _read_trigger(value: str) -> tuple[str, str]:
    if not isinstance(value, str):
        raise ValueError("A Beam trigger must be a key or dedicated mouse button")
    kind, separator, name = value.partition(":")
    if not separator or not name or name != name.casefold():
        raise ValueError("A Beam trigger must use key:<name> or button:<name>")
    if kind == "button" and name in _ALLOWED_BUTTONS:
        return kind, name
    if (kind == "key" and name.startswith("f") and name[1:].isdigit()
            and name == f"f{int(name[1:])}" and 13 <= int(name[1:]) <= 24):
        return kind, name
    raise ValueError("Choose a spare F13–F24 key or middle/back/forward button")


def validate_trigger(value: str) -> str:
    _read_trigger(value)
    return value


class BeamCaptureController:
    """One-shot trigger and path gate; disabled until the caller explicitly enables it."""

    def __init__(
        self,
        trigger: str,
        *,
        context: Callable[[], CaptureContext | None],
        held_inputs: Callable[[], object] = lambda: (),
        on_result: Callable[[CaptureResult], None] | None = None,
        on_feedback: Callable[[CaptureResult], None] | None = None,
        on_armed: Callable[[], None] | None = None,
        input_epoch: Callable[[], int | None] = lambda: None,
        enabled: bool = False,
        gate: BeamCaptureGate | None = None,
    ) -> None:
        self.trigger_kind, self.trigger_name = _read_trigger(trigger)
        self.trigger_id = f"{self.trigger_kind}:{self.trigger_name}"
        self._context = context
        self._held_inputs = held_inputs
        self._on_result = on_result
        self._on_feedback = on_feedback
        self._on_armed = on_armed
        self._input_epoch = input_epoch
        self.gate = gate or BeamCaptureGate(enabled=False)
        self.gate.enabled = False
        self._lock = threading.RLock()
        self._trigger_swallowed = False
        self._anchor: tuple[float, float] | None = None
        self._position = (0.0, 0.0)
        self._results: queue.Queue[tuple[CaptureTrace, int | None] | CaptureResult | None] = queue.Queue(maxsize=4)
        self._worker: threading.Thread | None = None
        self._closed = False
        self.enabled = enabled

    @property
    def enabled(self) -> bool:
        return self.gate.enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        with self._lock:
            if value and self._closed:
                raise RuntimeError("Beam capture is closed")
            if value and self._worker is None:
                worker = threading.Thread(target=self._recognise, name="Beamer-beam-recogniser", daemon=True)
                worker.start()
                self._worker = worker
            if not value:
                self.cancel("disabled")
            self.gate.enabled = bool(value)

    @property
    def active(self) -> bool:
        return self.gate.is_active

    @property
    def blocking(self) -> bool:
        return self.gate.is_active or self._trigger_swallowed

    @property
    def deadline(self) -> float | None:
        return self.gate.deadline

    @property
    def anchor(self) -> tuple[float, float] | None:
        return self._anchor

    def key_event(self, name: str, down: bool, *, injected: bool = False) -> bool:
        """Handle a hook/XInput key event; True means suppress it from ordinary input."""
        if injected:
            return False
        name = name.casefold() if isinstance(name, str) else ""
        if self.trigger_kind == "key" and name == self.trigger_name:
            if not self.enabled and down:
                return False
            return self._trigger_event(down)
        if not self.enabled:
            return False
        with self._lock:
            if not self.gate.is_active:
                return False
            self.cancel("escape" if down and name in ("esc", "escape") else "second_input")
            return False

    def button_event(self, name: str, down: bool, *, injected: bool = False) -> bool:
        """Handle a hook/XInput button event; True means suppress it from ordinary input."""
        if injected:
            return False
        if self.trigger_kind == "button" and name == self.trigger_name:
            if not self.enabled and down:
                return False
            return self._trigger_event(down)
        if not self.enabled:
            return False
        with self._lock:
            if not self.gate.is_active:
                return False
            self.cancel("second_input")
            return False

    def motion(self, dx: float, dy: float, *, injected: bool = False) -> bool:
        """Feed relative hardware counts and suppress pointer motion only during a capture."""
        if injected:
            return False
        with self._lock:
            if not self.gate.is_active:
                return self._trigger_swallowed
            self._position = (self._position[0] + dx, self._position[1] + dy)
            self.gate.pointer(self._position, injected=injected)
            return True

    def cancel(self, reason: str) -> None:
        with self._lock:
            context = self.gate.context
            event = self.gate.cancel(reason)
            if event == GateEvent.CANCELLED:
                self._feedback(CaptureResult(event, context=context, reason=reason))

    def _feedback(self, result):
        if (self._on_feedback is None and self._on_armed is None) or self._worker is None or self._closed:
            return
        try:
            self._results.put_nowait(result)
        except queue.Full:
            # Feedback must never stall a native hook or action cancellation.
            pass

    def context_changed(self, context: CaptureContext) -> None:
        with self._lock:
            frozen = self.gate.context
            event = self.gate.context_changed(context)
            if event == GateEvent.CANCELLED:
                self._feedback(CaptureResult(event, context=frozen, reason='context_change'))

    def refresh_route(self) -> bool:
        """Cancel if the destination, route generation, or menu revision changed.

        Call at trigger release, not for every native movement callback: the provider may read
        link and menu state, and native hooks must stay bounded and local.
        """
        with self._lock:
            frozen = self.gate._context
            if not self.gate.is_active or frozen is None:
                return self._trigger_swallowed
            current = self._context()
            same_route = current is not None and (
                current.source_id == frozen.source_id
                and current.destination_id == frozen.destination_id
                and current.route_generation == frozen.route_generation
                and current.menu_revision == frozen.menu_revision
            )
            if not same_route:
                self.cancel("context_change")
                return False
            return True

    def expire(self, *, now: float | None = None) -> CaptureResult:
        with self._lock:
            result = self.gate.expire(now=now)
            if result.event == GateEvent.CANCELLED:
                self._feedback(result)
            return result

    def _trigger_event(self, down: bool) -> bool:
        with self._lock:
            if down:
                if self._trigger_swallowed:
                    return True
                context = self._context()
                if context is None:
                    return False
                result = self.gate.trigger_down(
                    context,
                    held_inputs=self._held_inputs(),
                    trigger_id=self.trigger_id,
                )
                if result == GateEvent.ARMED:
                    self._trigger_swallowed = True
                    self._anchor = context.anchor
                    self._position = (0.0, 0.0)
                    self._feedback(CaptureResult(result, context=context))
                    return True
                return False
            if not self._trigger_swallowed:
                self.gate.trigger_up_deferred(trigger_id=self.trigger_id)
                return False
            self._trigger_swallowed = False
            if self.gate.is_active and not self.refresh_route():
                self.gate.trigger_up_deferred(trigger_id=self.trigger_id)
                self._anchor = None
                return True
            trace = self.gate.trigger_up_deferred(trigger_id=self.trigger_id)
            self._anchor = None
            if trace is not None:
                try:
                    self._results.put_nowait((trace, self._input_epoch()))
                except queue.Full:
                    pass
            return True

    def _recognise(self) -> None:
        while True:
            trace = self._results.get()
            if trace is None:
                return
            # Read the gate rather than the queued result: a full queue can drop the armed
            # result, but the entries filling it still bring the worker through here.
            if self._on_armed is not None and self.gate.is_active:
                try:
                    self._on_armed()
                except Exception:
                    LOGGER.exception("Beam armed callback failed")
            if isinstance(trace, CaptureResult):
                result = trace
                callback = self._on_feedback
            else:
                trace, epoch = trace
                recognition = self.gate.recogniser.recognise(trace.points, model=MODEL_VERSION)
                event = GateEvent.RECOGNISED if recognition.shape is not None else GateEvent.NO_MATCH
                result = CaptureResult(event, recognition.shape, trace.context,
                                       reason=recognition.reason, recognition=recognition, intervention_epoch=epoch)
                callback = self._on_result
            if callback is not None:
                try:
                    callback(result)
                except Exception:
                    LOGGER.exception("Beam recognition result callback failed")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self.enabled = False
            self._closed = True
            worker = self._worker
            if worker is None:
                return
            try:
                self._results.put_nowait(None)
            except queue.Full:
                try:
                    self._results.get_nowait()
                except queue.Empty:
                    pass
                self._results.put_nowait(None)
        if worker is not threading.current_thread():
            worker.join(timeout=1.0)
