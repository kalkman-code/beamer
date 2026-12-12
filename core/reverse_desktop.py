"""Desktop half of android_reverse_v1 on a live, authenticated Android duplex link.

The phone offers (`reverse_ready`); the desktop user accepts; the pointer then crosses onto the
phone like another screen. `ReverseLink` presents the same face to the owner and the crossing
code as a normal peer link (`post` for focus, `send_input` for pointer events) and turns them
into `reverse_input` through `ReverseDesktopAdapter`. Nothing here dials, and a phone that has
not offered, an old peer or an iOS phone never becomes a target.
"""

import collections
import copy
import json
import logging
import sys
import threading
import time

from core import protocol
from core.i18n import tr
from core.reverse_input import CAPABILITY, QUEUE_MAX_AGE_SECONDS, ReverseDesktopAdapter

LONG_PRESS_SECONDS = 0.6
# Keys that ask the phone to go back or home, when the phone granted "navigation".
NAVIGATE_KEYS = {"esc": "back", "escape": "back", "browser_back": "back", "home": "home", "browser_home": "home"}

# What the apps' delivery filters let through to a phone they drive.
POINTER_TYPES = frozenset((protocol.MSG_FOCUS, protocol.MSG_MOUSEMOVE, protocol.MSG_MOUSEDOWN,
                           protocol.MSG_MOUSEUP, protocol.MSG_SCROLL))


def navigate_key(message):
    """True for a keydown or keyup of a key that asks the phone to go back or home."""
    if not isinstance(message, dict) or message.get("type") not in (protocol.MSG_KEYDOWN, protocol.MSG_KEYUP):
        return False
    data = message.get("data")
    return isinstance(data, dict) and str(data.get("key") or "").lower() in NAVIGATE_KEYS


def deliverable(message, peer_id, driving):
    """The apps' delivery filter for a Send to a phone: "send", "skip" or "drop" (the app drops the
    link, which withdraws the Accept). While the phone is driven: pointer input, focus, and the
    back/home keys are sent. Otherwise only the let-go focus is sent, so that it ends the session
    through ReverseLink.post and keeps the user's Accept; a back/home key that comes late is skipped."""
    if driving:
        return "send" if message.get("type") in POINTER_TYPES or navigate_key(message) else "skip"
    own = protocol.read_id(peer_id) if isinstance(peer_id, str) else peer_id
    focus = protocol.read_focus(message, own) if own is not None else None
    if focus is not None and not focus["here"]:
        return "send"
    return "skip" if navigate_key(message) else "drop"


def local_platform():
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")


def capability_offer(caps, peer_caps, platform, port, enabled):
    """Offer android_reverse_v1 only to a paired Android phone that offered it, within the cap budget."""
    result = [cap for cap in caps if cap != CAPABILITY]
    if (enabled is True and platform == "android" and port == 0
            and CAPABILITY in peer_caps and len(result) < protocol.MAX_CAPS):
        result.append(CAPABILITY)
    return result


