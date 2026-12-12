"""Pure Beam unistroke matching and bounded capture gating.

This module has no GUI, input-hook, network, persistence, or action-execution
dependencies. Callers own platform event capture and consume the returned
recognition result only after checking its frozen context.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
import time
from typing import Callable, Iterable, Sequence


MODEL_COMPATIBILITY = "ios-unistroke-v1"
MODEL_VERSION = "beam-unistroke-v1"
DEFAULT_AMBIGUITY_MARGIN = 0.02
POINT_COUNT = 64
MINIMUM_POINTS = 6
MINIMUM_PATH_LENGTH = 40.0
REJECTION_THRESHOLD = 0.36
MAXIMUM_POINTS = 1024
MAXIMUM_COORDINATE = 10_000_000.0
CAPTURE_TIMEOUT_SECONDS = 6.0
COALESCE_DISTANCE = 1.5
REARM_QUIET_SECONDS = 0.150
REARM_STABLE_DISTANCE = 2.0

SHAPE_TEMPLATES: tuple[tuple[str, tuple[tuple[float, float], ...]], ...] = (
    ("circle", ((50, 4), (72, 9), (91, 28), (96, 50), (89, 74), (70, 91), (47, 96), (25, 88), (9, 68), (5, 45), (13, 22), (32, 7), (50, 4))),
    ("tick", ((5, 52), (17, 65), (28, 77), (43, 61), (61, 40), (80, 19), (96, 4))),
    ("z", ((6, 12), (32, 10), (62, 11), (94, 10), (74, 32), (54, 54), (31, 78), (8, 96), (39, 94), (68, 95), (96, 94))),
    ("m", ((5, 93), (7, 58), (8, 12), (29, 38), (50, 63), (70, 37), (92, 10), (94, 54), (96, 93))),
    ("w", ((5, 8), (16, 48), (27, 91), (43, 66), (51, 53), (61, 69), (75, 92), (86, 48), (96, 8))),
    ("s", ((93, 12), (74, 5), (51, 8), (29, 18), (18, 33), (26, 45), (49, 52), (73, 60), (86, 73), (78, 88), (56, 96), (31, 92), (9, 84))),
    ("arrowRight", ((8, 50), (28, 49), (50, 51), (72, 50), (94, 50), (77, 31), (94, 50), (76, 69), (94, 50))),
    ("arrowLeft", ((92, 50), (72, 51), (50, 49), (28, 50), (6, 50), (23, 69), (6, 50), (24, 31), (6, 50))),
    ("arrowDown", ((50, 6), (51, 28), (49, 50), (50, 72), (50, 94), (31, 77), (50, 94), (69, 76), (50, 94))),
    ("arrowUp", ((50, 94), (49, 72), (51, 50), (50, 28), (50, 6), (69, 23), (50, 6), (31, 24), (50, 6))),
)


@dataclass(frozen=True)
class RecognitionResult:
    shape: str | None
    model: str
    best_score: float | None = None
    runner_up_score: float | None = None
    reason: str | None = None


class UnistrokeRecogniser:
    """The iOS 64-point matcher, with an opt-in versioned ambiguity margin."""

    def __init__(self, ambiguity_margin: float = DEFAULT_AMBIGUITY_MARGIN):
        if not math.isfinite(ambiguity_margin) or ambiguity_margin < 0:
            raise ValueError("ambiguity_margin must be finite and non-negative")
        self.ambiguity_margin = float(ambiguity_margin)
        templates = []
        for shape, raw_points in SHAPE_TEMPLATES:
            points = _resample(raw_points, POINT_COUNT)
            angle = _indicative_angle(points)
            templates.append((shape, _normalise(points, angle), angle))
        self._templates = tuple(templates)

    def recognise(self, points: object, model: str = MODEL_VERSION) -> RecognitionResult:
        if model not in (MODEL_COMPATIBILITY, MODEL_VERSION):
            return RecognitionResult(None, str(model), reason="unsupported_model")
        sampled_input = _validated_points(points)
        if sampled_input is None:
            return RecognitionResult(None, model, reason="invalid_points")
        if len(sampled_input) < MINIMUM_POINTS:
            return RecognitionResult(None, model, reason="too_few_points")
        if _path_length(sampled_input) < MINIMUM_PATH_LENGTH:
            return RecognitionResult(None, model, reason="tiny")
        sampled = _resample(sampled_input, POINT_COUNT)
        angle = _indicative_angle(sampled)
        normalised = _normalise(sampled, angle)
        scored: list[tuple[str, float]] = []
        for shape, template_points, template_angle in self._templates:
            score = _path_distance(normalised, template_points)
            if shape.startswith("arrow"):
                angle_delta = abs(_normalise_angle(angle - template_angle))
                score += angle_delta * 0.42
            scored.append((shape, score))
        scored.sort(key=lambda item: item[1])
        if not scored:
            return RecognitionResult(None, model, reason="no_templates")
        shape, best = scored[0]
        runner_up = scored[1][1] if len(scored) > 1 else None
        if best > REJECTION_THRESHOLD:
            return RecognitionResult(None, model, best, runner_up, "distance")
        if model == MODEL_VERSION and runner_up is not None and runner_up - best < self.ambiguity_margin:
            return RecognitionResult(None, model, best, runner_up, "ambiguous")
        return RecognitionResult(shape, model, best, runner_up)


class GateEvent(str, Enum):
    IGNORED = "ignored"
    ARMED = "armed"
    READY = "ready"
    RECOGNISED = "recognised"
    NO_MATCH = "no_match"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class CaptureContext:
    source_id: str
    destination_id: str
    route_generation: int
    menu_revision: int
    anchor: tuple[float, float]


@dataclass(frozen=True)
class CaptureResult:
    event: GateEvent
    shape: str | None = None
    context: CaptureContext | None = None
    reason: str | None = None
    recognition: RecognitionResult | None = None
    intervention_epoch: int | None = None


@dataclass(frozen=True)
class CaptureTrace:
    context: CaptureContext
    points: tuple[tuple[float, float], ...]


class BeamCaptureGate:
    """Deterministic one-shot gate; it never performs the accepted action."""

    _CANCELLATIONS = {
        "route_change", "menu_change", "disconnect", "sleep", "permission_loss",
        "escape", "second_input", "modal", "drag", "disabled", "context_change",
        "second_tap", "timeout", "overflow", "invalid_input", "trigger_release",
    }

    def __init__(
        self,
        enabled: bool = False,
        recogniser: UnistrokeRecogniser | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._enabled = bool(enabled)
        self.recogniser = recogniser or UnistrokeRecogniser()
        self.clock = clock
        self._active = False
        self._latched = False
        self._context: CaptureContext | None = None
        self._trigger_id: str | None = None
        self._held_triggers: set[str] = set()
        self._started_at = 0.0
        self._last_time = 0.0
        self._points: list[tuple[float, float]] = []
        self._needs_rearm = False
        self._neutral_since: float | None = None
        self._neutral_last_time: float | None = None
        self._neutral_point: tuple[float, float] | None = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = bool(value)
        if not self._enabled and self._active:
            self.cancel("disabled")

    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def needs_rearm(self) -> bool:
        return self._needs_rearm

    @property
    def context(self) -> CaptureContext | None:
        """The immutable context captured at trigger-down, for platform filtering."""
        return self._context

    @property
    def deadline(self) -> float | None:
        """Capture deadline for an adapter's single-shot timer; no polling is needed."""
        return self._started_at + CAPTURE_TIMEOUT_SECONDS if self._active else None

    @property
    def rearm_deadline(self) -> float | None:
        """One-shot deadline; adapters reschedule it after motion and call complete_rearm."""
        if self._needs_rearm and not self._active and not self._held_triggers and self._neutral_since is not None:
            return self._neutral_since + REARM_QUIET_SECONDS
        return None

    def trigger_down(
        self,
        context: CaptureContext,
        *,
        held_inputs: Iterable[str] = (),
        near_edge: bool = False,
        injected: bool = False,
        trigger_id: str = "trigger",
        now: float | None = None,
    ) -> GateEvent:
        if injected or not self._enabled:
            return GateEvent.IGNORED
        if not isinstance(trigger_id, str) or not trigger_id:
            return GateEvent.CANCELLED
        if trigger_id in self._held_triggers:
            return GateEvent.IGNORED
        self._held_triggers.add(trigger_id)
        if self._active:
            self.cancel("second_input")
            return GateEvent.CANCELLED
        if self._needs_rearm:
            return GateEvent.IGNORED
        # Near-edge starts are valid; edge clearance applies to rearming after capture.
        if tuple(held_inputs):
            return GateEvent.CANCELLED
        return self._begin(context, latched=False, trigger_id=trigger_id, now=now)

    def latch(
        self,
        context: CaptureContext,
        *,
        held_inputs: Iterable[str] = (),
        near_edge: bool = False,
        injected: bool = False,
        now: float | None = None,
    ) -> GateEvent:
        if injected or not self._enabled:
            return GateEvent.IGNORED
        if self._active:
            return self.cancel("second_tap")
        if self._needs_rearm:
            return GateEvent.IGNORED
        if tuple(held_inputs):
            return GateEvent.CANCELLED
        return self._begin(context, latched=True, trigger_id=None, now=now)

    def _begin(self, context: CaptureContext, *, latched: bool, trigger_id: str | None, now: float | None) -> GateEvent:
        timestamp = self._timestamp(now)
        if timestamp is None or not _valid_context(context):
            self._needs_rearm = True
            return GateEvent.CANCELLED
        context = _snapshot_context(context)
        self._active = True
        self._latched = latched
        self._context = context
        self._trigger_id = trigger_id
        self._started_at = self._last_time = timestamp
        self._points = []
        return GateEvent.ARMED

    def pointer(
        self,
        point: object,
        *,
        injected: bool = False,
        now: float | None = None,
    ) -> GateEvent:
        if injected or not self._active:
            return GateEvent.IGNORED
        timestamp = self._timestamp(now)
        parsed = _one_point(point)
        if timestamp is None or parsed is None or timestamp < self._last_time:
            return self.cancel("invalid_input")
        if timestamp >= self._started_at + CAPTURE_TIMEOUT_SECONDS:
            return self.cancel("timeout")
        if self._points and _distance(self._points[-1], parsed) < COALESCE_DISTANCE:
            self._last_time = timestamp
            return GateEvent.IGNORED
        if len(self._points) >= MAXIMUM_POINTS:
            return self.cancel("overflow")
        self._points.append(parsed)
        self._last_time = timestamp
        return GateEvent.ARMED

    def trigger_up(
        self,
        *,
        trigger_id: str = "trigger",
        now: float | None = None,
        injected: bool = False,
    ) -> CaptureResult:
        if injected:
            return CaptureResult(GateEvent.IGNORED)
        self._held_triggers.discard(trigger_id)
        if not self._active or self._latched or trigger_id != self._trigger_id:
            return CaptureResult(GateEvent.IGNORED)
        return self._complete(now)

    def trigger_up_deferred(
        self,
        *,
        trigger_id: str = "trigger",
        now: float | None = None,
        injected: bool = False,
    ) -> CaptureTrace | None:
        """Finish a hold capture and snapshot its trace without matching in the input callback."""
        if injected:
            return None
        self._held_triggers.discard(trigger_id)
        if not self._active or self._latched or trigger_id != self._trigger_id:
            return None
        timestamp = self._timestamp(now)
        if timestamp is None or timestamp < self._last_time:
            self.cancel("invalid_input")
            return None
        if timestamp >= self._started_at + CAPTURE_TIMEOUT_SECONDS:
            self.cancel("timeout")
            return None
        context = self._context
        points = tuple(self._points)
        self._finish()
        return CaptureTrace(context, points) if context is not None else None

    def complete_latched(self, *, now: float | None = None) -> CaptureResult:
        if not self._active or not self._latched:
            return CaptureResult(GateEvent.IGNORED)
        return self._complete(now)

    def _complete(self, now: float | None) -> CaptureResult:
        timestamp = self._timestamp(now)
        if timestamp is None or timestamp < self._last_time:
            cancelled = self.cancel("invalid_input")
            return CaptureResult(cancelled, reason="invalid_input")
        if timestamp >= self._started_at + CAPTURE_TIMEOUT_SECONDS:
            self.cancel("timeout")
            return CaptureResult(GateEvent.CANCELLED, reason="timeout")
        context = self._context
        points = tuple(self._points)
        self._finish()
        recognition = self.recogniser.recognise(points, model=MODEL_VERSION)
        if recognition.shape is None:
            return CaptureResult(GateEvent.NO_MATCH, context=context, reason=recognition.reason, recognition=recognition)
        return CaptureResult(GateEvent.RECOGNISED, recognition.shape, context, recognition=recognition)

    def expire(self, *, now: float | None = None) -> CaptureResult:
        """Expire a capture from its adapter-owned one-shot deadline timer."""
        if not self._active:
            return CaptureResult(GateEvent.IGNORED)
        timestamp = self._timestamp(now)
        if timestamp is None or timestamp < self._last_time:
            self.cancel("invalid_input")
            return CaptureResult(GateEvent.CANCELLED, reason="invalid_input")
        if timestamp < self._started_at + CAPTURE_TIMEOUT_SECONDS:
            return CaptureResult(GateEvent.IGNORED)
        self.cancel("timeout")
        return CaptureResult(GateEvent.CANCELLED, reason="timeout")

    def cancel(self, reason: str) -> GateEvent:
        if not self._active:
            return GateEvent.IGNORED
        if reason not in self._CANCELLATIONS:
            reason = "invalid_input"
        self._finish()
        return GateEvent.CANCELLED

    def context_changed(self, context: CaptureContext) -> GateEvent:
        if self._active:
            if not _valid_context(context) or _snapshot_context(context) != self._context:
                return self.cancel("context_change")
        return GateEvent.IGNORED

    def neutral(
        self,
        point: object,
        *,
        away_from_edge: bool,
        held_inputs: Iterable[str] = (),
        now: float | None = None,
    ) -> GateEvent:
        if not self._needs_rearm or self._active:
            return GateEvent.IGNORED
        timestamp = self._timestamp(now)
        parsed = _one_point(point)
        if timestamp is None or parsed is None or tuple(held_inputs) or self._held_triggers or not away_from_edge:
            self._neutral_since = None
            self._neutral_last_time = None
            self._neutral_point = None
            return GateEvent.IGNORED
        if self._neutral_last_time is not None and timestamp < self._neutral_last_time:
            self._neutral_since = None
            self._neutral_last_time = None
            self._neutral_point = None
            return GateEvent.IGNORED
        if self._neutral_since is None or self._neutral_point is None:
            self._neutral_since = timestamp
            self._neutral_last_time = timestamp
            self._neutral_point = parsed
            return GateEvent.IGNORED
        if timestamp >= self._neutral_since + REARM_QUIET_SECONDS:
            return self._complete_rearm()
        self._neutral_last_time = timestamp
        if _distance(parsed, self._neutral_point) > REARM_STABLE_DISTANCE:
            self._neutral_since = timestamp
            self._neutral_point = parsed
            return GateEvent.IGNORED
        return GateEvent.IGNORED

    def complete_rearm(self, *, now: float | None = None) -> GateEvent:
        """Complete the adapter-scheduled one-shot quiet timer without polling."""
        if not self._needs_rearm or self._active:
            return GateEvent.IGNORED
        timestamp = self._timestamp(now)
        if timestamp is None or self._held_triggers:
            self._neutral_since = None
            self._neutral_last_time = None
            self._neutral_point = None
            return GateEvent.IGNORED
        if self._neutral_last_time is not None and timestamp < self._neutral_last_time:
            self._neutral_since = None
            self._neutral_last_time = None
            self._neutral_point = None
            return GateEvent.IGNORED
        if self.rearm_deadline is None or timestamp < self.rearm_deadline:
            return GateEvent.IGNORED
        return self._complete_rearm()

    def _complete_rearm(self) -> GateEvent:
        self._needs_rearm = False
        self._neutral_since = None
        self._neutral_last_time = None
        self._neutral_point = None
        return GateEvent.READY

    def _finish(self) -> None:
        self._active = False
        self._latched = False
        self._context = None
        self._trigger_id = None
        self._points = []
        self._needs_rearm = True
        self._neutral_since = None
        self._neutral_last_time = None
        self._neutral_point = None

    def _timestamp(self, supplied: float | None) -> float | None:
        value = self.clock() if supplied is None else supplied
        number = _finite_float(value)
        if number is None or number < 0 or not math.isfinite(number + CAPTURE_TIMEOUT_SECONDS):
            return None
        if number + CAPTURE_TIMEOUT_SECONDS == number:
            return None
        return number


