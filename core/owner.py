"""The owner: where this machine's input goes, as WIRE.md sections 4 and 5 describe it.

Pure, with no sockets, no threads, no platform code and no `time`: the clock is passed in, so the
same machine serves the Mac, Windows, Linux and (ported) the phones, and every routing rule is
tested without a link. The app feeds it events and carries out the actions each one returns, in
order:

- `go(peer, edge, offset)`: this machine's own zone, shortcut or menu picks a peer, or home
  (`None` or this machine's id).
- `switch`, `accept`, `refuse` and `accepts`: those messages' `data` from a peer, already
  validated by the protocol layer.
- `link_up(peer, accepts)` once a link's handshake is done (`accepts` from its `welcome`), and
  `link_down(peer)` when it ends for any reason, its watchdog and a failed send included;
  `link_down(peer, resume=True)` when `resumes()` says it is a Windows desktop switch, and
  `resume_failed(peer)` when the next try at that link fails.
- `input(message)`: every input message this machine captures (`keydown`, `mousemove`, ...),
  without a `seq`; the link adds that.
- `clipboard_changed()` when this machine's clipboard changes by its own hand (never when it is
  set from a peer), and `clipboard_arrived(peer, began_at, message)` for a peer's `clipboard`.
- `tick()` at `deadline()`, or at any time: the one-second waits and the three seconds a peer that
  could not be reached is left out of `reach`.

The actions: `Send` a message on the link this machine opened to a peer; `SendClipboard` (this
machine's clipboard, to that peer); `SetClipboard` (here); `Moved` (the input is now on a peer, or
home, and why, which is what the app captures, lands and says by); `Unreachable` (a hand-over
that did not happen, to say so); `Drop` (close the link this machine opened to a peer and let it
reconnect: a hand-over to it was given up before it answered, and its `accept` may still be on the
way); and `LOCAL` (let this input event through on this machine).
An input event that returns nothing is swallowed or held: the app suppresses it.

`away` is what the responder's `busy` refusal asks: true from the moment a take is sent until it
is refused, times out or is let go.
"""

from dataclasses import dataclass, field
import copy
from typing import Optional

# protocol.LEGACY_MAX_RESISTANCE_PX, kept here so this module stays free of the wire code: the most
# `resistance_px` a peer without protocol.WIDE_RESISTANCE_CAPABILITY (Beamer 1.5.21) accepts.
LEGACY_MAX_RESISTANCE_PX = 1000

TAKE_WAIT = 1.0         # seconds a take waits for its `accept`
LEFT_OUT = 3.0          # seconds a peer that did not take a hand-over, or refused a take, is not asked again
SENT_HOME_FOR = 5.0     # a peer that sent this machine home refuses it this long (receiver.SENT_HOME_SECONDS)
CLIPBOARD_AFTER = 10.0  # seconds after a let-go that the machine let go may send its clipboard
TAKE_MEMORY = 30.0      # seconds a take is remembered, so a late `accept` can still be let go
HEADLESS_INPUT_LIMIT = 256
REFUSALS = ("owned", "not_allowed", "busy", "sent_home", "malformed")
# A Windows PC ends the link on every desktop switch: its ordinary listener closes when the sign-in
# or UAC screen shows and the secure desktop listener closes when it goes (WIRE.md, secure desktop).
# The input waits this long on that PC for the link to come back, then is taken again there
# instead of coming home as a lost link (GitHub #65).
RESUME_WAIT = 2.0
# Locking passes through the sign-in desktop and back to the lock cover in under a second, so the
# secure listener can close the fallback too: while waiting, a link closed by that PC is dialled
# again this soon rather than after the link's two-second reconnect wait.
RESUME_REDIAL = 0.25
# Transient Wi-Fi or LAN blips (GitHub #74) can pause both directions for 3-5 s before recovering.
# Under network-resume mode, the owner holds the remote visit for this bounded grace window while
# redialling quickly, and still allows an immediate local escape via go(None) / cancel_resume().
NETWORK_RESUME_WAIT = 5.0
NETWORK_RESUME_REDIAL = 0.25
MAX_RESUME_WAIT = 30.0
TRANSIENT_LOSS_KINDS = frozenset({"stopped", "stalled", "timeout", "unreachable", "closed", "failed"})

_DOWNS = {"keydown": "keyup", "mousedown": "mouseup"}
_UPS = ("keyup", "mouseup")


def input_category(kind):
    return "keyboard" if kind in ("keydown", "keyup", "text", "gamepad_state", "input_language") else "mouse"


def resumes(platform, kind):
    """Whether a link that ended with `kind` (core/link.py's LinkEnded kinds) is a Windows desktop
    switch, whose link comes straight back on the other listener, rather than a lost link."""
    return platform == "windows" and kind == "closed"


def resumes_network(kind):
    """Whether `kind` is a transient transport/network dropout eligible for a bounded resume hold."""
    return kind in TRANSIENT_LOSS_KINDS


def resume_mode_for(platform, kind, *, network_resume=False):
    """Return 'desktop' for a Windows desktop switch, 'network' for a transient dropout when
    `network_resume` is enabled, or None when input should come home immediately."""
    if resumes(platform, kind):
        return "desktop"
    if network_resume and resumes_network(kind):
        return "network"
    return None


@dataclass(frozen=True)
class Send:
    peer: str
    message: dict
    clipboard_epoch: Optional[int] = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class SendClipboard:
    peer: str
    clipboard_epoch: int = field(default=0, compare=False, repr=False)


@dataclass(frozen=True)
class SetClipboard:
    message: dict
    clipboard_epoch: int = field(default=0, compare=False, repr=False)