class ReverseLink:
    """Owner-compatible sender for one Android peer; no dialler, clipboard or hardware-key fallback."""

    caps = _own_caps = frozenset()
    peer_platform = "android"
    peer_locked = False
    kind = "connected"
    status = ""

    def __init__(self, link, entry, *, allowed, changed, message, platform=None, sender_active=None, clock=time.monotonic,
                 status_changed=None):
        self._link, self._entry = link, copy.deepcopy(entry)
        self.peer_id = protocol.id_text(link.peer_id)
        self.peer_name = entry.get("name") or link.name
        self._terminal = None           # (epoch, route) of a stop already queued behind the session
        self.token = entry["token"]
        self._allowed, self._changed, self._message, self._clock = allowed, changed, message, clock
        self._lock = threading.RLock()
        self._events = collections.deque()  # appended under the adapter's lock: no lock of ours here
        self.accepted = False           # the desktop user's Accept; never implied by the offer
        self.reason = ""                # why the last session ended, for the status text
        self._button = None
        self._point = (0.5, 0.5)
        self._was_ready = False         # `changed` fires only when the crossing target appears or goes
        self._status_changed = status_changed or (lambda link: None)
        self._last_status = "none"      # `status_changed` fires when the Mobile row's state changes
        self._route = None              # the owner's route for the take in progress
        self.adapter = ReverseDesktopAdapter(
            id(link), peer_id=self.peer_id, local_platform=platform or local_platform(),
            peer_platform="android", local_caps=tuple(link.own_caps), peer_caps=tuple(link.caps),
            send=self._post, clock=clock, sender_active=sender_active or (lambda: False),
            on_state_change=self._state_changed, on_stop=self._refused)

    # State for the UI and the crossing map

    def entry(self):
        return copy.deepcopy(self._entry)

    def live(self):
        return not self._link.closed.is_set() and self._allowed()

    def pending(self):
        return self.adapter.pending_count

    def round_trips(self, max_age=None):
        return []

    @property
    def epoch(self):
        return self.adapter.epoch

    def offered(self):
        """A fresh offer waiting for the user's Accept."""
        with self._lock:
            return self.live() and not self.accepted and self.adapter.state == "ready"

    def navigates(self):
        """A session is under way and the phone granted "navigation": Escape and Home go to it."""
        with self._lock:
            return self.live() and self.reserved() and "navigation" in self.adapter.permissions

    def reserved(self):
        """A session is under way: this computer is driving the phone."""
        return self.adapter.state in ("focusing", "active")

    def target(self):
        """The accepted phone's geometry for the crossing map, or None."""
        with self._lock:
            geometry = self.adapter.geometry
            if (self.accepted and self.live() and geometry is not None
                    and self.adapter.state in ("ready", "focusing", "active")):
                return geometry.to_dict()
        return None

    def status_key(self):
        """none, offered, accepted, active or stopped: the row's state, without any personal text."""
        with self._lock:
            state = self.adapter.state
            if not self.live():
                return "none"
            if state == "active":
                return "active"
            if state in ("ready", "focusing"):
                return "accepted" if self.accepted else "offered"
            return "stopped" if self.reason else "none"

    def accept(self):
        """The user accepts the phone's offer: it becomes a crossing target."""
        with self._lock:
            if not self.live() or self.adapter.state != "ready":
                return False
            self.accepted = True
            self.reason = ""
            self._events.append(True)
        self._notify()
        return True

    def stop(self, reason="user"):
        """The user's Stop: ends any session and withdraws acceptance until the user accepts again."""
        with self._lock:
            self.accepted = False
            self.reason = reason
            self._button = None
            self.adapter.stop(reason)
            self._events.append(False)
        self._notify()

    drop = stop

    # Adapter callbacks (run under the adapter's lock: only queue events)

    def _state_changed(self, state, adapter):
        self._events.append(True)
        if state == "active" and self._route is not None:
            self._events.append(("accept", {"type": protocol.MSG_ACCEPT, "data": {"route": self._route, "inputs": "mouse"}}))
            self._route = None

    def _refused(self, why):
        self.reason = why
        if self._route is not None:
            route, self._route = self._route, None
            self._events.append(("refuse", protocol.refuse_msg(route, "busy" if why == "busy" else "not_allowed")))

    def _notify(self):
        while True:
            # Drain, compute and compare-and-set under our lock, so two threads cannot both claim a
            # flip; the callbacks run outside it, with this pass's snapshot.
            with self._lock:
                events = []
                while self._events:
                    events.append(self._events.popleft())
                if not events:
                    return
                ready = self.target() is not None
                flipped = ready != self._was_ready
                if flipped:
                    self._was_ready = ready
                status = self.status_key()
                restated = status != self._last_status
                self._last_status = status
            try:
                for event in events:
                    if isinstance(event, tuple):
                        self._message(self, event[1])
                if flipped:
                    self._changed(self, ready)
                if restated:
                    self._status_changed(self)
            except Exception:
                logging.getLogger(__name__).exception("Desktop reverse callback failed")
                self._link.close()
                return

    def _post(self, message):
        if message.get("type") == "reverse_stop":
            data = message["data"]
            self._terminal = (data.get("epoch"), data.get("route"))
        return self._link.post(message)

    # Wire in

    def handle(self, message):
        if not self._allowed():
            self.stop("revoked")
            return
        if getattr(message, "malformed", False):
            return
        try:
            # The adapter takes only plain dicts; the reader's Message is a subclass.
            plain = json.loads(json.dumps(message, allow_nan=False))
        except (TypeError, ValueError):
            return
        self.adapter.receive(plain)
        with self._lock:
            if self.adapter.state in ("idle", "disconnected"):
                self._button = None
        self._notify()

    def tick(self):
        if not self._allowed():
            if self.adapter.state in ("ready", "focusing", "active"):
                self.stop("revoked")
            return
        self.adapter.tick()
        self._notify()

    def disconnected(self):
        with self._lock:
            self.accepted = False
            self.reason = "disconnect"
            self.adapter.disconnect()
            self._events.append(False)
        self._notify()

    # Owner in

    def may_send(self, message):
        """The writer's gate. A stop is sent after the session it ends has already closed."""
        if message.get("type") == "reverse_stop":
            data = message.get("data") or {}
            return (data.get("epoch"), data.get("route")) == self._terminal
        return self.adapter.may_send(message)

    def post(self, message):
        """Owner announcements: only a focus for this phone can start or end a session."""
        focus = protocol.read_focus(message, self._link.peer_id)
        if focus is None:
            return message.get("type") not in protocol.INPUT_TYPES
        with self._lock:
            if not focus["here"]:
                self._button = None
                if self.adapter.state in ("focusing", "active"):
                    self.adapter.stop("user")
                    self._events.append(self.target() is not None)
                sent = True
            elif (not self.live() or focus["malformed"] or not self.accepted
                    or self.adapter.state != "ready" or focus.get("inputs", "mouse") != "mouse"
                    or focus.get("stay") or "display_peer" in focus):
                sent = False
            else:
                self._point = (0.5, 0.5)
                offset = focus["offset"]
                if offset is not None:
                    self._point = {"right": (0, offset), "left": (1, offset),
                                   "bottom": (offset, 0), "top": (offset, 1)}[focus["edge"]]
                self._route = focus["route"]
                sent = self.adapter.request_focus()
                if not sent:
                    self._route = None
        self._notify()
        return sent

    def send_input(self, message):
        read = protocol.read_input(dict(message, data=dict(message.get("data", {}), seq=1)))
        if read is None:
            return False
        with self._lock:
            sent = self._stale(message) or self._input_locked(read)
        self._notify()
        return sent

    def _stale(self, message):
        """Input queued for an earlier session is dropped; input held past its age ends the session."""
        if message.get("_reverse_epoch", self.adapter.epoch) != self.adapter.epoch:
            return True
        queued = message.get("_reverse_at")
        if queued is not None and self.adapter.state in ("focusing", "active"):
            if type(queued) not in (int, float) or not 0 <= self._clock() - queued <= QUEUE_MAX_AGE_SECONDS:
                self.adapter.stop("timeout")
                return True
        return False

    def _input_locked(self, read):
        adapter = self.adapter
        if not self.live() or adapter.state not in ("focusing", "active"):
            return False
        if adapter.state == "focusing":
            return True                       # input before accept is dropped, not an error
        geometry = adapter.geometry
        left, top, right, bottom = geometry.insets
        width = max(1, geometry.width - left - right - 1)
        height = max(1, geometry.height - top - bottom - 1)
        x, y = self._point
        kind, now = read["type"], self._clock()
        if kind == "mousemove":
            if self._button is not None:
                adapter.stop("interrupted")   # a drag is not part of the contract
                return True
            self._point = (max(0.0, min(1.0, x + read["dx"] / width)),
                           max(0.0, min(1.0, y + read["dy"] / height)))
            adapter.send_point(*self._point)
        elif kind == "mousedown" and read["button"] in ("left", "right"):
            if self._button is None:
                self._button = (read["button"], now)
        elif kind == "mouseup" and self._button is not None:
            button, pressed = self._button
            self._button = None
            if read["button"] == button:
                if button == "right" or now - pressed >= LONG_PRESS_SECONDS:
                    adapter.send_long_press(x, y)
                else:
                    adapter.send_tap(x, y)
        elif kind == "scroll":
            sx, sy = ((1 / width, 1 / height) if read.get("mode") == "pixel" else (0.05, 0.05))
            dx = max(-1.0, min(1.0, read["dx"] * sx))
            dy = max(-1.0, min(1.0, read["dy"] * sy))
            if dx or dy:
                adapter.send_scroll(x, y, dx, dy)
        elif kind == protocol.MSG_KEYDOWN:
            action = NAVIGATE_KEYS.get(str((read.get("key") or "")).lower())
            if action is not None and "navigation" in adapter.permissions:
                adapter.send_navigate(action)
        return adapter.state in ("focusing", "active")


def row_view(row):
    """The Mobile page row for one offering phone, shared by the Mac and Qt pages.

    `row` is one item of `LinkResponder.reverse_offers()`. Returns the title, a status line and the
    action the row offers: "accept", "stop" or None.
    """
    name, state = row["name"], row["state"]
    if state == "offered":
        return dict(title=tr("{name} offers control from this computer").format(name=name),
                    status=tr("Accept to put the phone on the Crossing map like another screen."),
                    action="accept", action_label=tr("Accept"))
    if state == "accepted":
        return dict(title=tr("{name} is on the Crossing map").format(name=name),
                    status=tr("Move the pointer across its edge to control it."),
                    action="stop", action_label=tr("Stop"))
    if state == "active":
        return dict(title=tr("Controlling {name}").format(name=name),
                    status=tr("Cross back over the edge or use the home shortcut to return."),
                    action="stop", action_label=tr("Stop"))
    return dict(title=tr("Control of {name} ended").format(name=name),
                status=tr("The phone has to offer control again."),
                action=None, action_label="")