def _validated_points(value: object) -> tuple[tuple[float, float], ...] | None:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) > MAXIMUM_POINTS:
        return None
    result: list[tuple[float, float]] = []
    for point in value:
        parsed = _one_point(point)
        if parsed is None:
            return None
        result.append(parsed)
    return tuple(result)


def _one_point(point: object) -> tuple[float, float] | None:
    if isinstance(point, (str, bytes)) or not isinstance(point, Sequence) or len(point) != 2:
        return None
    coordinates: list[float] = []
    for coordinate in point:
        number = _finite_float(coordinate)
        if number is None or abs(number) > MAXIMUM_COORDINATE:
            return None
        coordinates.append(number)
    return coordinates[0], coordinates[1]


def _finite_float(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _path_length(points: Sequence[tuple[float, float]]) -> float:
    return sum(_distance(left, right) for left, right in zip(points, points[1:]))


def _distance(left: tuple[float, float], right: tuple[float, float]) -> float:
    return math.hypot(left[0] - right[0], left[1] - right[1])


def _resample(points: Sequence[tuple[float, float]], count: int) -> tuple[tuple[float, float], ...]:
    if len(points) < 2 or count < 2:
        return tuple(points)
    source = list(points)
    interval = _path_length(source) / (count - 1)
    if interval <= 0:
        return tuple([source[0]] * count)
    result = [source[0]]
    accumulated = 0.0
    index = 1
    while index < len(source) and len(result) < count:
        segment = _distance(source[index - 1], source[index])
        if accumulated + segment >= interval:
            ratio = (interval - accumulated) / max(segment, math.ulp(1.0))
            point = (
                source[index - 1][0] + ratio * (source[index][0] - source[index - 1][0]),
                source[index - 1][1] + ratio * (source[index][1] - source[index - 1][1]),
            )
            result.append(point)
            source.insert(index, point)
            accumulated = 0.0
            index += 1
        else:
            accumulated += segment
            index += 1
    result.extend([source[-1]] * (count - len(result)))
    return tuple(result)


def _centroid(points: Sequence[tuple[float, float]]) -> tuple[float, float]:
    if not points:
        return 0.0, 0.0
    return sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)


