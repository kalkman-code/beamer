"""The crossing engine: pointer pressure against the outer edge of the Mac desktop.

Pure arithmetic, no AppKit and no Quartz, so it runs under unittest on any machine. bridge.py
feeds it every local mouse movement while the crossing methods are armed and acts on what comes
back; kvm_bridge_app.py reads pressure for the glow. Coordinates are Quartz global points
(top-left origin, the space CGEventGetLocation and CGDisplayBounds share), and `bounds` is the
union of every display as (left, top, right, bottom) with right and bottom exclusive.

Pressure is measured in raw pointer delta units, the same "pixels of travel" the trackpad reports,
and decays at a fixed rate so Resistance changes required travel without scaling the sustained-speed
threshold. That mechanism is what keeps a slow lean against the edge from ever building a switch.
"""

from dataclasses import dataclass
import logging

from core import crossing_resistance, drawn, screen_options
from core import return_edge
from core.settings_catalogue import CONTROL_DEFAULTS

LOGGER = logging.getLogger("Beamer")

EDGES = ("left", "right", "top", "bottom")
CORNERS = ("top_left", "top_right", "bottom_left", "bottom_right")
METHODS = ("shortcut", "edge", "part", "corner", "notch")
NOTCH_STYLES = ("beam", "island")
HAPTIC_FEELS = ("light", "medium", "firm")
HAPTIC_STEPS = ("quarters", "halves", "breakthrough")
GLOW_STYLES = ("glow", "beam")
# The names of tokens.PALETTES, spelled out because this module stays importable without the root.
GLOW_COLOURS = ("signal", "colourful", "ocean", "sunset", "mono")
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}

DEFAULT_CROSSING = {
    "methods": ["shortcut", "edge"],
    "media_policy": "local",
    "home_chord": "ctrl+alt+shift+h",
    "pause_chord": "",
    "shortcut_goes_to": "last",
    "edge": "right",
    "corner": "top_right",
    "resistance_px": CONTROL_DEFAULTS["resistance_px"],
    "haptics": True,
    "glow": True,
    "notch_style": "beam",
    "notch_after_ms": 1200,
    "haptic_feel": "medium",
    "haptic_steps": "quarters",
    "glow_style": "glow",
    "glow_colour": "colourful",
    "block_while_dragging": True,
    # A full-screen app in front holds this Mac's edges. This Mac's own choice, never shared.
    "hold_full_screen": CONTROL_DEFAULTS["hold_full_screen"],
    # Park this Mac's pointer in the middle of the screen it left from when control moves away.
    "centre_pointer_on_leave": CONTROL_DEFAULTS["centre_pointer_on_leave"],
    # Local monitor seams belong to this Mac and are never part of peer settings sync.
    "own_screens_resistance": False,
    crossing_resistance.KEY: crossing_resistance.normalise(None),
    screen_options.LANDING: screen_options.normalise_landing(None),
    "own_screens_resistance_px": 120,
    "own_screens_hold_full_screen": False,
    # "Part of the edge": the thirds of `edge` that cross, as return_edge.PARTS names them.
    "edge_parts": ["middle"],
    # A switch by the shortcut or a menu, not a crossing, plays an arrival around the pointer.
    "shortcut_arrival": True,
    # What that plays: "match" for whatever the crossing style plays, else see effects.SWITCH_STYLES.
    "shortcut_arrival_style": "match",
    "shortcut_colour": "match",
    # How long an effect takes to play through once the pointer crosses: see effects.LENGTHS.
    "effect_length": CONTROL_DEFAULTS["effect_length"],
    "effect_size": CONTROL_DEFAULTS["effect_size"],
    "effect_pace": CONTROL_DEFAULTS["effect_pace"],
    "effect_size_fraction": CONTROL_DEFAULTS["effect_size_fraction"],
    "frame_rate": "display",
    "surprise_style": False,
    "surprise_style_pool": "all",
    "surprise_styles": [],
    "surprise_colour": False,
    "surprise_size": False,
    "surprise_length": False,
    # Sparse per-crossing design overrides over the default above: see core/crossing_designs.py.
    "crossing_designs": {},
    # Unix seconds at the moment this Mac last changed the arrangement -- which
    # edge leads to the PC. Either machine may change it, so when two ends meet
    # holding different answers the newer stamp wins. Never read by the engine;
    # it lives here so it is saved and loaded with the rest of the crossing.
    "arrangement_set_at": 0,
}

DECAY_S = 0.4
DECAY_PX_PER_SECOND = 300.0
CORNER_PX = 8.0
# How close to the last pixel of the desktop counts as touching it. The cursor's reported
# location at an edge is fractional on a Retina display, so an exact comparison misses.
EDGE_TOLERANCE = 1.5
# Pressure below this passes events through untouched: a lean of a pixel or two per event
# would otherwise alternate between pinning and releasing the pointer at the trackpad's rate.
HOLD_MIN_PX = 3.0
DRAG_CAPTURE_GRACE_S = .15
# A file held in a trackpad click-drag cannot re-grip, so it runs out of pad long before
# 120 px of decaying push. Two or three dragged events against the wall still make it deliberate.
CARRY_RESISTANCE_PX = 24.0


def tick_fires(steps, pressure):
    """Whether a quarter tick is felt under `crossing.haptic_steps`, given the pressure it fired at:
    every quarter, only the one at halfway, or none, leaving just the thud at breakthrough."""
    if steps == "quarters":
        return True
    if steps == "halves":
        return min(3, int(4 * pressure + 1e-9)) == 2
    return False


@dataclass
class Step:
    """What the bridge does with one movement event. `hold` means swallow it and warp the
    pointer back to `pin`; `crossed` means hand input to `peer`, the machine the zone leads to,
    arriving at `edge` (that machine's edge) at `offset` along it. `mac_edge` and `region` describe
    the strip being pushed, for the glow, and `via` names the method that owns that strip, so the
    notch can get its own feedback; `pressure` is the fraction of the way to breakthrough."""

    pressure: float = 0.0
    hold: bool = False
    pin: tuple = None
    tick: bool = False
    crossed: bool = False
    edge: str = None
    offset: float = None
    mac_edge: str = None
    region: tuple = None
    via: str = None
    way: str = None
    peer: str = None
    display: str = None
    side: str = None
    source_display: str = None
    arrival_current: object = None
    pass_drag: bool = False


