"""Versioned Mos posting shapes, with no tap registration or native posting.

This models ScrollPoster.post, not Mos's interpolation, application overrides,
tap ordering or target selection. Frame deltas and phases are supplied fixtures.
Source references and the native qualification boundary are in the MOS receipt.
"""

from dataclasses import dataclass


MOS_MARK = 0x4D4F53534D4F4F54
FIELDS = (
    "kCGScrollWheelEventDeltaAxis1", "kCGScrollWheelEventDeltaAxis2",
    "kCGScrollWheelEventFixedPtDeltaAxis1", "kCGScrollWheelEventFixedPtDeltaAxis2",
    "kCGScrollWheelEventPointDeltaAxis1", "kCGScrollWheelEventPointDeltaAxis2",
    "kCGScrollWheelEventIsContinuous", "kCGScrollWheelEventScrollPhase",
    "kCGScrollWheelEventMomentumPhase", "kCGEventSourceUserData",
    "kCGEventSourceUnixProcessID", "kCGEventSourceStateID", "kCGEventTargetUnixProcessID",
)


def fields(quartz, event):
    return {name: (quartz.CGEventGetIntegerValueField if name in (
        "kCGEventSourceUserData", "kCGEventSourceUnixProcessID",
        "kCGEventSourceStateID", "kCGEventTargetUnixProcessID",
    ) else quartz.CGEventGetDoubleValueField)(event, getattr(quartz, name)) for name in FIELDS}


def callback_event(quartz, fake_quartz, event):
    """Keep native construction separate from the controller's dictionary Quartz."""
    snapshot = fields(quartz, event)
    result = {getattr(fake_quartz, name): value for name, value in snapshot.items()
              if hasattr(fake_quartz, name)}
    result["flags"] = quartz.CGEventGetFlags(event)
    result["location"] = tuple(quartz.CGEventGetLocation(event))
    return result


@dataclass(frozen=True)
class Frame:
    dy: float
    dx: float
    scroll_phase: int = 0
    momentum_phase: int = 0


class MosPoster:
    def __init__(self, quartz, template, *, version, simulate_trackpad=False):
        if version not in ("3.5.0", "4.2.1"):
            raise ValueError("unmodelled Mos version")
        self.quartz = quartz
        self.template = template
        self.version = version
        self.simulate_trackpad = simulate_trackpad
        self.trace = []

    def post(self, frame, target):
        q = self.quartz
        pid = q.CGEventGetIntegerValueField(self.template, q.kCGEventTargetUnixProcessID)
        if self.version == "4.2.1" and pid == 0:
            self.trace.append({"boundary": "mos-no-target", "target_pid": 0})
            return None
        event = q.CGEventCreateCopy(self.template)
        q.CGEventSetDoubleValueField(event, q.kCGScrollWheelEventPointDeltaAxis1, frame.dy)
        q.CGEventSetDoubleValueField(event, q.kCGScrollWheelEventPointDeltaAxis2, frame.dx)
        q.CGEventSetDoubleValueField(event, q.kCGScrollWheelEventIsContinuous, 1.0)
        if self.version == "3.5.0":
            q.CGEventSetDoubleValueField(event, q.kCGScrollWheelEventFixedPtDeltaAxis1, 0.0)
            q.CGEventSetDoubleValueField(event, q.kCGScrollWheelEventFixedPtDeltaAxis2, 0.0)
            destination = "tap-proxy"
        else:
            if self.simulate_trackpad:
                q.CGEventSetDoubleValueField(event, q.kCGScrollWheelEventScrollPhase, frame.scroll_phase)
                q.CGEventSetDoubleValueField(event, q.kCGScrollWheelEventMomentumPhase, frame.momentum_phase)
            q.CGEventSetIntegerValueField(event, q.kCGEventSourceUserData, MOS_MARK)
            destination = "pid"
        self.trace.append({"boundary": "mos-output", "destination": destination,
                           "target_pid": pid, "fields": fields(q, event)})
        target(event, destination, pid)
        return event
