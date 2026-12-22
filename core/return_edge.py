"""Return-edge geometry and the pressure model for crossing back to the Mac.

Pure: no ctypes, no Qt, no Windows. The receiver feeds it the monitor
rectangles, the pointer position, each incoming movement delta and a clock, and it
answers with what to do — inject the delta, hold the pointer at the edge, or
cross. The model mirrors the Mac's so the two boundaries feel like one:
outward travel at the edge accumulates as pressure, inward travel subtracts,
time decays it at DECAY_PX_PER_SECOND, and at `resistance_px` of net
outward travel the edge gives.
"""

import time
import math
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional, Tuple

EDGES = ("left", "right", "top", "bottom")
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}
DEFAULT_RESISTANCE_PX = 120
DECAY_SECONDS = 0.4
DECAY_PX_PER_SECOND = DEFAULT_RESISTANCE_PX / DECAY_SECONDS
ARRIVAL_GRACE_PX = 4
ARRIVAL_GRACE_SECONDS = 0.3
# How near a corner counts as being in it. The Mac's own engine uses the same
# 8 pixels, and the two boundaries are meant to feel like one.
CORNER_PX = 8
CORNERS = ("top_left", "top_right", "bottom_left", "bottom_right")
# An arrival lands at least this far from either end of its edge: at the very end it sat in another
# machine's corner box or on the edge beside it, and the hand still moving sent input on to that
# machine. A corner crossing can land on the Mac's left edge and carry on to the PC.
LANDING_CLEAR_PX = CORNER_PX + 2
# The thirds of an edge "Part of the edge" may use, top to bottom or left to right. Both machines'
# engines read them through in_parts, so a third means the same stretch on each.
PARTS = ("start", "middle", "end")
# Matches core.drawn.MIN_SPAN: neither painter accepts a stroke this narrow, and sub-percent
# rounding or corner-trim remnants (0-0%, 33-33%, 100-100%) carry no usable crossing width.
MIN_CONTACT_SPAN = 0.002
CURSOR_CENTERING_MODES = ("off", "shortcut", "always")
CURSOR_CENTERING_DEFAULT = "off"
CENTRE_POINTER_ON_LEAVE_DEFAULT = False


def valid_cursor_centering(mode) -> bool:
    return isinstance(mode, str) and mode in CURSOR_CENTERING_MODES


def normalise_cursor_centering(mode) -> str:
    return mode if valid_cursor_centering(mode) else CURSOR_CENTERING_DEFAULT


def valid_centre_pointer_on_leave(value) -> bool:
    return type(value) is bool


def normalise_centre_pointer_on_leave(value) -> bool:
    return value is True


def should_centre_arrival(mode, *, via_edge: bool) -> bool:
    """Whether an arrival should land at the destination monitor's centre."""
    selected = normalise_cursor_centering(mode)
    if selected == "always":
        return True
    if selected == "shortcut":
        return not via_edge
    return False


def part_of(fraction: float) -> str:
    """Which third of an edge `fraction` of the way along it falls in."""
    return PARTS[min(2, max(0, int(fraction * 3)))]


def in_parts(fraction: float, parts) -> bool:
    return part_of(fraction) in parts

PASS = "pass"
HOLD = "hold"
CROSS = "cross"


@dataclass(frozen=True)
class Rect:
    """A monitor or the virtual desktop, in virtual-desktop pixels. `x`/`y` may
    be negative: the primary monitor is at the origin, not the bounding box."""

    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width - 1

    @property
    def bottom(self) -> int:
        return self.y + self.height - 1


def union(monitors: Iterable[Rect]) -> Rect:
    rects = list(monitors)
    x = min(r.x for r in rects)
    y = min(r.y for r in rects)
    return Rect(x, y, max(r.right for r in rects) - x + 1, max(r.bottom for r in rects) - y + 1)


@dataclass(frozen=True)
class Outcome:
    action: str
    pressure: float = 0.0
    position: Optional[Tuple[int, int]] = None
    edge: Optional[str] = None
    offset: Optional[float] = None
    display: Optional[str] = None
    side: Optional[str] = None


def _clamp(value, low, high):
    return max(low, min(high, value))