@dataclass(frozen=True)
class Ways:
    """One machine's zones on this Mac (WIRE.md section 8): the kinds in use, the side it is on, the
    thirds of that side and the corner. `peer` is its id, None for an engine built the 1.4.x way."""

    peer: str
    methods: frozenset
    edge: str
    parts: frozenset
    corner: str
    display: str = None
    target_display: str = None
    target_side: str = None
    contact_span: tuple = None
    target_span: tuple = None


def notch_return_span(step, notch_range, bounds, *, enabled=True):
    if not enabled or step.via != "notch" or notch_range is None:
        return None
    left, _top, right, _bottom = bounds
    width = max(1, right - left)
    return [max(0.0, (notch_range[0] - left) / width), min(1.0, (notch_range[1] - left) / width)]


def _proportional_target_span(base_span, target_span, span):
    norm_target = return_edge._normalised_span(target_span)
    if norm_target is None or base_span is None:
        return target_span
    width = base_span[1] - base_span[0]
    if width <= 1e-12:
        return target_span
    ratio = (norm_target[1] - norm_target[0]) / width
    return (
        round(norm_target[0] + (span[0] - base_span[0]) * ratio, 6),
        round(norm_target[0] + (span[1] - base_span[0]) * ratio, 6),
    )


class CrossingEngine:
    def __init__(
        self,
        methods=("shortcut", "edge"),
        edge="right",
        corner="top_right",
        resistance_px=120,
        block_while_dragging=True,
        parts=("middle",),
        ways=None,
        resistance_overrides=None,
        holds=None,
    ):
        if ways is None:
            ways = [Ways(None, frozenset(methods), edge, frozenset(parts), corner)]
        self.ways = list(ways)
        self.holds = tuple(return_edge.normalise_holds(holds))
        self.resistance_px = float(resistance_px)
        self._carrying = False
        self.resistance_overrides = resistance_overrides
        self.block_while_dragging = block_while_dragging
        # Outside reset(): a click while the pointer lands must not end the grace (keep_grace for a rebuild).
        self._grace_inward = dict.fromkeys(EDGES, 0.0)
        self._grace_at = None
        self._seam_overshoot = False
        self._seam_pin = None
        self._seam_previous = None
        self.reset()

    def start_grace(self, now):
        """The pointer has just landed here from another machine: for ARRIVAL_GRACE_SECONDS no zone
        builds pressure until the pointer has moved ARRIVAL_GRACE_PX back from its edge, as on the PC.
        The hand still moving from the push that brought it here otherwise crossed the zone beside the
        landing, only 14 ms later."""
        self._grace_inward = dict.fromkeys(EDGES, 0.0)
        self._grace_at = now

    def keep_grace(self, previous):
        """An engine built to replace `previous` (a link up, a settings save) keeps its grace."""
        self._grace_inward = dict(previous._grace_inward)
        self._grace_at = previous._grace_at

    @classmethod
    def from_config(cls, crossing):
        return cls(
            methods=crossing["methods"],
            edge=crossing["edge"],
            corner=crossing["corner"],
            resistance_px=crossing["resistance_px"],
            block_while_dragging=crossing["block_while_dragging"],
            parts=crossing.get("edge_parts", ("middle",)),
            holds=return_edge.normalise_holds(crossing=crossing),
        )

    @classmethod
    def from_zones(cls, crossing, zones, peers, *, holds=None):
        """An engine for every zone in use that leads to one of `peers` (settings entries, each with
        its `id` and `side`): the machines this Mac can send to now. A machine with no side keeps its
        corner and the notch, which do not need one."""
        sides = {entry.get("id"): entry.get("side") for entry in peers
                 if entry.get("id") and entry.get("in_use", True) is True}
        resolved_holds = return_edge.normalise_holds(holds, zones=zones, crossing=crossing)
        found = {}

        def record(peer, display, edge, kind, *, parts=("middle",), corner="top_right",
                   target_display=None, target_side=None, contact_span=None, target_span=None):
            norm_contact = return_edge.normalise_contact_span(contact_span) if contact_span is not None else None
            norm_target = return_edge._normalised_span(target_span)
            corner_key = corner if kind == "corner" else None
            parts_key = tuple(parts) if kind == "part" else None
            key = (peer, display, edge, corner_key, parts_key, target_display, norm_contact, norm_target)
            held = found.setdefault(key, {
                "methods": set(), "parts": tuple(parts), "corner": corner,
                "target_display": target_display, "target_side": target_side,
                "contact_span": norm_contact, "target_span": norm_target,
            })
            held["methods"].add(kind)

        for zone in zones:
            if not isinstance(zone, dict) or zone.get("off") is True or return_edge.is_hold_zone(zone):
                continue
            peer = zone.get("peer")
            if peer not in sides:
                continue
            display = zone.get("display")
            kind = zone.get("kind")
            edge = zone.get("side")
            if edge is None:
                edge = zone.get("edge") if kind == "corner" and zone.get("edge") in EDGES else sides[peer]
            contact_span = return_edge.normalise_contact_span(zone.get("contact_span"))
            if "contact_span" in zone and contact_span is None:
                continue
            target_span = return_edge._normalised_span(zone.get("target_span"))
            target_display = zone.get("target_display")
            target_side = zone.get("target_side")
            if kind in ("edge", "part") and edge not in EDGES:
                continue
            if kind == "edge":
                unconditional_gaps = [
                    list(h["contact_span"]) for h in resolved_holds
                    if h["kind"] == "edge" and h["side"] == edge
                    and (h["display"] is None or h["display"] == display)
                ]
                if unconditional_gaps:
                    base_span = list(contact_span) if contact_span is not None else [0.0, 1.0]
                    for span in drawn.cut(base_span, unconditional_gaps):
                        record(peer, display, edge, "edge", target_display=target_display,
                               target_side=target_side, contact_span=tuple(span),
                               target_span=_proportional_target_span(base_span, target_span, span))
                else:
                    record(peer, display, edge, "edge", target_display=target_display,
                           target_side=target_side, contact_span=contact_span, target_span=target_span)
            elif kind == "part":
                valid_parts = tuple(part for part in zone.get("parts") or () if part in return_edge.PARTS)
                if not valid_parts:
                    continue
                unconditional_gaps = [
                    list(h["contact_span"]) for h in resolved_holds
                    if h["kind"] == "edge" and h["side"] == edge
                    and (h["display"] is None or h["display"] == display)
                ]
                if unconditional_gaps:
                    if contact_span is not None:
                        base_span = list(contact_span)
                        for span in drawn.cut(base_span, unconditional_gaps):
                            if any(drawn.overlaps(span, drawn.third_span(part)) for part in valid_parts):
                                record(peer, display, edge, "part", parts=valid_parts,
                                       target_display=target_display, target_side=target_side,
                                       contact_span=tuple(span),
                                       target_span=_proportional_target_span(base_span, target_span, span))
                    else:
                        for part in valid_parts:
                            for span in drawn.cut(drawn.third_span(part), unconditional_gaps):
                                record(peer, display, edge, "part", parts=(part,),
                                       target_display=target_display, target_side=target_side,
                                       contact_span=tuple(span), target_span=target_span)
                else:
                    record(peer, display, edge, "part", parts=valid_parts,
                           target_display=target_display, target_side=target_side,
                           contact_span=contact_span, target_span=target_span)
            elif kind == "corner":
                corner_name = zone.get("corner")
                if corner_name not in CORNERS:
                    continue
                corner_edges = corner_name.split("_")
                if any((h["display"] is None or h["display"] == display)
                       and ((h["kind"] == "corner" and h["corner"] == corner_name)
                            or (h["kind"] == "edge" and h["side"] in corner_edges
                                and corner_name in h.get("corners", ())))
                       for h in resolved_holds):
                    continue
                record(peer, display, edge, "corner", corner=corner_name,
                       target_display=target_display, target_side=target_side,
                       contact_span=contact_span, target_span=target_span)
            elif kind == "notch":
                if any(h["kind"] == "notch" and (h["display"] is None or display is None or h["display"] == display)
                       for h in resolved_holds):
                    continue
                record(peer, display, edge, "notch", target_display=target_display,
                       target_side=target_side, contact_span=contact_span, target_span=target_span)
        ways = [Ways(peer, frozenset(held["methods"]), edge if edge in EDGES else "right",
                     frozenset(held["parts"]), held["corner"], display, held["target_display"],
                     held["target_side"], held["contact_span"], held["target_span"])
                for (peer, display, edge, _corner, _parts, _target_display, _contact_span, _target_span), held
                in found.items() if held["methods"]]
        return cls(resistance_px=crossing["resistance_px"], block_while_dragging=crossing["block_while_dragging"],
                   ways=ways, resistance_overrides=crossing.get(crossing_resistance.KEY),
                   holds=resolved_holds)

    def _way_armed(self, way):
        boundary = way.methods & {"edge", "part", "corner", "notch"}
        if not boundary:
            return False
        norm_contact = (return_edge.normalise_contact_span(way.contact_span)
                        if way.contact_span is not None else None)
        if way.contact_span is not None and norm_contact is None:
            return False
        if "notch" in boundary:
            if not any(h["kind"] == "notch" and (h["display"] is None or h["display"] == way.display)
                       for h in self.holds):
                return True
        if "corner" in boundary and way.corner in CORNERS:
            corner_edges = way.corner.split("_")
            if not any((h["display"] is None or h["display"] == way.display)
                       and ((h["kind"] == "corner" and h["corner"] == way.corner)
                            or (h["kind"] == "edge" and h["side"] in corner_edges
                                and way.corner in h.get("corners", ())))
                       for h in self.holds):
                return True
        if "edge" in boundary and way.edge in EDGES:
            gaps = [list(h["contact_span"]) for h in self.holds
                    if h["kind"] == "edge" and h["side"] == way.edge
                    and (h["display"] is None or h["display"] == way.display)]
            base = list(norm_contact) if norm_contact is not None else [0.0, 1.0]
            if drawn.cut(base, gaps):
                return True
        if "part" in boundary and way.edge in EDGES:
            gaps = [list(h["contact_span"]) for h in self.holds
                    if h["kind"] == "edge" and h["side"] == way.edge
                    and (h["display"] is None or h["display"] == way.display)]
            for part in way.parts:
                if part not in return_edge.PARTS:
                    continue
                third = drawn.third_span(part)
                if norm_contact is not None:
                    low, high = max(third[0], norm_contact[0]), min(third[1], norm_contact[1])
                    if high - low <= drawn.MIN_SPAN:
                        continue
                    piece = [low, high]
                else:
                    piece = third
                if drawn.cut(piece, gaps):
                    return True
        return False

    @property
    def armed(self):
        return any(self._way_armed(way) for way in self.ways)

    @property
    def peers(self):
        """The machines this engine's zones lead to."""
        return {way.peer for way in self.ways if self._way_armed(way) or "shortcut" in way.methods}

    # The one machine's settings, for an engine built the 1.4.x way.
    @property
    def methods(self):
        return self.ways[0].methods if self.ways else frozenset()

    @property
    def edge(self):
        return self.ways[0].edge if self.ways else "right"

    @property
    def parts(self):
        return self.ways[0].parts if self.ways else frozenset()

    @property
    def corner(self):
        return self.ways[0].corner if self.ways else "top_right"

    def reset(self):
        self._clear_drag_capture()
        self.touching = False
        self.pressure = 0.0
        self.pin = None
        self.mac_edge = None
        self.region = None
        self._quarter_reached = 0
        self._peer = None
        self._selected_way = None
        self._last_at = None
        self._last_x = None
        self._last_y = None

    def _clear_drag_capture(self):
        self._drag_capture_contact = None
        self._drag_capture_since = None
        self._drag_capture_expired = False
        self._drag_capture_push = 0.0
        self._pending_file_cross = None

    def take_pending_file_cross(self):
        """Finder has identified the drag. Use the push already measured by the event tap."""
        step = self._pending_file_cross
        if step is not None:
            self.reset()
        return step

    def pressure_at(self, now):
        """Pressure as a fraction, decayed to `now` without recording anything — for the glow,
        which has to keep fading after the last event arrives."""
        if self._wall() <= 0 or self._last_at is None:
            return 0.0
        remaining = self.pressure - (0.0 if self._carrying else self._decay(now - self._last_at))
        return max(0.0, min(1.0, remaining / self._wall()))

    def feed(self, x, y, dx, dy, bounds, now, notch_range=None, dragging=False, displays=None, ready=None,
             capture_pending=None, carrying=False):
        """`displays` is each display's (left, top, right, bottom), which Part of the edge measures
        its thirds along; without them it measures along `bounds`. `ready(peer)` says whether a
        machine can take input now: one that cannot has no wall. `carrying` is a file drag held at
        the edge: it crosses at CARRY_RESISTANCE_PX and its push does not decay."""
        self._carrying = carrying
        if self._last_at is not None and not carrying:
            self.pressure = max(0.0, self.pressure - self._decay(now - self._last_at))
        self._last_at = now
        previous_x, previous_y = self._last_x, self._last_y
        self._last_x, self._last_y = x, y
        if self._grace_at is not None:
            if now - self._grace_at >= return_edge.ARRIVAL_GRACE_SECONDS:
                self._grace_at = None
            else:
                for edge, inward in (("left", dx), ("right", -dx), ("top", dy), ("bottom", -dy)):
                    if inward > 0:
                        self._grace_inward[edge] += inward
        self._seam_overshoot = False
        self._seam_pin = None
        target = self._target(x, y, bounds, notch_range, displays, ready=ready,
                              previous=(previous_x, previous_y), delta=(dx, dy))
        # Whether the pointer is at an armed region at all, whatever the pressure: a slow push
        # drains to nothing between events and releases, but is still against the edge.
        self.touching = target is not None
        if target is None:
            self._clear_drag_capture()
            return self._release()
        mac_edge, region, diagonal, via, peer = target
        if self._seam_overshoot and previous_x is None and self._seam_previous is not None:
            previous_x, previous_y = self._seam_previous
        if via == "corner" and self._selected_way and self._selected_way.display is not None:
            vertical, horizontal = self._selected_way.corner.split("_")
            out_x = -dx if horizontal == "left" else dx
            out_y = -dy if vertical == "top" else dy
            outward = (out_x * out_x + out_y * out_y) ** 0.5 if out_x > 0 and out_y > 0 else 0.0
            inward = (min(0.0, out_x) ** 2 + min(0.0, out_y) ** 2) ** 0.5
        else:
            outward, inward = self._push(mac_edge, diagonal, x, y, dx, dy,
                                         previous_x, previous_y, self._push_box)
        if via == "corner" and outward <= 0.0:
            # A straight push in the corner's box is still a push on the edge it sits on, as on the PC.
            edge_target = self._target(x, y, bounds, notch_range, displays, corner=False, ready=ready,
                                       previous=(previous_x, previous_y))
            if edge_target is not None:
                mac_edge, region, diagonal, via, peer = edge_target
                outward, inward = self._push(mac_edge, diagonal, x, y, dx, dy, previous_x, previous_y, self._push_box)
        if self._grace_at is not None and self._grace_inward.get(mac_edge, 0.0) < return_edge.ARRIVAL_GRACE_PX:
            self._clear_drag_capture()
            return self._release()
        protected = dragging and self.block_while_dragging and not carrying
        drag_pin = self._drag_pin(self._seam_pin or (x, y), self._push_box) if dragging else None
        contact = (peer, mac_edge, self._selected_way.display if self._selected_way else None)
        if capture_pending is not None and capture_pending(peer):
            since = self._drag_capture_since
            if contact != self._drag_capture_contact or since is None:
                self._clear_drag_capture()
                since = now
                self._drag_capture_contact, self._drag_capture_since = contact, since
                LOGGER.info("Native file drag Mac first left-drag edge contact: edge=%s display=%s",
                            mac_edge, contact[2])
            if protected or now - since < DRAG_CAPTURE_GRACE_S:
                self._drag_capture_push = max(0.0, self._drag_capture_push + outward - inward)
                wall = min(self.resistance_px, CARRY_RESISTANCE_PX)
                self._pending_file_cross = (
                    self._cross_step(bounds, displays, mac_edge, region, via, peer, drag_pin)
                    if self._drag_capture_push > 0 and self._drag_capture_push >= wall else None)
                return self._pass_drag(drag_pin)
            if not self._drag_capture_expired:
                LOGGER.info("Native file drag Mac capture grace expired: edge=%s elapsed_ms=%.1f",
                            mac_edge, (now - since) * 1000)
                self._drag_capture_expired = True
            self._drag_capture_push = 0.0
            self._pending_file_cross = None
        else:
            capture_push = self._drag_capture_push if carrying and contact == self._drag_capture_contact else 0.0
            self._clear_drag_capture()
            if capture_push:
                self.pressure = capture_push
                self._peer = peer
        if protected:
            return self._pass_drag(drag_pin)
        if self._peer is not None and peer != self._peer:
            # Pressure built against one machine's zone is not a push on another's beside it.
            self.pressure = 0.0
            self.pin = None
            self._quarter_reached = 0
        self._peer = peer
        before = self.pressure
        self.pressure = max(0.0, self.pressure + outward - inward)
        if self.pressure <= 0.0:
            return self._pass_drag(drag_pin) if carrying and dragging else self._release()
        if self.pin is None:
            self.pin = drag_pin or self._seam_pin or (self._pin_point(x, y, self._push_box)
                                                     if self._seam_overshoot else (x, y))
        self.mac_edge = mac_edge
        self.region = region

        if (outward > 0.0 or carrying and inward == 0.0) and self.pressure >= self._wall():
            step = self._cross_step(bounds, displays, mac_edge, region, via, peer, self.pin)
            self.reset()
            return step
        # Ticks are counted against the highest quarter this push has reached, not the
        # previous reading: decay between two events can drop the reading back under a
        # boundary, and comparing readings would then fire the same tick twice.
        quarter = self._quarter(self.pressure)
        tick = quarter > self._quarter_reached
        self._quarter_reached = max(self._quarter_reached, quarter)
        # Never swallow the hand pulling back from a wall. Even a small inward
        # delta must be able to move the pointer clear of the edge tolerance.
        holding = carrying and dragging or (outward > 0 and (before >= HOLD_MIN_PX or self._seam_overshoot))
        if holding:
            self._last_x, self._last_y = self.pin
        return Step(
            pressure=self._fraction(self.pressure),
            hold=holding,
            pin=self.pin,
            tick=tick,
            mac_edge=mac_edge,
            region=region,
            via=via,
            way=self._design_way(via, mac_edge, self.pin),
            peer=peer,
        )

    def _pass_drag(self, pin):
        self._release()
        self._last_x, self._last_y = pin
        return Step(pin=pin, pass_drag=True)

    def _cross_step(self, bounds, displays, mac_edge, region, via, peer, pin):
        way = self._selected_way
        display = way.display if way else None
        source_bounds = bounds
        if isinstance(display, str) and display.isdigit() and int(display) < len(displays or ()):
            source_bounds = displays[int(display)]
        edge = OPPOSITE[mac_edge]
        return Step(
            pressure=1.0,
            crossed=True,
            pin=pin,
            edge=edge,
            offset=self._landing_offset(self._offset(mac_edge, pin, source_bounds), way),
            mac_edge=mac_edge,
            region=region,
            via=via,
            way=self._design_way(via, mac_edge, pin),
            peer=peer,
            display=way.target_display if way else None,
            side=(way.target_side or edge) if way and way.target_display else None,
            source_display=display,
        )

    def _design_way(self, via, edge, point):
        way = self._selected_way
        if way is None or way.peer is None:
            return None
        if via == "notch":
            return "notch"
        if via == "corner":
            return f"corner:{way.corner}"
        if "part" in way.methods:
            part = return_edge.part_of(self._offset(edge, point, self._push_box))
            if not way.parts or part in way.parts:
                return f"part:{way.edge}:{part}"
        if "edge" in way.methods:
            return f"edge:{way.edge}"
        return None

    @staticmethod
    def arrival_point(edge, offset, bounds, inset=2.0, displays=None, display=None, side=None, center=False):
        """Where the pointer lands when input comes home through a Mac `edge`, `offset` of the
        way along it, a couple of points inside so the arrival itself is not already a push. With
        `displays`, on the display return_edge.landing_monitor picks, so a staggered or stacked
        arrangement never lands it in a gap or on the wrong display. When `center` is True, lands
        at the centre of that destination display (or `bounds` when no displays are given)."""
        left, top, right, bottom = bounds
        offset = max(0.0, min(1.0, float(offset))) if offset is not None else 0.5
        along_side = edge in ("left", "right")
        if displays:
            rects = [return_edge.Rect(d[0], d[1], d[2] - d[0], d[3] - d[1]) for d in displays]
            if (isinstance(display, str) and display.isdigit() and int(display) < len(displays)
                    and (side in EDGES or center)):
                owner = displays[int(display)]
                if side in EDGES:
                    edge = side
                left, top, right, bottom = owner
                along = top + offset * (bottom - 1 - top) if edge in ("left", "right") else left + offset * (right - 1 - left)
            elif edge in EDGES:
                # The fraction is of the whole edge, as on the PC (return_edge.arrival_position): laid
                # across the one display it lands on, it put the pointer up to a display's width off.
                along = top + offset * (bottom - 1 - top) if along_side else left + offset * (right - 1 - left)
                owner = displays[rects.index(return_edge.landing_monitor(rects, edge, along))]
                left, top, right, bottom = owner
            else:
                owner = displays[0]
                left, top, right, bottom = owner
                along = (top + bottom - 1) / 2.0
        else:
            along = top + offset * (bottom - 1 - top) if along_side else left + offset * (right - 1 - left)
        if center:
            cx = min(max(left + (right - left) / 2.0, left), max(left, right - 1))
            cy = min(max(top + (bottom - top) / 2.0, top), max(top, bottom - 1))
            return (cx, cy)
        # Clear of both ends, as on the PC (return_edge.LANDING_CLEAR_PX): at an end the pointer sat on
        # the edge beside it, and the hand still moving crossed that edge to its machine.
        low, high = (top, bottom - 1) if edge in ("left", "right") else (left, right - 1)
        clear = return_edge.LANDING_CLEAR_PX if high - low > 2 * return_edge.LANDING_CLEAR_PX else 0
        cleared = min(max(along, low + clear), high - clear)
        beyond = {"left": (left - 1, cleared), "right": (right, cleared),
                  "top": (cleared, top - 1), "bottom": (cleared, bottom)}[edge]
        if displays and any(d[0] <= beyond[0] < d[2] and d[1] <= beyond[1] < d[3] for d in displays):
            # Moved in along a staggered neighbour's seam: the wall is the exposed end itself.
            cleared = min(max(along, low), high)
        along = cleared
        if edge in ("left", "right"):
            return (left + inset if edge == "left" else right - 1 - inset, along)
        return (along, top + inset if edge == "top" else bottom - 1 - inset)

    @staticmethod
    def notch_arrival_point(notch_range, depth, bounds, displays=None):
        """Where input coming home through the notch lands: the middle of the notch's span, just below
        it, through the same top-edge landing as any arrival."""
        left, _top, right, _bottom = bounds
        offset = ((notch_range[0] + notch_range[1]) / 2 - left) / max(1, right - 1 - left)
        return CrossingEngine.arrival_point("top", offset, bounds, inset=depth + 2.0, displays=displays)

    def _decay(self, elapsed):
        if elapsed <= 0 or self._wall() <= 0:
            return 0.0
        return DECAY_PX_PER_SECOND * elapsed

    def _release(self):
        self.pressure = 0.0
        self.pin = None
        self.mac_edge = None
        self.region = None
        self._quarter_reached = 0
        self._peer = None
        self._selected_way = None
        return Step()

    def _wall(self):
        # The glow and ticks fill against the push that crosses, including when carrying a file.
        way = self._selected_way
        threshold = (crossing_resistance.distance(self.resistance_overrides, way.display, way.peer,
                                                  way.target_display, self.resistance_px)
                     if way is not None else self.resistance_px)
        return min(threshold, CARRY_RESISTANCE_PX) if self._carrying else threshold

    def _fraction(self, pressure):
        if self._wall() <= 0:
            return 0.0
        return max(0.0, min(1.0, pressure / self._wall()))

    def _quarter(self, pressure):
        if self._wall() <= 0:
            return 0
        return min(3, int(4 * pressure / self._wall()))

    def _target(self, x, y, bounds, notch_range, displays=None, corner=True, ready=None,
                previous=None, delta=(0.0, 0.0)):
        """Which armed region the pointer is touching, as (mac_edge, region, diagonal, method, peer).
        Every machine's corners are checked first, then edges, then thirds, then the notch (WIRE.md
        section 8): a corner wins over the edge it sits on, since its box is inside that edge's strip.
        `ready(peer)`, when given, leaves out the zones of machines that cannot take input now."""
        ways = [way for way in self.ways if ready is None or ready(way.peer)]
        display_frames = {str(index): frame for index, frame in enumerate(displays or ())}
        left, top, right, bottom = bounds
        x_max, y_max = right - 1, bottom - 1
        at = {
            "left": x <= left + EDGE_TOLERANCE,
            "right": x >= x_max - EDGE_TOLERANCE,
            "top": y <= top + EDGE_TOLERANCE,
            "bottom": y >= y_max - EDGE_TOLERANCE,
        }
        own = next((d for d in displays or () if d[0] <= x < d[2] and d[1] <= y < d[3]), None)
        edge_box = {}
        for edge in {way.edge for way in ways if way.methods & {"edge", "part"}}:
            edge_box[edge] = bounds
            if own is not None and not at[edge] and self._exposed(edge, x, y, own, displays):
                # The edge of a display that stops short of the desktop's, with nothing beyond it: a
                # wall all the same, as on the PC. Against the whole desktop it could never be reached.
                at[edge] = True
                edge_box[edge] = own
        # What the push is measured against: the display's own edge when that is the wall.
        self._push_box = bounds
        previous_point = previous if previous and previous[0] is not None and previous[1] is not None else None
        for way in ways if corner else ():
            if "corner" not in way.methods:
                continue
            vertical, horizontal = way.corner.split("_")
            screen = display_frames.get(way.display) if way.display is not None else None
            if way.display is not None and screen is None:
                continue
            if screen is not None:
                sx, sy, sr, sb = screen
                if sx <= x < sr and sy <= y < sb:
                    near_x = x <= sx + CORNER_PX if horizontal == "left" else x >= sr - CORNER_PX
                    near_y = y <= sy + CORNER_PX if vertical == "top" else y >= sb - CORNER_PX
                    at_x = x <= sx + EDGE_TOLERANCE if horizontal == "left" else x >= sr - 1 - EDGE_TOLERANCE
                    at_y = y <= sy + EDGE_TOLERANCE if vertical == "top" else y >= sb - 1 - EDGE_TOLERANCE
                    if near_x and near_y and (at_x or at_y):
                        if self._is_held("corner", (x, y), edge=way.edge, corner=way.corner,
                                         way_display=way.display, screen=screen, own=own,
                                         bounds=bounds, display_frames=display_frames):
                            continue
                        box_x = sx if horizontal == "left" else sr - CORNER_PX
                        box_y = sy if vertical == "top" else sb - CORNER_PX
                        self._push_box = screen
                        self._selected_way = way
                        return horizontal, (box_x, box_y, CORNER_PX, CORNER_PX), vertical, "corner", way.peer
                prior = previous_point
                if prior is None:
                    candidate = (x - delta[0], y - delta[1])
                    if not (x < sx or x >= sr or y < sy or y >= sb):
                        continue
                    prior = candidate
                px, py = prior
                in_corner = (sx <= px < sr and sy <= py < sb
                             and (px <= sx + CORNER_PX if horizontal == "left" else px >= sr - CORNER_PX)
                             and (py <= sy + CORNER_PX if vertical == "top" else py >= sb - CORNER_PX))
                crossed_x = px < sr <= x if horizontal == "right" else x < sx <= px
                crossed_y = py < sb <= y if vertical == "bottom" else y < sy <= py
                if in_corner and (crossed_x or crossed_y):
                    box_x = sx if horizontal == "left" else sr - CORNER_PX
                    box_y = sy if vertical == "top" else sb - CORNER_PX
                    fractions = []
                    if crossed_x:
                        wall_x = sx if horizontal == "left" else sr
                        fractions.append((wall_x - px) / (x - px))
                    if crossed_y:
                        wall_y = sy if vertical == "top" else sb
                        fractions.append((wall_y - py) / (y - py))
                    fraction = min(fractions)
                    hit_x, hit_y = px + fraction * (x - px), py + fraction * (y - py)
                    pin_x = min(max(hit_x, sx), sr - 1)
                    pin_y = min(max(hit_y, sy), sb - 1)
                    if self._is_held("corner", (pin_x, pin_y), edge=way.edge, corner=way.corner,
                                     way_display=way.display, screen=screen, own=own,
                                     bounds=bounds, display_frames=display_frames):
                        continue
                    self._seam_overshoot = True
                    self._seam_pin = (pin_x, pin_y)
                    self._seam_previous = prior
                    self._push_box = screen
                    self._selected_way = way
                    return horizontal, (box_x, box_y, CORNER_PX, CORNER_PX), vertical, "corner", way.peer
                continue
            near_x = x <= left + CORNER_PX if horizontal == "left" else x >= x_max - CORNER_PX
            near_y = y <= top + CORNER_PX if vertical == "top" else y >= y_max - CORNER_PX
            if near_x and near_y and (at[horizontal] or at[vertical]):
                if self._is_held("corner", (x, y), edge=way.edge, corner=way.corner,
                                 way_display=way.display, screen=screen, own=own,
                                 bounds=bounds, display_frames=display_frames):
                    continue
                box_x = left if horizontal == "left" else x_max - CORNER_PX + 1
                box_y = top if vertical == "top" else y_max - CORNER_PX + 1
                self._selected_way = way
                return horizontal, (box_x, box_y, CORNER_PX, CORNER_PX), vertical, "corner", way.peer
        for way in ways:
            screen = display_frames.get(way.display) if way.display is not None else None
            if way.display is not None and screen is None:
                continue
            edge_at = at[way.edge]
            overshot_pin = None
            if screen is not None:
                sx, sy, sr, sb = screen
                edge_at = (sx <= x < sr and sy <= y < sb and {
                    "left": x <= sx + EDGE_TOLERANCE,
                    "right": x >= sr - 1 - EDGE_TOLERANCE,
                    "top": y <= sy + EDGE_TOLERANCE,
                    "bottom": y >= sb - 1 - EDGE_TOLERANCE,
                }[way.edge])
                overshot_pin = self._overshot_edge(way.edge, previous, (x, y), delta, screen)
                edge_at = edge_at or overshot_pin is not None
            if "edge" in way.methods and edge_at:
                point = overshot_pin or (x, y)
                if not self._within_contact(way, point, screen, bounds):
                    continue
                if self._is_held("edge", point, edge=way.edge, way_display=way.display,
                                 screen=screen, own=own, bounds=edge_box.get(way.edge, bounds),
                                 display_frames=display_frames):
                    continue
                if screen is not None and overshot_pin is not None:
                    self._seam_overshoot = True
                    self._seam_pin = overshot_pin
                    self._seam_previous = (previous if previous[0] is not None else
                                           (x - delta[0], y - delta[1]))
                self._push_box = screen or edge_box[way.edge]
                self._selected_way = way
                return way.edge, self._strip(way.edge, self._push_box), None, "edge", way.peer
        for way in ways:
            screen = display_frames.get(way.display) if way.display is not None else None
            if way.display is not None and screen is None:
                continue
            edge_at = at[way.edge]
            overshot_pin = None
            if screen is not None:
                sx, sy, sr, sb = screen
                edge_at = (sx <= x < sr and sy <= y < sb and {
                    "left": x <= sx + EDGE_TOLERANCE,
                    "right": x >= sr - 1 - EDGE_TOLERANCE,
                    "top": y <= sy + EDGE_TOLERANCE,
                    "bottom": y >= sb - 1 - EDGE_TOLERANCE,
                }[way.edge])
                overshot_pin = self._overshot_edge(way.edge, previous, (x, y), delta, screen)
                edge_at = edge_at or overshot_pin is not None
            if "part" in way.methods and edge_at:
                # The thirds are the pointer's own display's, as the PC measures them: along the whole
                # desktop, a short display beside a tall one could hold none of the middle third.
                local_bounds = screen or own or bounds
                point = overshot_pin or (x, y)
                if not self._within_contact(way, point, screen, bounds):
                    continue
                if self._is_held("part", point, edge=way.edge, way_display=way.display,
                                 screen=screen, own=own, bounds=local_bounds,
                                 display_frames=display_frames):
                    continue
                part = return_edge.part_of(self._offset(way.edge, point, local_bounds))
                if part in way.parts:
                    if screen is not None and overshot_pin is not None:
                        self._seam_overshoot = True
                        self._seam_pin = overshot_pin
                        self._seam_previous = (previous if previous[0] is not None else
                                               (x - delta[0], y - delta[1]))
                    self._push_box = local_bounds
                    self._selected_way = way
                    return way.edge, self._part_strip(way.edge, local_bounds, part), None, "edge", way.peer
        for way in ways:
            if "notch" in way.methods and notch_range is not None and at["top"]:
                if way.display is not None:
                    screen = display_frames.get(way.display)
                    if screen is None or not (screen[0] <= x < screen[2] and screen[1] <= y < screen[3]):
                        continue
                notch_left, notch_right = notch_range
                if notch_left <= x <= notch_right:
                    if self._is_held("notch", (x, y), way_display=way.display,
                                     screen=display_frames.get(way.display) if way.display is not None else None,
                                     own=own, bounds=bounds, display_frames=display_frames):
                        continue
                    self._selected_way = way
                    return "top", (notch_left, top, notch_right - notch_left, 1), None, "notch", way.peer
        return None

    def _is_held(self, kind, point, *, edge=None, corner=None, way_display=None,
                 screen=None, own=None, bounds=None, display_frames=None):
        if not self.holds:
            return False
        px, py = point
        for hold in self.holds:
            hold_display = hold["display"]
            if hold_display is None:
                hold_box = screen or own or bounds
            elif way_display is not None:
                if hold_display != way_display:
                    continue
                hold_box = screen or bounds
            elif display_frames:
                frame = display_frames.get(hold_display)
                if frame is None or not (frame[0] <= px < frame[2] and frame[1] <= py < frame[3]):
                    continue
                hold_box = frame
            elif hold_display == "0":
                hold_box = bounds
            else:
                continue
            if kind == "notch":
                if hold["kind"] == "notch":
                    return True
            elif kind == "corner":
                if hold["kind"] == "corner" and hold["corner"] == corner:
                    return True
                if (hold["kind"] == "edge" and corner in CORNERS
                        and hold["side"] in corner.split("_")
                        and corner in hold.get("corners", ())):
                    return True
            elif kind in ("edge", "part"):
                if hold["kind"] == "edge" and hold["side"] == edge and hold_box is not None:
                    fraction = self._offset(edge, point, hold_box)
                    low, high = hold["contact_span"]
                    if low <= fraction <= high:
                        return True
        return False

    @classmethod
    def _within_contact(cls, way, point, screen, bounds=None):
        if way.contact_span is None:
            return True
        span = return_edge.normalise_contact_span(way.contact_span)
        if span is None:
            return False
        target = screen or bounds
        if target is None:
            return False
        fraction = cls._offset(way.edge, point, target)
        return span[0] <= fraction <= span[1]

    @staticmethod
    def _landing_offset(offset, way):
        if way is None or way.contact_span is None or way.target_span is None:
            return offset
        low, high = way.contact_span
        target_low, target_high = way.target_span
        ratio = max(0.0, min(1.0, (offset - low) / max(high - low, 1e-12)))
        return round(target_low + ratio * (target_high - target_low), 4)

    def _overshot_edge(self, edge, previous, current, delta, screen):
        if previous is None or previous[0] is None or previous[1] is None:
            previous = (current[0] - delta[0], current[1] - delta[1])
        sx, sy, sr, sb = screen
        px, py = previous
        x, y = current
        delta_x, delta_y = x - px, y - py
        if not (sx <= px < sr and sy <= py < sb):
            return None
        if edge == "right" and sx <= px < sr and delta_x > 0 and x >= sr:
            fraction = (sr - px) / delta_x
        elif edge == "left" and sx <= px < sr and delta_x < 0 and x < sx:
            fraction = (sx - px) / delta_x
        elif edge == "bottom" and sy <= py < sb and delta_y > 0 and y >= sb:
            fraction = (sb - py) / delta_y
        elif edge == "top" and sy <= py < sb and delta_y < 0 and y < sy:
            fraction = (sy - py) / delta_y
        else:
            return None
        along = py + fraction * delta_y if edge in ("left", "right") else px + fraction * delta_x
        low, high = (sy, sb) if edge in ("left", "right") else (sx, sr)
        if not low <= along < high:
            return None
        return ((sx if edge == "left" else sr - 1, along) if edge in ("left", "right")
                else (along, sy if edge == "top" else sb - 1))

    @staticmethod
    def _pin_point(x, y, bounds):
        left, top, right, bottom = bounds
        return min(max(x, left), right - 1), min(max(y, top), bottom - 1)

    @staticmethod
    def _drag_pin(point, bounds):
        # Keep AppKit's drag inside the display so its edge dwell cannot switch Spaces.
        left, top, right, bottom = bounds
        x, y = point
        return min(max(x, left + 1), right - 2), min(max(y, top + 1), bottom - 2)

    @staticmethod
    def _exposed(edge, x, y, own, displays):
        """Whether the pointer is at `own`'s `edge` with no display just beyond it."""
        left, top, right, bottom = own
        near = {
            "left": x <= left + EDGE_TOLERANCE,
            "right": x >= right - 1 - EDGE_TOLERANCE,
            "top": y <= top + EDGE_TOLERANCE,
            "bottom": y >= bottom - 1 - EDGE_TOLERANCE,
        }[edge]
        if not near:
            return False
        beyond = {"left": (left - 1, y), "right": (right, y), "top": (x, top - 1), "bottom": (x, bottom)}[edge]
        return not any(d[0] <= beyond[0] < d[2] and d[1] <= beyond[1] < d[3] for d in displays)

    @classmethod
    def _part_strip(cls, edge, bounds, part):
        """The third of `edge`'s strip that `part` names, which is all the glow lights."""
        x, y, w, h = cls._strip(edge, bounds)
        index = return_edge.PARTS.index(part)
        if edge in ("left", "right"):
            return (x, y + h * index / 3.0, w, h / 3.0)
        return (x + w * index / 3.0, y, w / 3.0, h)

    @staticmethod
    def _strip(edge, bounds):
        left, top, right, bottom = bounds
        if edge == "left":
            return (left, top, 1, bottom - top)
        if edge == "right":
            return (right - 1, top, 1, bottom - top)
        if edge == "top":
            return (left, top, right - left, 1)
        return (left, bottom - 1, right - left, 1)

    def _push(self, mac_edge, diagonal, x, y, dx, dy, previous_x, previous_y, bounds):
        """Outward and inward travel for this event. Against a flat edge the OS has already
        clamped the location, so the delta itself is the push once the pointer is there; on the
        event that first reaches the edge only the overshoot past it counts, so a pointer that
        merely arrives at the edge does not start with a head of pressure it never earned."""
        left, top, right, bottom = bounds
        out_x = self._axis(mac_edge, x, dx, previous_x, left, right - 1)
        if diagonal is None:
            out = out_x if mac_edge in ("left", "right") else self._axis(mac_edge, y, dy, previous_y, top, bottom - 1)
            return max(0.0, out), max(0.0, -out)
        out_y = self._axis(diagonal, y, dy, previous_y, top, bottom - 1)
        if out_x > 0 and out_y > 0:
            return (out_x * out_x + out_y * out_y) ** 0.5, 0.0
        inward = (min(0.0, out_x) ** 2 + min(0.0, out_y) ** 2) ** 0.5
        return 0.0, inward

    @staticmethod
    def _axis(edge, position, delta, previous, low, high):
        """Signed outward travel along one axis, positive when moving off the desktop."""
        if edge in ("left", "top"):
            outward = -delta
            if previous is not None and previous > low + EDGE_TOLERANCE:
                outward = min(outward, low - (previous + delta))
        else:
            outward = delta
            if previous is not None and previous < high - EDGE_TOLERANCE:
                outward = min(outward, (previous + delta) - high)
        return outward

    @staticmethod
    def _offset(mac_edge, point, bounds):
        left, top, right, bottom = bounds
        x, y = point
        if mac_edge in ("left", "right"):
            span = bottom - 1 - top
            fraction = (y - top) / span if span > 0 else 0.0
        else:
            span = right - 1 - left
            fraction = (x - left) / span if span > 0 else 0.0
        return round(max(0.0, min(1.0, fraction)), 4)


arrival_point = CrossingEngine.arrival_point
