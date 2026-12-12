"""Local desktop, fullscreen escape and pointer-wrap gestures; no peer state or OS calls."""

import math
import time
from dataclasses import dataclass

from core import feature_flags, protocol, return_edge, ways, shell_targets, server_ssh


def _text(value):
    return value if isinstance(value, str) and len(value) <= 256 else ""


def _numbers(value, length):
    return (isinstance(value, (list, tuple)) and len(value) == length
            and all(type(n) in (int, float) and math.isfinite(n) for n in value))


def _peer(value):
    return protocol.read_id(value) is not None


def _desktop(value):
    return type(value) is int and 1 <= value <= 16


def normalise(value, *, platform="mac"):
    """Return a local-only document. Unknown kinds are discarded, never converted to routes."""
    value = value if isinstance(value, dict) else {}
    modifiers = "ctrl+cmd" if platform in ("windows", "win") else "ctrl"
    previous, following = modifiers + "+left", modifiers + "+right"
    if platform in ("linux", "linux_x11", "x11", "wayland", "linux_wayland"):
        previous, following = "cmd+page_up", "cmd+page_down"
    shortcuts = dict(previous=previous, next=following, normal="")
    held = value.get("shortcuts")
    if isinstance(held, dict):
        for key in shortcuts:
            if key in held:
                shortcuts[key] = held[key] if ways.valid_jump_key(held[key]) else ""
    checked = value.get("setup_checked", {})
    numbered = value.get("numbered_shortcuts")
    numbered = numbered if isinstance(numbered, dict) else {}
    numbered_shortcuts = {str(index): chord if ways.valid_jump_key(chord) else ""
                          for index in range(1, 17) if (chord := numbered.get(str(index))) is not None}
    numbered_checked = value.get("numbered_checked")
    numbered_checked = numbered_checked if isinstance(numbered_checked, dict) else {}
    result = dict(version=1, actions=[], shortcuts=shortcuts,
                  setup_checked={key: isinstance(checked, dict) and checked.get(key) is True
                                 for key in shortcuts}, excluded_apps=[],
                  numbered_shortcuts=numbered_shortcuts,
                  # Only a recorded shortcut can have been checked; an empty or invalid one keeps no tick.
                  numbered_checked={key: bool(chord) and numbered_checked.get(key) is True
                                    for key, chord in numbered_shortcuts.items()},
                  accept_remote=value.get("accept_remote") is True)
    excluded = value.get("excluded_apps", [])
    if isinstance(excluded, list):
        result["excluded_apps"] = list(dict.fromkeys(item for item in excluded if _text(item)))[:256]
    rows = value.get("actions", [])
    ids = set()
    for row in rows[:256] if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        identity, display = _text(row.get("id")), _text(row.get("display"))
        action, shape = row.get("action"), row.get("shape", "edge")
        requested_peer = row.get("peer")
        if (not identity or identity in ids or not display
                or action not in ("next", "previous", "wrap", "escape", "desktop", "shell", "ssh")
                or shape not in ("edge", "corner", "rectangle", "hotkey")
                or (action == "wrap" and shape != "edge")
                or (shape == "rectangle" and action != "escape")
                or (shape == "hotkey" and action in ("wrap", "escape"))
                or (action == "desktop" and not _desktop(row.get("desktop")))
                or (action == "shell" and (shell_targets.normalise(row.get("shell")) is None
                    or row.get("peer") or row.get("continuation") or row.get("push_count")))
                or (action == "ssh" and (shape == "rectangle" or "peer" in row
                    or "continuation" in row or "push_count" in row
                    or row.get("ssh") is None))
                or requested_peer not in (None, "") and
                (action not in ("next", "previous", "desktop") or not _peer(requested_peer)
                 or row.get("push_count") not in (None, ""))):
            continue
        item = dict(id=identity, display=display, action=action, shape=shape,
                    enabled=row.get("enabled") is True)
        if action == "desktop":
            item["desktop"] = row["desktop"]
        if action == "shell":
            item["shell"] = shell_targets.normalise(row['shell'])
        if action == "ssh":
            try:
                item["ssh"] = server_ssh.normalise_target(row["ssh"])
            except server_ssh.SSHError:
                continue
        if shape == "hotkey":
            if not ways.valid_jump_key(row.get("hotkey")):
                continue
            item["hotkey"] = row["hotkey"]
        elif shape == "rectangle":
            rect = row.get("rect")
            if (not _numbers(rect, 4) or min(rect) < 0 or rect[2] <= 0 or rect[3] <= 0
                    or rect[0] + rect[2] > 1 or rect[1] + rect[3] > 1):
                continue
            item["rect"] = list(rect)
        else:
            edge = row.get("edge")
            if edge not in return_edge.EDGES:
                continue
            item["edge"] = edge
            if shape == "corner":
                corner = row.get("corner")
                if corner not in return_edge.CORNERS or edge not in corner.split("_"):
                    continue
                item["corner"] = corner
            else:
                span = row.get("span", [0, 1])
                if not _numbers(span, 2) or not 0 <= span[0] < span[1] <= 1:
                    continue
                item["span"] = list(span)
        if action == "escape":
            target = row.get("target", "normal")
            if target not in ("normal", "next", "previous"):
                continue
            item["target"] = target
        if action in ("next", "previous") and _text(row.get("continuation")):
            item["continuation"] = row["continuation"]
            if shape == "edge" and _peer(row["continuation"]) and _desktop(row.get("push_count")):
                item["push_count"] = row["push_count"]
        if action in ("next", "previous", "desktop") and _peer(row.get("peer")):
            item["peer"] = row["peer"]
        if row.get("conflict") in ("machine", "desktop", "assignment"):
            item["conflict"] = row["conflict"]
        ids.add(identity)
        result["actions"].append(item)
    return result


