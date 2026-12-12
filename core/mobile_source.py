"""Headless D1 authority reference for the native phone ports, not a capture backend.

All calls and returned actions belong on one serial executor. A native port binds every
Visit to one authenticated connection and one native host; neither is resolved by peer name.
The desktop continues to use the existing v6 responder unchanged.
"""

from dataclasses import dataclass

from core import protocol


@dataclass(frozen=True)
class Visit:
    epoch: int
    peer: str
    connection: str
    route: int


@dataclass(frozen=True)
class Transmit:
    visit: Visit
    message: dict


@dataclass(frozen=True)
class NativeCapture:
    visit: Visit
    request: bool


class MobileSource:
    """Executable port contract. Native adapters supply mapped, fresh physical edges.

    Transmit carries unsequenced v6 envelopes. The bound link allocates seq and enforces
    input-ACK liveness. A failed send must close that link and call disconnected, while
    native cancellation and the other cleanup attempts must still run.
    """

    def __init__(self, own_id, clock):
        self.own_id = own_id
        self._clock = clock
        self.state = "Local"
        self.visit = None
        self.reason = None
        self._epoch = 0
        self._route = 0
        self._accepted = False
        self._due = None
        self._held = {}

    def arm(self, peer, connection, *, eligible, neutral):
        """Only explicit opt-in calls this; eligibility includes a live permitted link."""
        if self.visit is not None or not eligible or not neutral or peer == self.own_id:
            return []
        self._epoch += 1
        self._route += 1
        self.visit = Visit(self._epoch, peer, connection, self._route)
        self.state = "Ready"
        self.reason = None
        self._accepted = False
        self._due = self._clock() + 1.0
        return [Transmit(self.visit, {"type": "focus", "data": {
            "route": self._route, "target": peer, "reach": []}})]

    def accept(self, visit, route):
        if visit != self.visit or route != visit.route or self._accepted:
            return []
        if self._clock() >= self._due:
            return self.stop("ownership_timeout")
        self._accepted = True
        self._due = self._clock() + 1.0
        return [NativeCapture(visit, True)]

    def capture(self, visit, granted):
        if visit != self.visit:
            return [NativeCapture(visit, False)] if granted else []
        if not self._accepted or not granted:
            return self.stop("capture_lost")
        if self._due is not None and self._clock() >= self._due:
            return self.stop("capture_timeout")
        self._due = None
        self.state = "Controlling"
        return []

    def input(self, visit, message, *, repeat=False):
        if visit != self.visit or self.state != "Controlling":
            return []
        # Native IME commits use the existing Type path after stopping this visit.
        kind = message.get("type")
        if kind not in ("keydown", "keyup", "mousedown", "mouseup", "mousemove", "scroll"):
            return []
        data = dict(message.get("data") or {})
        data.pop("seq", None)
        wire = {"type": kind, "data": data}
        if protocol.read_input({"type": kind, "data": dict(data, seq=1)}) is None:
            return []
        if kind in ("keydown", "keyup", "mousedown", "mouseup"):
            identity = ("key", data["key"]) if kind.startswith("key") else ("button", data["button"])
            held = self._held.get(identity)
            if kind in ("keyup", "mouseup"):
                if held is None:
                    return []
                wire = self._held.pop(identity)
            elif held is not None:
                if not repeat or kind != "keydown":
                    return []
                wire = {"type": "keydown", "data": dict(held["data"])}
            else:
                if repeat:
                    return []
                self._held[identity] = {"type": "keyup" if kind == "keydown" else "mouseup", "data": data}
        return [Transmit(visit, wire)]

    def stop(self, reason, *, connected=True):
        visit = self.visit
        if visit is None:
            return []
        held = list(self._held.values())
        self.visit = None
        self.state = "Local"
        self.reason = reason
        self._accepted = False
        self._due = None
        self._held.clear()
        self._route += 1
        # Invalidate before callbacks; native release must survive every network failure.
        actions = [NativeCapture(visit, False)]
        if connected:
            actions += [Transmit(visit, release) for release in reversed(held)]
            actions.append(Transmit(visit, {"type": "focus", "data": {
                "route": self._route, "target": self.own_id}}))
        return actions

    def disconnected(self, visit):
        return self.stop("link_lost", connected=False) if visit == self.visit else []

    def refuse(self, visit, route):
        return self.stop("refused") if visit == self.visit and route == visit.route else []

    def switch(self, visit, route, target):
        # Attached mode advertises no onward reach. Never migrate capture or replay holds.
        return self.stop("switch") if visit == self.visit and route == visit.route else []

    def tick(self):
        if self._due is not None and self._clock() >= self._due:
            return self.stop("capture_timeout" if self._accepted else "ownership_timeout")
        return []