def _contains(rect: Rect, point: Tuple[int, int]) -> bool:
    return rect.x <= point[0] <= rect.right and rect.y <= point[1] <= rect.bottom


def edge_offset(bounds: Rect, edge: str, pointer: Tuple[int, int]) -> float:
    """Fraction along `edge`, top to bottom or left to right, against the
    bounding box — the convention the Mac measures its own departures in."""
    if edge in ("left", "right"):
        return _clamp((pointer[1] - bounds.y) / max(bounds.height, 1), 0.0, 1.0)
    return _clamp((pointer[0] - bounds.x) / max(bounds.width, 1), 0.0, 1.0)


def display_fraction(monitors: List[Rect], edge: str, pointer: Tuple[int, int]) -> float:
    """Fraction along `edge` of the display the pointer is on, which is how Part of the edge
    measures its thirds: against the bounding box, a short display beside a tall one could hold
    none of the middle third. The bounding box when the pointer is on no display."""
    home = next((m for m in monitors if _contains(m, pointer)), None) or union(monitors)
    return edge_offset(home, edge, pointer)


def owning_monitor(monitors: List[Rect], edge: str) -> Rect:
    """The monitor that reaches the bounding box on `edge`; ties go to the
    first enumerated, which on Windows is the primary."""
    if edge == "left":
        return min(monitors, key=lambda r: r.x)
    if edge == "right":
        return max(monitors, key=lambda r: r.right)
    if edge == "top":
        return min(monitors, key=lambda r: r.y)
    return max(monitors, key=lambda r: r.bottom)


def landing_monitor(monitors: List[Rect], edge: str, along: float) -> Rect:
    """The monitor a pointer arriving through `edge` at coordinate `along` (y for a side edge, x
    for the top or bottom) lands on: of those spanning `along`, the outermost on that edge, so two
    stacked monitors each take their own stretch of it; with none spanning it, a gap in a staggered
    arrangement, the nearest. Ties go to the first enumerated, which on Windows is the primary."""
    def span(r: Rect):
        return (r.y, r.bottom) if edge in ("left", "right") else (r.x, r.right)

    def outer(r: Rect):
        return {"left": r.x, "right": -r.right, "top": r.y, "bottom": -r.bottom}[edge]

    def distance(r: Rect):
        low, high = span(r)
        return max(low - along, along - high, 0)

    return min(monitors, key=lambda r: (distance(r), outer(r)))


def primary_monitor(monitors: List[Rect]) -> Rect:
    """The monitor containing the origin (0, 0), else the first enumerated monitor."""
    for monitor in monitors:
        if _contains(monitor, (0, 0)):
            return monitor
    return monitors[0]