@dataclass(frozen=True)
class Decision:
    kind: str = "pass"
    action: dict = None
    position: tuple = None
    chord: str = None
    peer: str = None
    request_id: int = None
    delay: float = 0
    suppress_all: bool = False
    pressure: float = 0


@dataclass
class _Traversal:
    request_id: int
    rect: return_edge.Rect
    edge: str
    landing: tuple
    position: tuple


def _local_traversal(row):
    return (row.get("shape") == "edge" and row.get("action") in ("next", "previous")
            and not row.get("peer"))


def _continuation_contact(row, machine):
    return (_local_traversal(row) and _peer(row.get("continuation"))
            and machine.get("peer") == row["continuation"])


def _inside(rect, pointer):
    x, y = pointer
    return rect.x <= x <= rect.right and rect.y <= y <= rect.bottom


def _footprint(row, rect):
    if row.get("shape") == "rectangle":
        x, y, w, h = row["rect"]
        return (rect.x + x * rect.width, rect.y + y * rect.height,
                rect.x + (x + w) * rect.width, rect.y + (y + h) * rect.height)
    if row.get("shape") == "corner":
        vertical, horizontal = row["corner"].split("_")
        x = rect.x if horizontal == "left" else max(rect.x, rect.right - return_edge.CORNER_PX)
        y = rect.y if vertical == "top" else max(rect.y, rect.bottom - return_edge.CORNER_PX)
        return (x, y, min(rect.right, x + return_edge.CORNER_PX),
                min(rect.bottom, y + return_edge.CORNER_PX))
    edge = row.get("edge")
    low, high = row.get("span", [0, 1])
    if edge in ("left", "right"):
        x = rect.x if edge == "left" else rect.right
        return x, rect.y + low * rect.height, x, min(rect.bottom, rect.y + high * rect.height)
    y = rect.y if edge == "top" else rect.bottom
    return rect.x + low * rect.width, y, min(rect.right, rect.x + high * rect.width), y


def _overlap(first, second, rect):
    a, b = _footprint(first, rect), _footprint(second, rect)
    if (first.get("shape", "edge") == second.get("shape", "edge") == "edge"
            and first.get("edge") == second.get("edge")):
        axis = 1 if first["edge"] in ("left", "right") else 0
        return max(a[axis], b[axis]) < min(a[axis + 2], b[axis + 2])
    return max(a[0], b[0]) <= min(a[2], b[2]) and max(a[1], b[1]) <= min(a[3], b[3])