def _indicative_angle(points: Sequence[tuple[float, float]]) -> float:
    centre = _centroid(points)
    return math.atan2(points[0][1] - centre[1], points[0][0] - centre[0])


def _normalise(points: Sequence[tuple[float, float]], indicative_angle: float) -> tuple[tuple[float, float], ...]:
    cosine, sine = math.cos(-indicative_angle), math.sin(-indicative_angle)
    rotated = tuple((x * cosine - y * sine, x * sine + y * cosine) for x, y in points)
    min_x, max_x = min(p[0] for p in rotated), max(p[0] for p in rotated)
    min_y, max_y = min(p[1] for p in rotated), max(p[1] for p in rotated)
    scale = max(max_x - min_x, max_y - min_y)
    if scale <= math.ulp(1.0):
        return tuple((0.0, 0.0) for _ in points)
    centre = _centroid(rotated)
    return tuple(((x - centre[0]) / scale, (y - centre[1]) / scale) for x, y in rotated)


def _path_distance(left: Sequence[tuple[float, float]], right: Sequence[tuple[float, float]]) -> float:
    if len(left) != len(right) or not left:
        return math.inf
    return sum(_distance(a, b) for a, b in zip(left, right)) / len(left)


def _normalise_angle(angle: float) -> float:
    return (angle + math.pi) % (2 * math.pi) - math.pi


def _valid_context(context: CaptureContext) -> bool:
    return (
        isinstance(context, CaptureContext)
        and isinstance(context.source_id, str) and bool(context.source_id)
        and isinstance(context.destination_id, str) and bool(context.destination_id)
        and isinstance(context.route_generation, int) and not isinstance(context.route_generation, bool) and context.route_generation >= 0
        and isinstance(context.menu_revision, int) and not isinstance(context.menu_revision, bool) and context.menu_revision >= 0
        and _one_point(context.anchor) is not None
    )


def _snapshot_context(context: CaptureContext) -> CaptureContext:
    anchor = _one_point(context.anchor)
    if anchor is None:
        raise ValueError("invalid capture context")
    return CaptureContext(context.source_id, context.destination_id, context.route_generation, context.menu_revision, anchor)