@dataclass(frozen=True)
class Moved:
    to: Optional[str]           # None: home
    left: Optional[str]         # the machine the input left, None when it left home
    why: str                    # "asked", "switch", a refusal's `why`, "refused", "no_answer", "link_lost"
    edge: Optional[str] = None  # where to land the pointer, when the move says
    offset: Optional[float] = None
    other: Optional[object] = None
    display: Optional[str] = None
    side: Optional[str] = None
    notch_return: bool = False
    route: Optional[int] = field(default=None, compare=False)
    desktop_switch: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class Unreachable:
    peer: str
    why: str                    # a refusal's `why`, "refused", "no_answer", "link_lost", "unreachable"
    other: Optional[object] = None


@dataclass(frozen=True)
class Drop:
    peer: str


# What the dropped link says of itself until it reconnects.
DROPPED = "A hand-over to this machine was called off before it answered"


@dataclass(frozen=True)
class Local:
    pass


LOCAL = Local()


@dataclass
class _Wait:
    """A take this machine is waiting on an answer for."""
    peer: str
    route: int
    due: float
    chain: bool                 # a hand-over from the machine the input is on, holding the input
    reach: list
    edge: Optional[str] = None
    offset: Optional[float] = None
    display: Optional[str] = None
    side: Optional[str] = None
    display_peer: bool = False
    headless_binding: Optional[dict] = None


def _peer_sort_key(value):
    return (0, value) if isinstance(value, str) else (1, bytes(value)) if isinstance(value, (bytes, bytearray)) else (2, str(value))


def _ident(message):
    """What a press is known by, so its release can be matched: the key's name or the button."""
    kind, data = message.get("type"), message.get("data") or {}
    if kind in ("keydown", "keyup"):
        return ("key", data.get("key"))
    if kind in ("mousedown", "mouseup"):
        return ("button", data.get("button"))
    return None


def _release(message):
    return {"type": _DOWNS[message["type"]], "data": dict(message["data"])}


def _valid_headless_binding(binding):
    return (isinstance(binding, dict) and set(binding) == {
                "visit_id", "output_id", "display_id", "mode", "generation"}
            and _headless_identity(binding.get("visit_id"))
            and _headless_identity(binding.get("output_id"))
            and isinstance(binding.get("display_id"), str) and 1 <= len(binding["display_id"]) <= 128
            and isinstance(binding.get("mode"), dict) and bool(binding["mode"])
            and type(binding.get("generation")) is int and binding["generation"] > 0)


def _headless_identity(value):
    return (isinstance(value, str) and len(value) == 32
            and all(char in "0123456789abcdef" for char in value) and value != "0" * 32)