def _distance(rect, edge, pointer):
    x, y = pointer
    return {"left": x - rect.x, "right": rect.right - x,
            "top": y - rect.y, "bottom": rect.bottom - y}[edge]


def _reserved_at(machine, rect, pointer):
    if machine.get("shape", "edge") == "corner":
        left, top, right, bottom = _footprint(machine, rect)
        return left <= pointer[0] <= right and top <= pointer[1] <= bottom
    edge = machine.get("edge")
    if edge not in return_edge.EDGES or abs(_distance(rect, edge, pointer)) > 1.5:
        return False
    low, high = machine.get("span", [0, 1])
    return low <= return_edge.edge_offset(rect, edge, pointer) <= high


def _position(rect, edge, pointer, inset=0):
    x, y = pointer
    if edge == "left":
        x = rect.x + inset
    elif edge == "right":
        x = rect.right - inset
    elif edge == "top":
        y = rect.y + inset
    else:
        y = rect.bottom - inset
    return max(rect.x, min(rect.right, x)), max(rect.y, min(rect.bottom, y))


class Engine:
    """The viewed machine feeds both physical and received movement through this engine.

    `machine_zones` describes reserved contacts using display/shape/edge/span/corner,
    regardless of peer liveness. The caller saves `config` when conflict latches change.
    `terminal` is a freshly read backend proof: authoritative/fresh/terminal true,
    direction next/previous and topology equal to this feed's topology generation.
    It authorises only a request through the existing peer handoff/refusal path.
    An accepted injection is not an observed transition. `complete` never infers a boundary.
    """

    def __init__(self, config=None, *, platform="mac", clock=time.monotonic):
        self.config = normalise(config, platform=platform)
        self.platform = platform
        self.clock = clock
        self._context = None
        self._models = {}
        self._dwell = {}
        self._pending = None
        self._traversal = None
        self._guard = None
        self._serial = 0

    def busy(self):
        """Report delayed work that needs ticks. A landing guard clears only on real motion, so it
        does not keep the clock running."""
        return self._pending is not None or bool(self._dwell) or self._traversal is not None

    def cancel(self):
        """Cancel delayed work and pressure; a landing guard remains until deliberate retreat."""
        self._models.clear()
        self._dwell.clear()
        self._pending = None
        self._traversal = None

    def _reconcile(self, displays, machine_zones):
        # Actions switched off by feature_flags are neither latched nor used; they stay saved as they are.
        rows = [row for row in self.config["actions"] if feature_flags.action_runs(row["action"])]
        for row in rows:
            rect = displays.get(row["display"])
            if (rect is None or not row["enabled"] or row["action"] == "escape"
                    or row["shape"] == "hotkey"):
                continue
            for machine in machine_zones:
                if (isinstance(machine, dict) and machine.get("display") == row["display"]
                        and machine.get("edge") in return_edge.EDGES
                        and _overlap(row, machine, rect)
                        and not _continuation_contact(row, machine)):
                    row["conflict"] = "machine"
            if row["action"] != "wrap":
                continue
            for other in rows:
                if (other["enabled"] and not other.get("conflict")
                        and other["display"] == row["display"]
                        and other["action"] in ("next", "previous")
                        and other["shape"] == "edge" and other["edge"] == row["edge"]
                        and _overlap(row, other, rect)):
                    row["conflict"] = "desktop"
        kept = []
        for row in rows:
            rect = displays.get(row["display"])
            if rect is None or not row["enabled"] or row.get("conflict") or row["shape"] == "hotkey":
                continue
            if any(other["display"] == row["display"] and other["shape"] == row["shape"]
                   and (other["action"] == "escape") == (row["action"] == "escape")
                   and (row["shape"] != "edge" or row["edge"] == other["edge"])
                   and _overlap(row, other, rect) for other in kept):
                row["conflict"] = "assignment"
            else:
                kept.append(row)

    def _model(self, row, resistance_px):
        key = row["id"], resistance_px
        if key not in self._models:
            options = dict(resistance_px=resistance_px, clock=self.clock, display=row["display"])
            if row["shape"] == "corner":
                model = return_edge.CornerPush(row["corner"], row["edge"], **options)
            else:
                model = return_edge.ReturnEdge(row["edge"], contact_span=row["span"], **options)
            self._models[key] = model
        return self._models[key]

    def _guarded(self, displays, pointer, dx, dy):
        if self._guard is None:
            return False
        row, edge, landing = self._guard
        rect = displays.get(row["display"])
        if rect is None:
            self._guard = None
            return False
        if row["shape"] == "rectangle":
            left, top, right, bottom = _footprint(row, rect)
            rearmed = not (left <= pointer[0] <= right and top <= pointer[1] <= bottom)
        else:
            inward = {"left": dx, "right": -dx, "top": dy, "bottom": -dy}[edge]
            moved = _distance(rect, edge, pointer) - _distance(rect, edge, landing)
            after = pointer[0] + dx, pointer[1] + dy
            rearmed = (moved + max(0, inward) >= 12 and inward > 0
                       and (_local_traversal(row) or _inside(rect, after)))
        if rearmed:
            self._guard = None
        return not rearmed

    def _issue(self, row, rect, pointer, *, effects, topology, terminal, supported,
               residual=(0, 0)):
        self._serial += 1
        request_id = self._serial
        self._models.clear()
        self._dwell.clear()
        edge = row.get("edge", "left")
        if row['action'] in ('shell', 'ssh'):
            if row['action'] not in supported:
                return Decision('unsupported', row, suppress_all=True)
            result = Decision('switch', row, request_id=request_id, suppress_all=True, pressure=1)
            self._pending = (self.clock() + 2, result, pointer)
            if row['shape'] != 'hotkey':
                self._guard = row, edge, pointer
            return result
        if row["action"] == "wrap":
            destination_edge = return_edge.OPPOSITE[edge]
            position = _position(rect, destination_edge, pointer, 4)
            result = Decision("wrap", row, position=position, request_id=request_id, suppress_all=True)
            if "wrap" not in supported:
                result = Decision("unsupported", row, suppress_all=True)
            elif effects:
                self._pending = (self.clock() + .08, result, pointer)
                return Decision("cue", row, position=_position(rect, edge, pointer),
                                request_id=request_id, delay=.08, suppress_all=True, pressure=1)
        else:
            destination_edge = edge
            position = (None if row["shape"] == "hotkey" or _local_traversal(row)
                        else pointer if row["shape"] == "rectangle"
                        else _position(rect, edge, pointer, 4))
            direction = row.get("target") if row["action"] == "escape" else row["action"]
            proof = terminal if isinstance(terminal, dict) else {}
            known_boundary = (proof.get("authoritative") is True and proof.get("fresh") is True
                              and proof.get("terminal") is True and topology is not None
                              and proof.get("topology") == topology and proof.get("direction") == direction)
            numbered = str(row["desktop"]) if direction == "desktop" else None
            chord = (self.config["numbered_shortcuts"].get(numbered) if numbered
                     else self.config["shortcuts"].get(direction))
            capability = "escape" if row["action"] == "escape" else "switch"
            direct_numbered = numbered and "numbered" in supported
            numbered_ready = (direct_numbered or
                              bool(chord and self.config["numbered_checked"].get(numbered)))
            if row.get("peer"):
                result = Decision("switch", row, peer=row["peer"], request_id=request_id,
                                  suppress_all=True, pressure=1)
                self._pending = (self.clock() + 2, result, pointer)
            elif capability not in supported and not direct_numbered:
                result = Decision("unsupported", row, suppress_all=True)
            elif known_boundary and row["action"] in ("next", "previous"):
                peer = row.get("continuation")
                result = Decision("machine" if peer else "boundary", row,
                                  peer=peer, request_id=request_id, suppress_all=True)
            elif direction == "desktop" and not numbered_ready:
                result = Decision("unsupported", row, suppress_all=True)
            elif not chord and not direct_numbered:
                result = Decision("unsupported", row, suppress_all=True)
            else:
                result = Decision("switch", row, position=position, chord=chord,
                                  request_id=request_id, suppress_all=True, pressure=1)
                self._pending = (self.clock() + 2, result, pointer)
                if _local_traversal(row):
                    arrival = return_edge.OPPOSITE[edge]
                    landing = _position(rect, arrival, pointer, 4)
                    self._traversal = _Traversal(request_id, rect, arrival, landing,
                                                (landing[0] + residual[0], landing[1] + residual[1]))
        if row["shape"] != "hotkey":
            self._guard = row, destination_edge, position if position is not None else pointer
        return result

    def trigger(self, row, displays, pointer, **state):
        """Issue an explicit assignment under the same safety and request deadline as a gesture."""
        if not isinstance(row, dict) or not isinstance(displays, dict) or not _numbers(pointer, 2):
            return Decision()
        if not row.get("enabled") or row.get("display") not in displays:
            return Decision()
        if not feature_flags.action_runs(row.get("action")):
            return Decision()
        if any(state.get(key) for key in ("paused", "locked", "buttons", "modifiers")) or state.get("permission") is False:
            self.cancel()
            return Decision()
        if self._pending is not None:
            return Decision()
        machine_zones = state.get("machine_zones", ())
        self._reconcile(displays, machine_zones)
        if row.get("conflict"):
            return Decision()
        supported = state.get("supported", ("switch", "escape", "wrap"))
        topology = state.get("topology")
        self._context = (tuple(sorted(displays.items())), topology, state.get("window"),
                         state.get("app", ""), state.get("fullscreen", "unknown"),
                         bool(state.get("fullscreen_hold", False)), tuple(supported),
                         repr(machine_zones), repr(self.config))
        if row.get("action") == "escape" and state.get("fullscreen") != "confirmed":
            return Decision()
        rect = displays[row["display"]]
        if not isinstance(rect, return_edge.Rect) or not _inside(rect, pointer):
            return Decision()
        if self._guarded(displays, pointer, 0, 0):
            return Decision(suppress_all=True)
        return self._issue(row, rect, pointer, effects=False, topology=topology,
                           terminal=state.get("terminal"), supported=supported)

    def feed(self, displays, pointer, dx, dy, *, machine_zones=(), fullscreen="unknown",
             fullscreen_hold=False, app="", paused=False, locked=False, permission=True,
             buttons=False, modifiers=False, effects=True, topology=None, window=None,
             supported=("switch", "escape", "wrap"), terminal=None, resistance_px=120):
        """Return an action without sleeping or calling an OS API. Poll a cue with zero deltas.

        `suppress_all` also blocks the caller's machine/seam dispatch after a landing.
        Placement events must be excluded by the caller and update its pointer model.
        """
        if (not isinstance(displays, dict) or not _numbers(pointer, 2)
                or not _numbers((dx, dy), 2)):
            self.cancel()
            return Decision()
        if type(resistance_px) not in (int, float) or not math.isfinite(resistance_px) or resistance_px < 0:
            resistance_px = return_edge.DEFAULT_RESISTANCE_PX
        displays = {key: rect for key, rect in displays.items() if isinstance(key, str)
                    and isinstance(rect, return_edge.Rect) and _numbers((rect.x, rect.y, rect.width, rect.height), 4)
                    and rect.width > 0 and rect.height > 0}
        context = (tuple(sorted(displays.items())), topology, window, app, fullscreen,
                   bool(fullscreen_hold), tuple(supported), repr(machine_zones), repr(self.config))
        interrupted = None
        if context != self._context:
            # A successful desktop switch normally changes the foreground window and app.
            shell_pending = (self._pending is not None and self._pending[1].action.get('action') == 'shell')
            expected_focus = ((self._traversal is not None or shell_pending) and self._context is not None
                              and context[:2] + context[6:] == self._context[:2] + self._context[6:])
            if not expected_focus:
                if self._pending is not None and self._pending[1].kind == "switch":
                    interrupted = self._pending[1]
                self.cancel()
            self._context = context
        self._reconcile(displays, machine_zones)
        self._context = (tuple(sorted(displays.items())), topology, window, app, fullscreen,
                         bool(fullscreen_hold), tuple(supported), repr(machine_zones), repr(self.config))
        if paused or locked or not permission or buttons or modifiers:
            if self._pending is not None and self._pending[1].kind == "switch":
                interrupted = self._pending[1]
            self.cancel()
            if interrupted is not None:
                return Decision("failed_unknown", interrupted.action,
                                request_id=interrupted.request_id, suppress_all=True)
            return Decision()
        if interrupted is not None:
            return Decision("failed_unknown", interrupted.action,
                            request_id=interrupted.request_id, suppress_all=True)
        now = self.clock()
        if self._pending is not None:
            deadline, result, departure = self._pending
            if result.kind == "wrap":
                row = result.action
                rect = displays.get(row["display"])
                edge = row["edge"]
                outward = {"left": -dx, "right": dx, "top": -dy, "bottom": dy}[edge]
                model = self._model(row, resistance_px)
                if (rect is None or outward < 0 or not _inside(rect, pointer)
                        or not model._at_edge(list(displays.values()), pointer, displays)):
                    self.cancel()
                    return Decision()
                if now < deadline:
                    return Decision("cue", row, position=_position(rect, edge, departure),
                                    request_id=result.request_id, delay=deadline-now, suppress_all=True)
                self._pending = None
                self._guard = row, return_edge.OPPOSITE[edge], result.position
                return result
            if now >= deadline:
                self._pending = None
                self._traversal = None
                return Decision("failed_unknown", result.action, request_id=result.request_id, suppress_all=True)
            if self._traversal is not None:
                x, y = self._traversal.position
                self._traversal.position = x + dx, y + dy
            return Decision("hold" if self._traversal is not None else "pass",
                            result.action, request_id=result.request_id,
                            delay=deadline-now, suppress_all=True)
        if self._guarded(displays, pointer, dx, dy):
            return Decision(suppress_all=True)
        rows = [row for row in self.config["actions"] if row["enabled"] and not row.get("conflict")
                and feature_flags.action_runs(row["action"]) and row["shape"] != "hotkey"
                and row["display"] in displays and _inside(displays[row["display"]], pointer)]
        candidates, motion = [], {}
        for row in rows:
            if row["action"] == "escape" and (fullscreen != "confirmed" or app in self.config["excluded_apps"]):
                continue
            rect = displays[row["display"]]
            if row["shape"] == "rectangle":
                left, top, right, bottom = _footprint(row, rect)
                contact = left <= pointer[0] <= right and top <= pointer[1] <= bottom
            else:
                model = self._model(row, resistance_px)
                contact_pointer, move_x, move_y, fraction = pointer, dx, dy, 0
                if not model._at_edge(list(displays.values()), pointer, displays):
                    outward = {"left": -dx, "right": dx, "top": -dy, "bottom": dy}[row["edge"]]
                    distance = _distance(rect, row["edge"], pointer)
                    if outward > 0 and outward >= distance:
                        fraction = distance / outward
                        contact_pointer = (pointer[0] + dx * fraction, pointer[1] + dy * fraction)
                        move_x, move_y = dx * (1-fraction), dy * (1-fraction)
                contact = model._at_edge(list(displays.values()), contact_pointer, displays)
                motion[row["id"]] = contact_pointer, move_x, move_y, fraction
                if contact and row["action"] != "escape":
                    contact = not any(machine.get("display") == row["display"]
                                      and _reserved_at(machine, rect, contact_pointer)
                                      and not _continuation_contact(row, machine)
                                      for machine in machine_zones)
            if contact:
                candidates.append(row)
            else:
                self._dwell.pop(row["id"], None)
                for key in list(self._models):
                    if key[0] == row["id"]:
                        del self._models[key]
        overrides = [row for row in candidates if row["action"] == "escape"]
        if overrides:
            candidates = overrides
        elif fullscreen_hold:
            self._models.clear()
            self._dwell.clear()
            if candidates:
                row = candidates[0]
                point, move_x, move_y, _ = motion[row["id"]]
                pin = _position(displays[row["display"]], row["edge"], (point[0]+move_x, point[1]+move_y))
                return Decision("hold", row, position=pin,
                                suppress_all=True)
            return Decision()
        corners = [row for row in candidates if row["shape"] == "corner"]
        if corners:
            candidates = corners
        crossings, holds = [], []
        active = {row["id"] for row in candidates}
        self._dwell = {key: value for key, value in self._dwell.items() if key in active}
        self._models = {key: value for key, value in self._models.items() if key[0] in active}
        for row in candidates:
            rect = displays[row["display"]]
            if row["shape"] == "rectangle":
                started = self._dwell.setdefault(row["id"], now)
                if now - started >= .5 - 1e-9:
                    crossings.append((0, 0, row))
                else:
                    holds.append(Decision("dwell", row, delay=.5-(now-started)))
                continue
            model = self._model(row, resistance_px)
            point, move_x, move_y, fraction = motion[row["id"]]
            remaining = max(0, model.resistance_px * (1-model.pressure_at(now)))
            outward = model._outward(move_x, move_y)
            outcome = model.feed(list(displays.values()), point, move_x, move_y, displays)
            if outcome.action == return_edge.CROSS:
                crossings.append((fraction + (1-fraction)*remaining / max(outward, 1e-9),
                                  0 if row["edge"] in ("left", "right") else 1, row))
            elif outcome.action == return_edge.HOLD:
                holds.append(Decision("hold", row, position=outcome.position, pressure=outcome.pressure))
        if crossings:
            fraction, _, row = min(crossings, key=lambda item: item[:2])
            issue_pointer = pointer
            residual = 0, 0
            if row["shape"] != "rectangle":
                point, move_x, move_y, _ = motion[row["id"]]
                if _local_traversal(row):
                    fraction = max(0, min(1, fraction))
                    issue_pointer = _position(displays[row["display"]], row["edge"],
                                              (pointer[0]+dx*fraction, pointer[1]+dy*fraction))
                    residual = dx * (1-fraction), dy * (1-fraction)
                else:
                    issue_pointer = _position(displays[row["display"]], row["edge"],
                                              (point[0]+move_x, point[1]+move_y))
            return self._issue(row, displays[row["display"]], issue_pointer, effects=effects,
                               topology=topology, terminal=terminal, supported=supported,
                               residual=residual)
        return max(holds, key=lambda result: result.pressure) if holds else Decision()

    def request_active(self, request_id):
        """Queued platform work must revalidate immediately before it posts input."""
        return (self._pending is not None and self._pending[1].kind == "switch"
                and self._pending[1].request_id == request_id and self.clock() < self._pending[0])

    def complete(self, request_id, status):
        if (self._pending is None or self._pending[1].kind != "switch"
                or self._pending[1].request_id != request_id):
            return Decision()
        if status == "queued":
            return Decision()
        if status not in ("accepted", "observed", "boundary", "unsupported", "failed_unknown"):
            status = "failed_unknown"
        result = self._pending[1]
        if self.clock() >= self._pending[0]:
            status = "failed_unknown"
        position = None
        if status in ("accepted", "observed") and self._traversal is not None:
            traversal = self._traversal
            x, y = traversal.position
            position = (max(traversal.rect.x, min(traversal.rect.right, x)),
                        max(traversal.rect.y, min(traversal.rect.bottom, y)))
            self._guard = result.action, traversal.edge, traversal.landing
            self._pending = None
        elif status not in ("accepted",):
            self._pending = None
        if self._pending is None:
            self._traversal = None
        return Decision(status, result.action, position=position,
                        request_id=request_id, suppress_all=True)