def monitor_centre(monitor: Rect) -> Tuple[int, int]:
    """Integer centre pixel of `monitor`, inside the monitor and clear of edges/corners."""
    cx = _clear(monitor.x + monitor.width // 2, monitor.x, monitor.right)
    cy = _clear(monitor.y + monitor.height // 2, monitor.y, monitor.bottom)
    return int(cx), int(cy)


def leave_monitor(monitors: List[Rect], pointer: Optional[Tuple[int, int]] = None) -> Optional[Rect]:
    """The monitor the pointer left from: containing `pointer`, else nearest (for boundary rounding),
    else the primary monitor."""
    if not monitors:
        return None
    if pointer is not None:
        px, py = int(round(pointer[0])), int(round(pointer[1]))
        home = next((monitor for monitor in monitors if _contains(monitor, (px, py))), None)
        if home is not None:
            return home

        def distance(monitor: Rect) -> int:
            dx = max(monitor.x - px, 0, px - monitor.right)
            dy = max(monitor.y - py, 0, py - monitor.bottom)
            return dx + dy

        return min(monitors, key=distance)
    return primary_monitor(monitors)


def leave_park_position(
    monitors: List[Rect],
    pointer: Optional[Tuple[int, int]] = None,
) -> Optional[Tuple[int, int]]:
    """Where to park this computer's pointer when control leaves: the centre of the screen it left from."""
    screen = leave_monitor(monitors, pointer)
    return monitor_centre(screen) if screen is not None else None


def arrival_monitor(
    monitors: List[Rect],
    edge: Optional[str] = None,
    offset: float = 0.5,
    display=None,
    side=None,
    display_map=None,
    current: Optional[Tuple[int, int]] = None,
) -> Rect:
    """The destination monitor for an edge or shortcut arrival."""
    if isinstance(display, str) and isinstance(display_map, dict):
        target = display_map.get(display)
        if isinstance(target, Rect) and (edge is None or side in EDGES):
            return target
    if edge in EDGES:
        bounds = union(monitors)
        clamped = _clamp(float(offset), 0.0, 1.0)
        if edge in ("left", "right"):
            along = int(round(bounds.y + clamped * bounds.height))
        else:
            along = int(round(bounds.x + clamped * bounds.width))
        return landing_monitor(monitors, edge, along)
    if current is not None:
        home = next((monitor for monitor in monitors if _contains(monitor, current)), None)
        if home is not None:
            return home
    return primary_monitor(monitors)


def arrival_position(monitors: List[Rect], edge: str, offset: float, display=None, side=None,
                     display_map=None, *, centering: str = CURSOR_CENTERING_DEFAULT) -> Tuple[int, int]:
    """Where a pointer arriving at `edge`, `offset` of the way along it, lands. The fraction is
    applied against the whole bounding box, then placed on the monitor `landing_monitor` picks, so
    no arrangement lands it in a gap or on the wrong one of two monitors sharing the edge. A valid
    `display` and `side` pair selects that display's edge, including a seam. When `centering` is
    'always', lands at the destination monitor's centre while remaining clear of return edges."""
    if should_centre_arrival(centering, via_edge=True):
        target = arrival_monitor(monitors, edge, offset, display, side, display_map)
        return monitor_centre(target)
    if isinstance(display, str) and side in EDGES and isinstance(display_map, dict):
        target = display_map.get(display)
        if isinstance(target, Rect):
            offset = _clamp(float(offset), 0.0, 1.0)
            along = round((target.y if side in ("left", "right") else target.x)
                          + offset * (target.height if side in ("left", "right") else target.width))
            if side == "left":
                return target.x, _clear(along, target.y, target.bottom)
            if side == "right":
                return target.right, _clear(along, target.y, target.bottom)
            if side == "top":
                return _clear(along, target.x, target.right), target.y
            return _clear(along, target.x, target.right), target.bottom
    bounds = union(monitors)
    offset = _clamp(float(offset), 0.0, 1.0)
    if edge in ("left", "right"):
        along = int(round(bounds.y + offset * bounds.height))
        owner = landing_monitor(monitors, edge, along)
        x = owner.x if edge == "left" else owner.right
        y = _clear(along, owner.y, owner.bottom)
        if _covered((x + (-1 if edge == "left" else 1), y), monitors):
            # Moved in along a staggered neighbour's seam: the wall is the exposed end itself.
            y = _clamp(along, owner.y, owner.bottom)
    else:
        along = int(round(bounds.x + offset * bounds.width))
        owner = landing_monitor(monitors, edge, along)
        y = owner.y if edge == "top" else owner.bottom
        x = _clear(along, owner.x, owner.right)
        if _covered((x, y + (-1 if edge == "top" else 1)), monitors):
            x = _clamp(along, owner.x, owner.right)
    return x, y


def shortcut_arrival_position(
    monitors: List[Rect],
    current: Optional[Tuple[int, int]] = None,
    *,
    centering: str = CURSOR_CENTERING_DEFAULT,
    display=None,
    display_map=None,
) -> Optional[Tuple[int, int]]:
    """Where a pointer arriving by shortcut lands: `current` (unchanged) when centering is 'off',
    or the destination monitor's centre when centering is 'shortcut' or 'always'."""
    if not should_centre_arrival(centering, via_edge=False) or not monitors:
        return current
    target = arrival_monitor(monitors, edge=None, display=display, display_map=display_map, current=current)
    return monitor_centre(target)


def landing_position(
    monitors: List[Rect],
    *,
    edge: Optional[str] = None,
    offset: float = 0.5,
    display=None,
    side=None,
    display_map=None,
    current: Optional[Tuple[int, int]] = None,
    centering: str = CURSOR_CENTERING_DEFAULT,
) -> Optional[Tuple[int, int]]:
    """Unified arrival landing point for edge and shortcut crossings under `centering`."""
    if edge is not None:
        return arrival_position(monitors, edge, offset, display, side, display_map, centering=centering)
    return shortcut_arrival_position(monitors, current, centering=centering, display=display, display_map=display_map)


def _covered(point, monitors) -> bool:
    return any(_contains(monitor, point) for monitor in monitors)


def _clear(along, low, high):
    """`along` within [low, high], kept LANDING_CLEAR_PX from both ends where the edge is long enough."""
    if high - low > 2 * LANDING_CLEAR_PX:
        return _clamp(along, low + LANDING_CLEAR_PX, high - LANDING_CLEAR_PX)
    return _clamp(along, low, high)


def _normalised_span(value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    try:
        low, high = map(float, value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(low) or not math.isfinite(high) or low < -1e-9 or high > 1 + 1e-9:
        return None
    low, high = _clamp(low, 0.0, 1.0), _clamp(high, 0.0, 1.0)
    if not low < high:
        return None
    return low, high


def normalise_contact_span(value):
    """A [0.0, 1.0] contact span wider than MIN_CONTACT_SPAN, or None for zero-width/sliver spans."""
    span = _normalised_span(value)
    if span is None or span[1] - span[0] <= MIN_CONTACT_SPAN:
        return None
    return span


_HOLD_MODES = ("hold", "keep_pointer_here", "blocked")
_CORNER_STARTS = {"left": "top_left", "right": "top_right", "top": "top_left", "bottom": "bottom_left"}
_CORNER_ENDS = {"left": "bottom_left", "right": "bottom_right", "top": "top_right", "bottom": "bottom_right"}


def is_hold_zone(zone) -> bool:
    """Whether a zone dictionary represents a 'Keep pointer here' hold rather than a peer route."""
    if not isinstance(zone, dict) or zone.get("off") is True:
        return False
    if zone.get("kind") in ("hold", "blocked") or zone.get("mode") in _HOLD_MODES or zone.get("keep_pointer_here") is True:
        return True
    if "job" in zone:
        job = zone.get("job")
        if job is None or (isinstance(job, dict) and job.get("kind") in ("hold", "blocked")):
            return True
    return False


def _valid_hold_display(display):
    if display is None:
        return True
    return isinstance(display, str) and bool(display) and display.isascii()


def normalise_holds(holds=(), zones=(), crossing=None) -> list:
    """Collect canonical 'Keep pointer here' hold regions from explicit holds, zone lists, or config."""
    raw_items = list(holds or ())
    if isinstance(crossing, dict):
        if isinstance(crossing.get("holds"), (list, tuple)):
            raw_items.extend(crossing["holds"])
        for side in crossing.get("held_edges") or ():
            if side in EDGES:
                raw_items.append({"kind": "edge", "side": side})
        if isinstance(crossing.get("edge_modes"), dict):
            for side, mode in crossing["edge_modes"].items():
                if side in EDGES and mode in _HOLD_MODES:
                    raw_items.append({"kind": "edge", "side": side})
        if (crossing.get("edge_mode") in _HOLD_MODES or crossing.get("mode") in _HOLD_MODES) and crossing.get("edge") in EDGES:
            raw_items.append({"kind": "edge", "side": crossing["edge"]})
    for zone in zones or ():
        if is_hold_zone(zone):
            raw_items.append(zone)

    result = []
    for item in raw_items:
        if not isinstance(item, dict) or item.get("off") is True:
            continue
        display = item.get("display")
        if not _valid_hold_display(display):
            continue
        shape = item.get("shape")
        kind = item.get("kind")
        if shape == "corner" or kind == "corner":
            corner = item.get("corner")
            if corner in CORNERS:
                result.append({"kind": "corner", "display": display, "corner": corner})
            continue
        if kind == "notch":
            result.append({"kind": "notch", "display": display})
            continue
        if isinstance(item.get("path"), list):
            for piece in item["path"]:
                if not isinstance(piece, dict) or piece.get("side") not in EDGES:
                    continue
                span = normalise_contact_span(piece.get("span"))
                if span is None:
                    continue
                side = piece["side"]
                corners = []
                if span[0] == 0.0:
                    corners.append(_CORNER_STARTS[side])
                if span[1] == 1.0:
                    corners.append(_CORNER_ENDS[side])
                result.append({
                    "kind": "edge", "display": display, "side": side,
                    "contact_span": span, "whole": span == (0.0, 1.0),
                    "corners": tuple(corners),
                })
            continue
        side = item.get("side") if item.get("side") in EDGES else item.get("edge")
        if side not in EDGES:
            continue
        has_explicit_span = "contact_span" in item or "span" in item
        if not has_explicit_span and isinstance(item.get("parts"), (list, tuple)):
            spans = []
            for part in item["parts"]:
                if part in PARTS:
                    idx = PARTS.index(part)
                    spans.append((idx / 3.0, (idx + 1) / 3.0))
        elif has_explicit_span:
            raw_span = item["contact_span"] if "contact_span" in item else item["span"]
            if raw_span is None:
                spans = [(0.0, 1.0)]
            else:
                checked = normalise_contact_span(raw_span)
                spans = [checked] if checked is not None else []
        else:
            spans = [(0.0, 1.0)]
        explicit_corners = item.get("corners")
        for span in spans:
            whole = bool(item.get("whole")) if "whole" in item else (span == (0.0, 1.0))
            if isinstance(explicit_corners, (list, tuple)):
                corners = tuple(c for c in explicit_corners if c in CORNERS)
            else:
                found_corners = []
                if span[0] == 0.0:
                    found_corners.append(_CORNER_STARTS[side])
                if span[1] == 1.0:
                    found_corners.append(_CORNER_ENDS[side])
                corners = tuple(found_corners)
            result.append({
                "kind": "edge", "display": display, "side": side,
                "contact_span": span, "whole": whole, "corners": corners,
            })
    return result


def keep_grace(previous, models) -> None:
    """[(peer, model)] rebuilt from `previous` (a settings change, a peer starting to accept) keep the
    arrival grace of the zone each replaces: a re-arm just after a landing must not end it."""
    def key(peer, model):
        return peer, type(model), model.edge, getattr(model, "corner", None), model.display
    held = {key(peer, model): model for peer, model in previous}
    for peer, model in models:
        old = held.get(key(peer, model))
        if old is not None:
            model._arrival_at, model._arrival_inward = old._arrival_at, old._arrival_inward


class ReturnEdge:
    """Pressure against one edge of the Windows virtual desktop. Armed by the
    Mac on every switch (it sends `return_edge` and `resistance_px`), and
    disarmed once a crossing has been sent, so a burst of deltas still in
    flight after breakthrough cannot send a second one."""

    def __init__(self, edge: str, resistance_px: int = DEFAULT_RESISTANCE_PX,
                 clock: Callable[[], float] = time.monotonic, display: str = None,
                 target_display: str = None, target_side: str = None,
                 contact_span=None, target_span=None, held_spans=()) -> None:
        if edge not in EDGES:
            raise ValueError(f"unknown edge {edge!r}")
        self.edge = edge
        self.display = display
        self.target_display = target_display
        self.target_side = target_side
        self._has_contact_span = contact_span is not None
        self.contact_span = normalise_contact_span(contact_span) if self._has_contact_span else None
        self.target_span = _normalised_span(target_span)
        parsed_holds = []
        for entry in held_spans or ():
            if (isinstance(entry, tuple) and len(entry) == 2
                    and (entry[0] is None or isinstance(entry[0], str))):
                hold_display, raw_span = entry
            else:
                hold_display, raw_span = display, entry
            span = normalise_contact_span(raw_span)
            if span is not None:
                parsed_holds.append((hold_display, span))
        self.held_spans = tuple(parsed_holds)
        self.resistance_px = max(0, int(resistance_px))
        self._clock = clock
        self._travel = 0.0
        self._last_at = clock()
        self._arrival_at = None
        self._arrival_inward = 0.0
        self.armed = not (self._has_contact_span and self.contact_span is None)

    @property
    def pressure(self) -> float:
        if self.resistance_px == 0:
            return 1.0 if self._travel > 0 else 0.0
        return _clamp(self._travel / self.resistance_px, 0.0, 1.0)

    def pressure_at(self, now: float) -> float:
        """Current pressure fraction at `now`, without changing the input model."""
        if self.resistance_px == 0:
            return self.pressure
        elapsed = max(0.0, now - self._last_at)
        return _clamp((self._travel - self._decay(elapsed)) / self.resistance_px, 0.0, 1.0)

    def reset(self) -> None:
        self._travel = 0.0
        self._last_at = self._clock()
        self._arrival_at = None
        self._arrival_inward = 0.0

    def start_grace(self) -> None:
        self._arrival_at = self._clock()
        self._arrival_inward = 0.0

    def _outward(self, dx: float, dy: float) -> float:
        if self.edge == "left":
            return -dx
        if self.edge == "right":
            return dx
        if self.edge == "top":
            return -dy
        return dy

    def _at_edge(self, monitors: List[Rect], pointer: Tuple[int, int], display_map=None) -> bool:
        """On a monitor, with no monitor one pixel beyond it: the pointer is
        against a wall. Testing the bounding box instead made the edge of a
        shorter monitor in a staggered arrangement unreachable — for example,
        pushing down on a monitor whose bottom stops above its neighbour's
        could never reach the edge."""
        if self._has_contact_span and self.contact_span is None:
            return False
        x, y = pointer
        target = display_map.get(self.display) if self.display is not None and isinstance(display_map, dict) else None
        if self.display is not None:
            # A removed display must not turn its saved wall into a different screen's edge,
            # and a pointer already on an adjacent display must not trigger this screen's seam.
            if not isinstance(target, Rect):
                return False
            if not _contains(target, pointer):
                if any(m != target and _contains(m, pointer) for m in monitors):
                    return False
                if isinstance(display_map, dict) and any(
                    k != self.display and isinstance(m, Rect) and _contains(m, pointer)
                    for k, m in display_map.items()
                ):
                    return False
            along = target.y <= y <= target.bottom if self.edge in ("left", "right") else target.x <= x <= target.right
            near = {
                "left": abs(x - target.x) <= 1.5,
                "right": abs(x - target.right) <= 1.5,
                "top": abs(y - target.y) <= 1.5,
                "bottom": abs(y - target.bottom) <= 1.5,
            }[self.edge]
            at_edge = along and near
        else:
            step_x, step_y = {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}[self.edge]
            beyond = (x + step_x, y + step_y)
            at_edge = any(_contains(m, pointer) for m in monitors) and not any(_contains(m, beyond) for m in monitors)
        if not at_edge:
            return False
        if self.held_spans:
            home = target if isinstance(target, Rect) else (
                next((m for m in monitors if _contains(m, pointer)), None) or union(monitors))
            for hold_display, (low, high) in self.held_spans:
                if hold_display is None or hold_display == self.display:
                    if low <= edge_offset(home, self.edge, pointer) <= high:
                        return False
                elif isinstance(display_map, dict) and isinstance(display_map.get(hold_display), Rect):
                    hold_rect = display_map[hold_display]
                    if _contains(hold_rect, pointer) and low <= edge_offset(hold_rect, self.edge, pointer) <= high:
                        return False
                elif not display_map and isinstance(hold_display, str) and hold_display.isdigit() and int(hold_display) < len(monitors):
                    hold_rect = monitors[int(hold_display)]
                    if _contains(hold_rect, pointer) and low <= edge_offset(hold_rect, self.edge, pointer) <= high:
                        return False
        if self.contact_span is None:
            return True
        bounds = target if isinstance(target, Rect) else union(monitors)
        return self.contact_span[0] <= edge_offset(bounds, self.edge, pointer) <= self.contact_span[1]

    def feed(self, monitors: List[Rect], pointer: Tuple[int, int], dx: float, dy: float, display_map=None) -> Outcome:
        bounds = union(monitors)
        edge_bounds = display_map.get(self.display, bounds) if self.display is not None and isinstance(display_map, dict) else bounds
        if not isinstance(edge_bounds, Rect):
            edge_bounds = bounds
        # Legacy offsets still span the desktop, but resistance holds on the touched screen.
        hold_bounds = (edge_bounds if self.display is not None else
                       next((monitor for monitor in monitors if _contains(monitor, pointer)), bounds))

        def held_position():
            x, y = pointer
            if self.edge in ("left", "right"):
                return (hold_bounds.x if self.edge == "left" else hold_bounds.right, _clamp(int(y + dy), hold_bounds.y, hold_bounds.bottom))
            return (_clamp(int(x + dx), hold_bounds.x, hold_bounds.right),
                    hold_bounds.y if self.edge == "top" else hold_bounds.bottom)

        now = self._clock()
        elapsed = max(0.0, now - self._last_at)
        self._last_at = now
        # Decay runs against the wall clock between deltas, pushing or not. A
        # brisk push outruns it; a slow lean on the edge to reach a menu never
        # accumulates, which is the whole point of the resistance.
        self._travel = max(0.0, self._travel - self._decay(elapsed))
        if not self.armed:
            return Outcome(PASS, self.pressure)
        outward = self._outward(dx, dy)
        if self._arrival_at is not None and outward < 0:
            self._arrival_inward += -outward
        in_grace = (self._arrival_at is not None
                    and self._arrival_inward < ARRIVAL_GRACE_PX
                    and now - self._arrival_at < ARRIVAL_GRACE_SECONDS)
        if outward <= 0 or not self._at_edge(monitors, pointer, display_map):
            if outward < 0:
                self._travel = max(0.0, self._travel + outward)
            return Outcome(PASS, self.pressure)
        if in_grace:
            return Outcome(HOLD, self.pressure, position=held_position())
        self._travel += outward
        if self._travel >= self.resistance_px:
            self.armed = False
            offset = edge_offset(edge_bounds, self.edge, pointer)
            if self.contact_span is not None and self.target_span is not None:
                low, high = self.contact_span
                target_low, target_high = self.target_span
                ratio = _clamp((offset - low) / max(high - low, 1e-12), 0.0, 1.0)
                offset = target_low + ratio * (target_high - target_low)
            self._travel = 0.0
            # A display and its side go together (WIRE.md section 5), as the Mac's engine sends them.
            return Outcome(CROSS, 1.0, edge=OPPOSITE[self.edge], offset=offset,
                           display=self.target_display or None,
                           side=(self.target_side or OPPOSITE[self.edge]) if self.target_display else None)
        return Outcome(HOLD, self.pressure, position=held_position())

    @staticmethod
    def _decay(elapsed: float) -> float:
        return DECAY_PX_PER_SECOND * max(0.0, elapsed)


class PartEdge(ReturnEdge):
    """The edge, but only along the chosen thirds of it: the rest of the edge is a plain wall, so
    a menu or a dock at one end can sit against it without the pointer ever crossing there. The
    thirds are measured along the display the pointer is on, by `display_fraction`."""

    def __init__(self, edge: str, parts, resistance_px: int = DEFAULT_RESISTANCE_PX, clock=time.monotonic,
                 display: str = None, target_display: str = None, target_side: str = None,
                 contact_span=None, target_span=None, held_spans=()) -> None:
        super().__init__(edge, resistance_px, clock, display=display, target_display=target_display,
                         target_side=target_side, contact_span=contact_span, target_span=target_span,
                         held_spans=held_spans)
        self.parts = frozenset(part for part in parts if part in PARTS)

    def _at_edge(self, monitors: List[Rect], pointer: Tuple[int, int], display_map=None) -> bool:
        if not super()._at_edge(monitors, pointer, display_map):
            return False
        target = display_map.get(self.display) if self.display and isinstance(display_map, dict) else None
        fraction = edge_offset(target, self.edge, pointer) if isinstance(target, Rect) else display_fraction(monitors, self.edge, pointer)
        return in_parts(fraction, self.parts)


class SpanEdge(ReturnEdge):
    """The edge, but only along a stretch of it, in the monitors' own coordinates: a Mac's notch,
    a fixed stretch of its top edge rather than a third of it. `span()` gives (start, end) or None
    and is read at every push, so a stretch measured late, or moved by a display change, applies
    at once."""

    def __init__(self, edge: str, span: Callable[[], Optional[Tuple[float, float]]], resistance_px: int = DEFAULT_RESISTANCE_PX, clock=time.monotonic) -> None:
        super().__init__(edge, resistance_px, clock)
        self.span = span

    def _at_edge(self, monitors: List[Rect], pointer: Tuple[int, int], display_map=None) -> bool:
        span = self.span()
        along = pointer[0] if self.edge in ("top", "bottom") else pointer[1]
        return span is not None and super()._at_edge(monitors, pointer, display_map) and span[0] <= along <= span[1]


class CornerPush(ReturnEdge):
    """The same pressure model gated to one corner, for a machine whose whole
    edge is busy with something else. The push has to be diagonal: travel that
    leaves by only one of the corner's two sides is not a corner push and
    counts for nothing, which is what stops a slide along an edge triggering
    the corner it ends at.

    `edge` is still the side that leads to the other machine, so a corner
    crossing arrives where an edge crossing would, at the end of that edge the
    corner sits at."""

    def __init__(self, corner: str, edge: str, resistance_px: int = DEFAULT_RESISTANCE_PX,
                 clock=time.monotonic, display: str = None, target_display: str = None,
                 target_side: str = None, contact_span=None, target_span=None,
                 held_displays=()) -> None:
        if corner not in CORNERS:
            raise ValueError(f"unknown corner {corner!r}")
        super().__init__(edge, resistance_px, clock, display=display, target_display=target_display,
                         target_side=target_side, contact_span=contact_span, target_span=target_span)
        self.corner = corner
        self.vertical, self.horizontal = corner.split("_")
        self.held_displays = tuple(d for d in (held_displays or ()) if d is None or isinstance(d, str))

    def _outward(self, dx: float, dy: float) -> float:
        out_x = -dx if self.horizontal == "left" else dx
        out_y = -dy if self.vertical == "top" else dy
        if out_x > 0 and out_y > 0:
            return (out_x * out_x + out_y * out_y) ** 0.5
        inward = (min(0.0, out_x) ** 2 + min(0.0, out_y) ** 2) ** 0.5
        return -inward

    def _at_edge(self, monitors: List[Rect], pointer: Tuple[int, int], display_map=None) -> bool:
        """In the corner's own box, and against at least one of its two walls.
        The box is measured on the monitor the pointer is on, for the same
        reason the edge test is: on a staggered arrangement the bounding box
        has corners no display reaches."""
        x, y = pointer
        if self._has_contact_span and self.contact_span is None:
            return False
        if self.held_displays:
            for hold_display in self.held_displays:
                if hold_display is None or hold_display == self.display:
                    return False
                if isinstance(display_map, dict) and isinstance(display_map.get(hold_display), Rect):
                    if _contains(display_map[hold_display], pointer):
                        return False
                elif not display_map and hold_display.isdigit() and int(hold_display) < len(monitors):
                    if _contains(monitors[int(hold_display)], pointer):
                        return False
        if self.display is not None:
            home = display_map.get(self.display) if isinstance(display_map, dict) else None
            if not isinstance(home, Rect) or not _contains(home, pointer):
                return False
            near_x = x <= home.x + CORNER_PX if self.horizontal == "left" else x >= home.right - CORNER_PX
            near_y = y <= home.y + CORNER_PX if self.vertical == "top" else y >= home.bottom - CORNER_PX
            at_x = x <= home.x + 1.5 if self.horizontal == "left" else x >= home.right - 1.5
            at_y = y <= home.y + 1.5 if self.vertical == "top" else y >= home.bottom - 1.5
            return near_x and near_y and (at_x or at_y)

        home = next((m for m in monitors if _contains(m, pointer)), None)
        if home is None:
            return False
        near_x = x <= home.x + CORNER_PX if self.horizontal == "left" else x >= home.right - CORNER_PX
        near_y = y <= home.y + CORNER_PX if self.vertical == "top" else y >= home.bottom - CORNER_PX
        if not (near_x and near_y):
            return False
        return any(
            not any(_contains(m, beyond) for m in monitors)
            for beyond in ((x + (-1 if self.horizontal == "left" else 1), y), (x, y + (-1 if self.vertical == "top" else 1)))
        )
