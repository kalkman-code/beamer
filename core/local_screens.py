"""Proportional landings and resistance between touching displays on one computer."""

from dataclasses import dataclass
import math
import time
from typing import Optional, Tuple

from core import display_peers, return_edge


@dataclass(frozen=True)
class LocalOutcome(return_edge.Outcome):
    """Own-display crossing outcome extending Outcome with exact seam coordinates and target display."""

    seam_position: Optional[Tuple[float, float]] = None
    target_display: Optional[str] = None


class LocalScreens:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.reset()

    def reset(self):
        self._key = None
        self._travel = 0.0
        self._last_at = None

    def feed(self, monitors, pointer, dx, dy, *, enabled=False, resistance_px=120,
             hold=False, paused=False, dragging=False, bypass_while_dragging=True,
             seam_distance=None, centre_landing=None):
        """Evaluate a physical move from `pointer`, before the OS applies it.

        HOLD and CROSS carry an absolute local position to apply instead of the move, plus
        `seam_position` on the source display's seam edge so visual effects anchor at the
        pointer's actual crossing coordinate rather than the edge midpoint.
        CROSS never changes input ownership. Injected or remotely driven events must be
        filtered by the caller; `paused` bypasses both resistance and full-screen hold.
        When `dragging` and `bypass_while_dragging` are both true (and full-screen `hold` is
        not active), window drags pass across own monitor seams without resistance trapping.
        """
        if paused:
            self.reset()
            return LocalOutcome(return_edge.PASS)
        if not all(math.isfinite(value) for value in (*pointer, dx, dy)):
            self.reset()
            return LocalOutcome(return_edge.PASS)
        seam = _first_seam(monitors, pointer, dx, dy)
        if seam is None:
            self.reset()
            return LocalOutcome(return_edge.PASS)
        source_index, target_index, edge, distance, along = seam
        source, target = monitors[source_index], monitors[target_index]
        horizontal = edge in ("left", "right")
        proportional = source.height != target.height if horizontal else source.width != target.width
        low_span = max(source.y, target.y) if horizontal else max(source.x, target.x)
        high_span = min(source.bottom, target.bottom) if horizontal else min(source.right, target.right)
        end_x, end_y = pointer[0] + dx, pointer[1] + dy
        pin = ((_boundary(source, edge), _clamp(end_y, low_span, high_span))
               if horizontal else (_clamp(end_x, low_span, high_span), _boundary(source, edge)))
        seam_along = along if distance > 0.0 else (end_y if horizontal else end_x)
        seam_pos = ((_boundary(source, edge), _clamp(seam_along, low_span, high_span))
                    if horizontal else (_clamp(seam_along, low_span, high_span), _boundary(source, edge)))
        if hold:
            self.reset()
            return LocalOutcome(return_edge.HOLD, position=pin, edge=edge,
                                display=str(source_index), seam_position=seam_pos,
                                target_display=str(target_index))
        if dragging and bypass_while_dragging:
            self.reset()
            return LocalOutcome(return_edge.PASS)
        if not enabled:
            threshold = 0.0
        else:
            try:
                threshold = float(seam_distance(source, target, source_index, target_index)
                                  if seam_distance is not None else resistance_px)
            except (TypeError, ValueError):
                threshold = return_edge.DEFAULT_RESISTANCE_PX
            if not math.isfinite(threshold) or threshold < 0:
                threshold = return_edge.DEFAULT_RESISTANCE_PX
        centre = centre_landing is not None and bool(centre_landing(target, target_index))
        if threshold <= 0.0 and not centre:
            self.reset()
            return LocalOutcome(return_edge.PASS)
        now = self.clock()
        key = (tuple(monitors), source_index, target_index, edge, threshold)
        if self._key != key:
            self.reset()
            self._key = key
        if self._last_at is not None:
            self._travel = max(0.0, self._travel - return_edge.DECAY_PX_PER_SECOND
                               * max(0.0, now - self._last_at))
        self._last_at = now
        outward = max(0.0, abs(dx if horizontal else dy) - distance)
        self._travel += outward
        if self._travel < threshold:
            return LocalOutcome(return_edge.HOLD, self._travel / threshold,
                                position=pin, edge=edge, display=str(source_index),
                                seam_position=seam_pos, target_display=str(target_index))
        # Clear the seam even when the final push only just meets the threshold; otherwise
        # one tiny reverse delta immediately catches the same seam from the other side.
        inset = return_edge.ARRIVAL_GRACE_PX
        if edge == "right":
            end_x = max(end_x, target.x + inset)
        elif edge == "left":
            end_x = min(end_x, target.right - inset)
        elif edge == "bottom":
            end_y = max(end_y, target.y + inset)
        else:
            end_y = min(end_y, target.bottom - inset)
        if proportional:
            # Configured Crossing routes run first; only an ordinary local seam reaches here.
            fraction = return_edge.edge_offset(source, edge, (end_x, end_y))
            if horizontal:
                end_y = round(target.y + fraction * target.height)
            else:
                end_x = round(target.x + fraction * target.width)
        landing = (_clamp(end_x, target.x, target.right), _clamp(end_y, target.y, target.bottom))
        if centre:
            landing = (target.x + target.width // 2, target.y + target.height // 2)
        self.reset()
        return LocalOutcome(return_edge.CROSS, 1.0, position=landing, edge=edge,
                            display=str(source_index), side=return_edge.OPPOSITE[edge],
                            seam_position=seam_pos, target_display=str(target_index))


def _clamp(value, low, high):
    return max(low, min(high, value))


def _boundary(rect, edge):
    return {"left": rect.x, "right": rect.right, "top": rect.y, "bottom": rect.bottom}[edge]


def _first_seam(monitors, pointer, dx, dy):
    x, y = pointer
    source_index = next((index for index, rect in enumerate(monitors)
                         if rect.x <= x < rect.x + rect.width
                         and rect.y <= y < rect.y + rect.height), None)
    if source_index is None:
        return None
    source = monitors[source_index]
    candidates = []
    screens = {str(index): dict(x=rect.x, y=rect.y, w=rect.width, h=rect.height)
               for index, rect in enumerate(monitors)}
    for source_id, target_id, edge, low, high in display_peers.host_contacts(screens):
        if source_id != str(source_index):
            continue
        horizontal = edge in ("left", "right")
        sign = 1 if edge in ("right", "bottom") else -1
        delta = sign * (dx if horizontal else dy)
        if delta <= 0:
            continue
        distance = max(0.0, sign * (_boundary(source, edge) - (x if horizontal else y)))
        if delta <= distance:
            continue
        fraction = distance / delta
        along = y + fraction * dy if horizontal else x + fraction * dx
        if low <= along < high:
            candidates.append((fraction, source_index, int(target_id), edge, distance, along))
    return min(candidates)[1:] if candidates else None