class Owner:
    def __init__(self, own_id, clock, resistance_px=120, headless_input_limit=HEADLESS_INPUT_LIMIT,
                 *, share_clipboard=True, shared_pointer_mode=False):
        self.own_id = own_id
        self.resistance_px = resistance_px  # None for a phone, which has no hand at an edge
        self.route = 0
        self.on = None                      # the peer this machine's input is on, None at home
        self.input_mode = "both"
        self._chain = (own_id,)
        self.reach_sent = []                # the `reach` last sent there
        self._clock = clock
        self._visit_route = 0               # the route of the take that began the current visit
        self._links = set()
        self._direct_only = set()
        self._wide_resistance = set()   # live peers that read resistance_px above 1000
        self._accepting = set()
        self._wait = None
        self._held = []
        self._headless_pending = None
        self._headless_input_limit = (headless_input_limit if type(headless_input_limit) is int
                                      and 1 <= headless_input_limit <= HEADLESS_INPUT_LIMIT
                                      else HEADLESS_INPUT_LIMIT)
        self._left_out = {}                 # peer: until when
        self._takes = {}                    # route: (peer, when sent)
        self._sent_home = set()             # peers in _left_out for sent_home (edge pushes only)
        self._pressed = {}                  # peer: {ident: the release}, in the order pressed
        self._swallow = set()               # presses whose physical release goes nowhere
        self._here = set()                  # presses let through here, whose release is let through too
        self._let_go = {}                   # peer: when it was let go, for its one clipboard
        self._clipboard_at = set()          # peers known to hold this machine's clipboard as it is
        self.share_clipboard = bool(share_clipboard)
        self._clipboard_epoch = 0
        self.carries_home = None            # peer -> whether a file dragged there may come home with input
        self._drag_home = None              # the peer left to release the left button input came home holding
        self._notch_return_peer = None
        self._crossing_local = False
        self._crossing_remote = False
        self._crossing_receiver_local = False
        self._crossing_requested = False
        self._crossing_wait = None
        self._crossing_confirmed = None
        self._crossing_initial_local = None
        self._crossing_request_id = 0
        self.crossing_hold_reason = ""
        self._resume = None                 # (peer, until when, mode) while its link is coming back
        self.shared_pointer_mode = bool(shared_pointer_mode)
        self._shared_peers = set()          # live peers that negotiated shared_pointer_v1
        self._shared_seq = 0
        self._shared_target = own_id
        self._shared_origin = own_id
        self._shared_seen = {}              # origin -> highest seq seen (loop prevention)

    @property
    def shared_target(self):
        """Machine currently holding the desk-wide shared pointer (own_id when local)."""
        return self._shared_target

    def set_shared_pointer_mode(self, enabled):
        enabled = bool(enabled)
        if enabled == self.shared_pointer_mode:
            return False
        self.shared_pointer_mode = enabled
        self._shared_target = self.on if self.on is not None else self.own_id
        self._shared_origin = self.own_id
        self._shared_seen.clear()
        return True

    def _shared_broadcast(self, target, *, exclude=()):
        if not self.shared_pointer_mode:
            return []
        self._shared_seq += 1
        self._shared_target = target
        self._shared_origin = self.own_id
        message = {"type": "shared_focus", "data": {
            "target": target, "origin": self.own_id, "seq": self._shared_seq}}
        return [Send(peer, dict(message, data=dict(message["data"])))
                for peer in sorted(self._shared_peers, key=_peer_sort_key)
                if peer in self._links and peer not in exclude]

    def _shared_join(self, target):
        """Follow a desk-wide shared_focus update onto `target` without warping its cursor."""
        left = self.on
        actions = self._abandon(unless=target)
        self.route += 1
        self._resume = None
        if left is not None and left in self._links:
            actions += self._let_go_of(left, target)
        elif left is not None:
            self._clear_crossing_remote()
            self._forget_pressed(left)
        actions += self._take(target, None, None, chain=False,
                              shared_pointer=(target in self._shared_peers))
        self._arrive(target, self._wait.reach)
        self._chain = (self.own_id, target)
        actions += self._clipboard_to(target)
        actions.append(Moved(target, left, "shared_focus", route=self.route))
        return actions + self._replay_held()

    def shared_focus(self, from_peer, data):
        """Apply a desk-wide shared_focus broadcast with Lamport ordering and origin-ID loop prevention."""
        if not self.shared_pointer_mode or from_peer not in self._shared_peers:
            return []
        if not isinstance(data, dict):
            return []
        target, origin, seq = data.get("target"), data.get("origin"), data.get("seq")
        if target is None or origin is None or type(seq) is not int or seq < 1:
            return []
        if origin == self.own_id:
            return []
        if seq <= self._shared_seen.get(origin, 0):
            return []
        self._shared_seen[origin] = seq
        incoming_rank = (seq, _peer_sort_key(origin))
        current_rank = (self._shared_seq, _peer_sort_key(self._shared_origin))
        if incoming_rank <= current_rank and target != self._shared_target:
            return []
        self._shared_seq = max(self._shared_seq, seq)
        self._shared_target = target
        self._shared_origin = origin
        relay = [Send(peer, {"type": "shared_focus", "data": {
            "target": target, "origin": origin, "seq": seq}})
            for peer in sorted(self._shared_peers, key=_peer_sort_key)
            if peer in self._links and peer not in (from_peer, origin, self.own_id)]
        if target == self.own_id:
            actions = self._come_home("shared_focus") if self.on is not None else []
            return relay + actions
        if target == self.on:
            return relay
        if target in self._links & self._accepting:
            return relay + self._shared_join(target)
        return relay

    @property
    def resuming(self):
        """The peer the input is waiting on while its link comes back, or None."""
        return self._resume[0] if self._resume is not None else None

    @property
    def resume_mode(self):
        """'desktop', 'network', or None when not waiting on a reconnect."""
        return self._resume[2] if self._resume is not None else None

    @property
    def resume_deadline(self):
        """Monotonic deadline of the active resume hold, or None."""
        return self._resume[1] if self._resume is not None else None

    @property
    def crossing_paused(self):
        return self._crossing_local or self._crossing_remote or self._crossing_receiver_local

    @property
    def crossing_hold_pending(self):
        return self._crossing_wait is not None

    @property
    def crossing_hold_requested(self):
        return self._crossing_local or self._crossing_requested

    def toggle_crossing_hold(self, supported):
        self.crossing_hold_reason = ""
        if self._wait is not None or self._headless_pending is not None:
            actions = []
            if self._wait is not None and self._wait.chain:
                actions = self._abandon() + self._stay() + self._replay_held()
            self.crossing_hold_reason = "unstable"
            return actions
        if self._crossing_local or self.on is None or not self.sends("mouse"):
            self._crossing_local = not self._crossing_local
            if not self._crossing_local and self.on in self._links and self.sends("mouse"):
                return self._stay()
            return []
        if not supported:
            self.crossing_hold_reason = "unsupported"
            return []
        self._crossing_requested = not self._crossing_requested
        self._crossing_confirmed = None
        action = self._crossing_request(self._crossing_requested)
        self._crossing_wait = (self.on, action.message["data"], self._clock() + TAKE_WAIT)
        return [action]

    def _crossing_request(self, held):
        self._crossing_request_id += 1
        return Send(self.on, {"type": "crossing_hold", "data": {
            "request_id": self._crossing_request_id, "route": self.route,
            "visit_route": self._visit_route, "held": held}})

    def _subscribe_crossing(self, local_held):
        if type(local_held) is not bool or not self.sends("mouse"):
            return []
        self._crossing_receiver_local = local_held
        self.crossing_hold_reason = "local_held" if local_held else ""
        action = self._crossing_request(False)
        self._crossing_wait = (self.on, action.message["data"], self._clock() + TAKE_WAIT)
        return [action]

    def crossing_hold_result(self, peer, data):
        wait = self._crossing_wait
        binding = wait or self._crossing_confirmed
        if binding is None or peer != self.on or peer != binding[0]:
            return []
        if wait is not None and self._clock() >= wait[2]:
            return self.tick()
        expected = binding[1]
        if (self._visit_route != expected["visit_route"]
                or self.route < expected["route"]
                or any(data.get(key) != value for key, value in expected.items())):
            return []
        if wait is None and not data["accepted"]:
            return []
        self._crossing_wait = None
        if data["accepted"]:
            self._crossing_confirmed = (peer, expected)
            self._crossing_remote = expected["held"]
            self._crossing_receiver_local = data["local_held"]
            self.crossing_hold_reason = "local_held" if data["local_held"] else ""
        else:
            self._clear_crossing_remote()
            self.crossing_hold_reason = "rejected"
        return []

    def _clear_crossing_remote(self):
        self._crossing_remote = False
        self._crossing_receiver_local = False
        self._crossing_requested = False
        self._crossing_wait = None
        self._crossing_confirmed = None
        self._crossing_initial_local = None
        self.crossing_hold_reason = ""

    @property
    def away(self):
        return self.on is not None

    @property
    def pressed_keys(self):
        """Key names held on the current peer, excluding presses retained locally."""
        return frozenset(key for kind, key in self._pressed.get(self.on, {}) if kind == "key")

    @property
    def chain(self):
        """The active route, including the refusal's named onward machine when there is one."""
        return self._chain

    def deadline(self):
        times = list(self._left_out.values())
        if self._wait is not None:
            times.append(self._wait.due)
        if self._crossing_wait is not None:
            times.append(self._crossing_wait[2])
        if self._resume is not None:
            times.append(self._resume[1])
        return min(times) if times else None

    def reach_for(self, target):
        if self.input_mode != "both":
            return []
        now = self._clock()
        candidates = self._links & self._accepting
        if target is not None:
            candidates -= self._direct_only
        return sorted(peer for peer in candidates
                      if peer not in (target, self.own_id) and self._left_out.get(peer, now) <= now)

    # Links

    def link_up(self, peer, accepts, *, shared_pointer=False, relay=True, wide_resistance=False):
        """`wide_resistance`: the peer said WIDE_RESISTANCE_CAPABILITY, so it reads `resistance_px`
        up to MAX_RESISTANCE_PX; without it a 1.5.21 peer is sent at most LEGACY_MAX_RESISTANCE_PX."""
        # A second link from a peer replaces the first, and ends its ownership there.
        actions = self.link_down(peer) if peer in self._links else []
        self._links.add(peer)
        if shared_pointer:
            self._shared_peers.add(peer)
        else:
            self._shared_peers.discard(peer)
        if not relay:
            self._direct_only.add(peer)
        if wide_resistance:
            self._wide_resistance.add(peer)
        else:
            self._wide_resistance.discard(peer)
        self._set_accepting(peer, accepts)
        if self._resume is not None and self._resume[0] == peer:
            self._resume = None
            if not accepts or self.on != peer:
                return actions + self._come_home("link_lost")
            # Taken again where the pointer already is: the new desktop's listener owns nothing yet.
            self.route += 1
            actions += self._take(peer, None, None, chain=False, resume=True,
                                  shared_pointer=(self.shared_pointer_mode and peer in self._shared_peers))
            self._arrive(peer, self._wait.reach)
            self._chain = (self.own_id, peer)
            return actions + self._clipboard_to(peer)
        return actions + self._refresh_reach()

    def accepts(self, peer, accepts):
        if peer not in self._links:
            return []
        self._set_accepting(peer, accepts)
        return self._refresh_reach()

    def link_down(self, peer, resume=False, *, wait=None):
        """`resume`: True / 'desktop' holds for RESUME_WAIT on a Windows desktop switch;
        'network' holds for NETWORK_RESUME_WAIT across a transient Wi-Fi / LAN dropout (GitHub #74).
        `wait`, when given, bounds the hold duration explicitly."""
        self._links.discard(peer)
        self._direct_only.discard(peer)
        self._wide_resistance.discard(peer)
        self._accepting.discard(peer)
        self._shared_peers.discard(peer)
        # Its clipboard may still have been on the way, or waiting behind a slow read: sent again.
        self._clipboard_at.discard(peer)
        if resume is True or resume == "desktop":
            mode, default_wait = "desktop", RESUME_WAIT
        elif resume == "network":
            mode, default_wait = "network", NETWORK_RESUME_WAIT
        else:
            mode, default_wait = None, 0.0
        if mode is not None:
            hold_for = default_wait if wait is None else min(float(wait), MAX_RESUME_WAIT)
            if hold_for <= 0.0:
                mode = None
        if peer == self.on:
            if self._resume is not None and self._resume[0] == peer:
                return [] if mode is not None else self._come_home("link_lost")
            pending_wait = self._wait
            # A plain take of this peer still unanswered (the re-take after an earlier switch, when
            # locking passes through the sign-in desktop) is simply taken again on the next link.
            plain = pending_wait is None or (not pending_wait.chain and pending_wait.peer == peer
                                             and not pending_wait.display_peer
                                             and pending_wait.headless_binding is None)
            if mode is not None and plain and self._headless_pending is None:
                self._wait = None
                # The peer released everything held there when the link or desktop changed.
                self._forget_pressed(peer)
                self._clear_crossing_remote()
                self._resume = (peer, self._clock() + hold_for, mode)
                return []
            return self._come_home("link_lost")
        if self._wait is not None and self._wait.chain and self._wait.peer == peer:
            return self._not_taken(peer, "link_lost")
        self._forget_pressed(peer)
        return self._refresh_reach()

    def resume_failed(self, peer, *, transient=False):
        """A redial attempt for a held visit failed. For a desktop switch or permanent failure,
        come home immediately; for a transient failure during a network-resume grace hold, keep
        waiting until the bounded deadline expires."""
        if self._resume is None or self._resume[0] != peer:
            return []
        if transient and self._resume[2] == "network":
            if self._clock() >= self._resume[1]:
                return self._come_home("link_lost")
            return []
        return self._come_home("link_lost")

    def cancel_resume(self, why="asked"):
        """Immediate local escape from a reconnect grace hold (shortcut, triple-Esc, UI)."""
        if self._resume is None:
            return []
        return self._come_home(why)

    def _set_accepting(self, peer, accepts):
        if accepts:
            self._accepting.add(peer)
        else:
            self._accepting.discard(peer)

    # Moves

    def set_input_mode(self, mode):
        if mode not in ("both", "keyboard", "mouse"):
            raise ValueError("invalid input mode")
        if mode == self.input_mode:
            return []
        actions = self._come_home("asked") if self.away else []
        self.input_mode = mode
        return actions

    def sends(self, category):
        return self.input_mode in ("both", category)

    def go(self, peer, edge=None, offset=None, display=None, side=None, display_peer=None,
           headless_binding=None, notch_return=None):
        if edge is not None and (self.crossing_paused or self.crossing_hold_pending):
            return []
        if peer is None or peer == self.own_id:
            if self.on is not None:
                actions = self._come_home("asked")
                if self.shared_pointer_mode:
                    actions += self._shared_broadcast(self.own_id)
                return actions
            if self.shared_pointer_mode and self._shared_target != self.own_id:
                return self._shared_broadcast(self.own_id)
            return []
        if peer == self.on:
            if self._wait is not None and self._wait.chain:
                # The machine being left disarmed its zones for the hand-over: re-arm it.
                return self._abandon() + self._stay() + self._replay_held()
            return []
        if self._headless_pending is not None:
            self._headless_pending = None
            self._held.clear()
        if peer not in self._links & self._accepting:
            return [Unreachable(peer, "unreachable")]
        if headless_binding is not None and (display_peer is None or not _valid_headless_binding(headless_binding)):
            return [Unreachable(peer, "malformed")]
        if self.held_back(peer, edge=edge is not None):
            return []
        if not self.sends("mouse"):
            edge = offset = display = side = None
            notch_return = None
        left = self.on
        # A hand-over waiting on `peer` itself is not given up: this take follows it on that link.
        actions = self._abandon(unless=peer)
        self.route += 1
        self._resume = None
        if left is not None and left in self._links:
            actions += self._let_go_of(left, peer)
        elif left is not None:
            self._clear_crossing_remote()
            self._forget_pressed(left)
        shared_take = (self.shared_pointer_mode and peer in self._shared_peers
                       and display_peer is None and headless_binding is None)
        actions += self._take(peer, edge, offset, chain=False, display=display, side=side,
                              display_peer=display_peer, headless_binding=headless_binding,
                              notch_return=notch_return, shared_pointer=shared_take)
        self._arrive(peer, self._wait.reach)
        self._notch_return_peer = peer if notch_return is not None else None
        self._chain = (self.own_id, peer)
        actions += self._clipboard_to(peer)
        if shared_take:
            actions += self._shared_broadcast(peer)
        actions.append(Moved(peer, left, "asked", edge, offset, display=display, side=side, route=self.route))
        return actions + self._replay_held()

    def switch(self, peer, data):
        if peer != self.on:
            return []
        route, nxt = data.get("route"), data.get("next")
        edge, offset = data.get("edge"), data.get("offset")
        if ((self.crossing_paused or self.crossing_hold_pending)
                and not (nxt == self.own_id and edge is None)):
            return []
        display, side = data.get("display"), data.get("side")
        if nxt == self.own_id:
            if not isinstance(route, int) or route < self._visit_route:
                return []
            other = data.get("taken_over_by")
            actions = self._come_home("taken_over" if other is not None else "switch", edge, offset,
                                      other=other, display=display, side=side,
                                      notch_return=data.get("notch_return") is True)
            if self.shared_pointer_mode and other is None:
                actions += self._shared_broadcast(self.own_id)
            return actions
        if route != self.route or (self._wait is not None and self._wait.chain):
            return []
        if nxt not in self.reach_sent or nxt not in self._links & self._accepting:
            return self._not_taken(nxt, "unreachable")
        self.route += 1
        return self._take(nxt, edge, offset, chain=True, display=display, side=side,
                          shared_pointer=(self.shared_pointer_mode and nxt in self._shared_peers))

    def accept(self, peer, data):
        route = data.get("route")
        took = self._takes.get(route)
        # Not from a link this machine dropped: closing it already ended what this accept began.
        if took is None or took[0] != peer or peer not in self._links:
            return []
        wait = self._wait
        if wait is not None and wait.peer == peer and wait.route == route:
            if wait.display_peer and data.get('display_peer') is not True:
                return self._come_home('display_peer_unsupported')
            if self.input_mode != "both" and data.get("inputs") != self.input_mode:
                return self._come_home("split_unsupported")
            self._wait = None
            if not wait.chain:
                if wait.headless_binding is not None:
                    self._headless_pending = (peer, route, wait.headless_binding)
                    self._crossing_initial_local = data.get("crossing_local_held")
                    return []
                actions = self._replay_held() if wait.display_peer else []
                return actions + self._subscribe_crossing(data.get("crossing_local_held"))
            left = self.on
            actions = self._let_go_of(left, peer)
            self._arrive(peer, wait.reach)
            back = self._chain.index(peer) if peer in self._chain else len(self._chain)
            self._chain = (*self._chain[:back], peer)
            actions += self._clipboard_to(peer)
            if self.shared_pointer_mode and peer in self._shared_peers:
                actions += self._shared_broadcast(peer)
            actions.append(Moved(peer, left, "switch", wait.edge, wait.offset, display=wait.display, side=wait.side, route=self.route))
            return (actions + self._replay_held() + self._refresh_reach()
                    + self._subscribe_crossing(data.get("crossing_local_held")))
        if peer == self.on:
            return []
        # It took this machine's input after the wait for it ended: let it go again.
        return [Send(peer, {"type": "focus", "data": {"route": self.route, "target": self.on or self.own_id}})]

    def refuse(self, peer, data):
        route = data.get("route")
        why = data.get("why") if data.get("why") in REFUSALS else "refused"
        if why == "not_allowed" and data.get("input_permission") in ("accessibility", "remote_desktop", "input_sources"):
            why = data["input_permission"]
        wait = self._wait
        if wait is not None and wait.chain:
            if peer == wait.peer and route == wait.route:
                actions = self._not_taken(peer, why, data.get("other"))
                self._append_refusal_chain(peer, why, data.get("other"))
                return actions
            return []
        # The take's own route too: a re-arm sent before its answer came raised the route past it.
        if peer == self.on and (route == self.route or (wait is not None and route == wait.route)):
            self._hold_back(peer, why)
            actions = self._come_home(why, other=data.get("other"))
            self._append_refusal_chain(peer, why, data.get("other"))
            return actions
        return []

    def tick(self):
        now = self._clock()
        actions = []
        if self._crossing_wait is not None and now >= self._crossing_wait[2]:
            peer, data, _due = self._crossing_wait
            if peer == self.on and data["visit_route"] == self._visit_route:
                actions.append(self._crossing_request(False))
            self._clear_crossing_remote()
            self.crossing_hold_reason = "timeout"
        if self._resume is not None and now >= self._resume[1]:
            actions += self._come_home("link_lost")
        wait = self._wait
        if wait is not None and now >= wait.due:
            if wait.chain:
                actions += self._abandon() + self._not_taken(wait.peer, "no_answer")
            else:
                actions += self._come_home("no_answer")
        expired = [peer for peer, until in self._left_out.items() if until <= now]
        for peer in expired:
            del self._left_out[peer]
            self._sent_home.discard(peer)
        if expired:
            actions += self._refresh_reach()
        return actions

    # Input

    def input(self, message, *, retained=False, origin=None):
        if origin is not None and origin != self.own_id:
            # Never re-forward input that originated on another machine (loop prevention).
            return []
        kind, ident = message.get("type"), _ident(message)
        if ident in self._here:
            # Pressed while the input was here, so released here, never held for a hand-over:
            # a held event cannot be let through later.
            if kind in _UPS:
                self._here.discard(ident)
                return [LOCAL]
            return [LOCAL] if retained or self.on is None or not self.sends(input_category(kind)) else []
        if retained:
            # An ignore rule cannot redirect a release reserved by an earlier remote press.
            if ident in self._swallow or ident in self._pressed.get(self.on, {}):
                return self._route(message, replay=False)
            if kind in _DOWNS:
                self._here.add(ident)
            return [LOCAL]
        if ident not in self._swallow and not self.sends(input_category(kind)):
            if kind in _DOWNS:
                self._here.add(ident)
            return [LOCAL]
        if self._resume is not None:
            # No link to carry it, and the new desktop must not get a release without its press.
            if kind in _DOWNS:
                self._swallow.add(ident)
            elif kind in _UPS:
                self._swallow.discard(ident)
            return []
        if ((self._wait is not None and self._wait.headless_binding is not None)
                or self._headless_pending is not None):
            if len(self._held) >= self._headless_input_limit:
                self._held.clear()
                self._headless_pending = None
                return self._come_home("buffer_overflow")
            self._held.append(copy.deepcopy(message))
            return []
        if self._wait is not None and (self._wait.chain or self._wait.display_peer):
            self._held.append(message)
            return []
        return self._route(message, replay=False)

    def headless_ready(self, peer, *, route, visit, media_session, decoded_idr, reciprocal_accepted):
        """Finish an opening visit only after its exact media and return bindings are live."""
        pending = self._headless_pending
        if (pending is None or pending[:2] != (peer, route) or self.on != peer or self._wait is not None
                or pending[2] != getattr(visit, "media_binding", None)
                or getattr(visit, "state", None) != "ENTERING"
                or decoded_idr is not True or reciprocal_accepted is not True):
            return []
        binding = pending[2]
        ready_for = getattr(media_session, "ready_for", None)
        if (not callable(ready_for) or ready_for(
                binding["visit_id"], binding["output_id"], binding["display_id"], binding["mode"],
                binding["generation"], decoded_idr=True, reciprocal_accepted=True,
                direction="receive") is not True):
            return []
        complete_enter = getattr(visit, "complete_enter", None)
        if not callable(complete_enter) or not complete_enter():
            return []
        self._headless_pending = None
        local_held, self._crossing_initial_local = self._crossing_initial_local, None
        return self._replay_held() + self._subscribe_crossing(local_held)

    def cancel_headless(self, binding):
        """Cancel only the hand-off tied to this viewer visit, dropping input held during it."""
        wait = self._wait
        pending = self._headless_pending
        if ((wait is None or wait.headless_binding != binding)
                and (pending is None or pending[2] != binding)):
            return []
        self._held.clear()
        self._headless_pending = None
        return self._come_home("asked")

    def file_drag_ready(self, peer):
        return self.sends("mouse") and self.on == peer and self._wait is None

    def continue_file_drag(self):
        """The native adapter moved a held left-button drag to the current peer."""
        if self.on is None or not self.sends("mouse"):
            return False
        ident = ("button", "left")
        self._here.discard(ident)
        self._swallow.discard(ident)
        self._pressed.setdefault(self.on, {})[ident] = {"type": "mouseup", "data": {"button": "left"}}
        return True

    def home_drag(self, peer):
        """Once: whether input came home from `peer` holding the left button, which is still held
        here. Its release then lands here, where it ends the native drag the file arrives in."""
        left = ("button", "left")
        if self._drag_home != peer or left not in self._swallow:
            return False
        self._drag_home = None
        self._swallow.discard(left)
        return True

    def _route(self, message, replay):
        kind, ident = message.get("type"), _ident(message)
        if ident in self._swallow:
            if kind in _UPS:
                self._swallow.discard(ident)
            return []
        if self.on is None:
            if not replay:
                if kind in _DOWNS:
                    self._here.add(ident)
                return [LOCAL]
            # Held for a hand-over that ended at home: the event cannot be given back, so a press
            # goes nowhere and so does its release.
            if kind in _DOWNS:
                self._swallow.add(ident)
            return []
        pressed = self._pressed.setdefault(self.on, {})
        if kind in _DOWNS:
            pressed[ident] = _release(message)
        elif kind in _UPS:
            pressed.pop(ident, None)
        if kind == "gesture_chord" and self.input_mode == "mouse":
            # The adapter expands a pointer gesture to keys after this routing decision.
            message = dict(message, _pointer_gesture=True)
        if kind == "text" and message.pop("_bracket_modifiers", False):
            message = dict(message, _pressed_keys=[
                dict(release["data"]) for (key_kind, _key), release in pressed.items() if key_kind == "key"
            ])
        if self.shared_pointer_mode and self.on in self._shared_peers:
            data = dict(message.get("data") or {})
            if data.get("origin") not in (None, self.own_id):
                return []
            data["origin"] = self.own_id
            message = dict(message, data=data)
        return [Send(self.on, message)]

    def _replay_held(self):
        if self._wait is not None and self._wait.display_peer:
            return []
        held, self._held = self._held, []
        return [action for message in held for action in self._route(message, replay=True)]

    # Clipboard

    @property
    def clipboard_epoch(self):
        return self._clipboard_epoch

    def set_clipboard_sharing(self, enabled):
        """Invalidate pending sends when the local setting changes; receiving stays enabled."""
        enabled = bool(enabled)
        if enabled == self.share_clipboard:
            return False
        self.share_clipboard = enabled
        self._clipboard_epoch += 1
        self.clipboard_changed()
        return True

    def clipboard_settings_changed(self, send_enabled=None):
        """Advance the send epoch on clipboard privacy changes so pre-toggle work is dropped."""
        if send_enabled is not None:
            self.share_clipboard = bool(send_enabled)
        self._clipboard_epoch += 1
        self.clipboard_changed()
        return self._clipboard_epoch

    def allows_clipboard(self, epoch=None):
        """An asynchronous send can run only under the setting epoch that produced it."""
        return self.share_clipboard and (epoch is None or epoch == self._clipboard_epoch)

    def clipboard_changed(self):
        self._clipboard_at = set()

    def clipboard_failed(self, peer):
        """A queued read or post failed, so the next take must try this clipboard again."""
        self._clipboard_at.discard(peer)

    def clipboard_pending(self):
        """A local copy completed after crossing; send it only to an accepted current owner."""
        if self.on is None or self._wait is not None or self._resume is not None:
            return []
        return self._clipboard_to(self.on)

    def clipboard_arrived(self, peer, began_at, message):
        if not self.expects_clipboard(peer, began_at):
            return []
        self._let_go.pop(peer)
        self._clipboard_at = {peer}
        actions = [SetClipboard(message, self._clipboard_epoch)]
        if self.on is not None and self.share_clipboard:
            self._clipboard_at.add(self.on)
            actions.append(Send(self.on, message, self._clipboard_epoch))
        return actions

    def expects_clipboard(self, peer, began):
        """Whether a frame from `peer` that began at `began` could be the one clipboard of its let-go,
        by `clipboard_arrived`'s own rule, however long it then took to arrive. A link asks this,
        without the app's lock, before it reads a frame too large for any other message."""
        let_go = self._let_go.get(peer)
        return let_go is not None and 0 <= began - let_go <= CLIPBOARD_AFTER

    def _clipboard_to(self, peer):
        if not self.share_clipboard or peer in self._clipboard_at:
            return []
        self._clipboard_at.add(peer)
        return [SendClipboard(peer, self._clipboard_epoch)]

    # The pieces

    def _take(self, peer, edge, offset, chain, display=None, side=None, display_peer=None,
              headless_binding=None, notch_return=None, resume=False, shared_pointer=False):
        reach = self.reach_for(peer)
        data = {"route": self.route, "target": peer}
        if resume:
            data["resume"] = True
        if shared_pointer:
            data["shared_pointer"] = True
            data["origin"] = self.own_id
        if display_peer is not None:
            data['display_peer'] = copy.deepcopy(display_peer)
        if headless_binding is not None:
            data['headless_binding'] = copy.deepcopy(headless_binding)
        if notch_return is not None:
            data['notch_return'] = list(notch_return)
        if self.input_mode != "both":
            data["inputs"] = self.input_mode
        if edge is not None:
            data["edge"], data["offset"] = edge, offset
        if display is not None and side is not None:
            data["display"], data["side"] = display, side
        if self.resistance_px is not None:
            data["resistance_px"] = self._resistance_for(peer)
        data["reach"] = reach
        now = self._clock()
        for route in [route for route, (_, when) in self._takes.items() if now - when > TAKE_MEMORY]:
            del self._takes[route]
        self._takes[self.route] = (peer, now)
        self._wait = _Wait(peer, self.route, now + TAKE_WAIT, chain, reach, edge, offset, display, side,
                           display_peer is not None, copy.deepcopy(headless_binding))
        return [Send(peer, {"type": "focus", "data": data})]

    def _arrive(self, peer, reach):
        self._drag_home = None
        self._notch_return_peer = None
        self.on = peer
        self.reach_sent = reach
        self._visit_route = self.route
        self._left_out.pop(peer, None)
        self._sent_home.discard(peer)

    def _let_go_of(self, peer, target):
        """The owner's releases of everything it pressed there, then the let-go `focus`."""
        self._clear_crossing_remote()
        pressed = self._pressed.pop(peer, {})
        self._swallow.update(pressed)
        self._let_go[peer] = self._clock()
        left = ("button", "left")
        if (left in pressed and target == self.own_id and self.carries_home is not None
                and self.carries_home(peer)):
            # A drag held there may be a file coming home. Its machine releases the button
            # itself on the let-go, after ending its own drag, so the release cannot drop it there.
            del pressed[left]
            self._drag_home = peer
        return [Send(peer, release) for release in pressed.values()] + [
            Send(peer, {"type": "focus", "data": {"route": self.route, "target": target}})]

    def _forget_pressed(self, peer):
        self._swallow.update(self._pressed.pop(peer, {}))

    def _come_home(self, why, edge=None, offset=None, other=None, display=None, side=None, notch_return=False):
        desktop_switch = why == "link_lost" and self.resume_mode == "desktop"
        self._resume = None
        self._clear_crossing_remote()
        notch_return = notch_return and self._notch_return_peer == self.on
        self._notch_return_peer = None
        left = self.on
        headless = (self._wait is not None and self._wait.headless_binding is not None
                    or self._headless_pending is not None)
        self._headless_pending = None
        if headless:
            self._held.clear()
        if self._wait is not None and not self._wait.chain:
            # Never taken: a clipboard sent after the take was dropped there.
            self._clipboard_at.discard(left)
        actions = self._abandon()
        self.route += 1
        if left in self._links:
            actions += self._let_go_of(left, self.own_id)
        else:
            self._forget_pressed(left)
        self.on = None
        self._chain = (self.own_id,)
        self.reach_sent = []
        actions.append(Moved(None, left, why, edge, offset, other, display, side, notch_return,
                             route=self.route, desktop_switch=desktop_switch))
        return actions + ([] if headless else self._replay_held())

    def _abandon(self, unless=None):
        """Ends the wait. A hand-over given up before its answer closes the next machine's link,
        first, so a late `accept` cannot leave that machine owned while nobody drives it: the
        responder ends an ownership when its link ends (section 5). That machine is out of `reach`
        until its link is up again."""
        wait, self._wait = self._wait, None
        if wait is None or not wait.chain or wait.peer == unless:
            return []
        self._links.discard(wait.peer)
        self._accepting.discard(wait.peer)
        self._shared_peers.discard(wait.peer)
        self._clipboard_at.discard(wait.peer)
        return [Drop(wait.peer)]

    def _not_taken(self, peer, why, other=None):
        """A hand-over from the machine the input is on did not happen: re-arm it without `peer`."""
        self._wait = None
        if peer is not None:
            self._hold_back(peer, why)
        return self._stay() + [Unreachable(peer, why, other)] + self.clipboard_pending() + self._replay_held()

    def held_back(self, peer, edge=True):
        """Whether `peer` refused, or did not take, a move a moment ago and is not asked again yet."""
        if not edge and peer in self._sent_home:
            return False
        return self._left_out.get(peer, 0) > self._clock()

    def unblocked(self, peer):
        if peer not in self._sent_home:
            return []
        self._sent_home.discard(peer)
        self._left_out.pop(peer, None)
        return self._refresh_reach()

    def _hold_back(self, peer, why):
        """`peer` is not asked again for as long as it would refuse: each push at its edge would
        otherwise ask, be refused, and say so."""
        if why == "sent_home":
            self._sent_home.add(peer)
        else:
            self._sent_home.discard(peer)
        self._left_out[peer] = self._clock() + (SENT_HOME_FOR if why == "sent_home" else LEFT_OUT)

    def _append_refusal_chain(self, peer, why, other):
        if why not in ("owned", "busy") or peer is None or other is None:
            return
        chain = list(self._chain)
        if not chain or chain[-1] != peer:
            chain.append(peer)
        if chain[-1] != other:
            chain.append(other)
        self._chain = tuple(chain)

    def _resistance_for(self, peer):
        """`resistance_px` as `peer` can read it: a peer without WIDE_RESISTANCE_CAPABILITY (1.5.21)
        refuses anything above LEGACY_MAX_RESISTANCE_PX, so it gets the most it accepts."""
        if peer in self._wide_resistance:
            return self.resistance_px
        return min(self.resistance_px, LEGACY_MAX_RESISTANCE_PX)

    def _stay(self):
        self.route += 1
        self.reach_sent = self.reach_for(self.on)
        data = {"route": self.route, "target": self.on, "stay": True}
        if self.input_mode != "both":
            data["inputs"] = self.input_mode
        if self.resistance_px is not None:
            data["resistance_px"] = self._resistance_for(self.on)
        data["reach"] = self.reach_sent
        return [Send(self.on, {"type": "focus", "data": data})]

    def _refresh_reach(self):
        if self.on is None or (self._wait is not None and self._wait.chain):
            return []
        if self.reach_for(self.on) == self.reach_sent:
            return []
        return self._stay()
