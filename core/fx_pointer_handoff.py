"""Two quiet crossing cues: a boundary filament and a settling pointer shadow."""

from __future__ import annotations

from core.i18n import N_
from .effects import Effect, PREVIEW_POINTER, clamp, nearest_edge


DEPART_SECONDS = 0.38
ARRIVE_SECONDS = 0.42
INK = "#17202b"


def _edge(s, arriving):
    if arriving:
        edge = getattr(s, "edge", None)
        if getattr(s, "method", None) == "switch" or edge not in ("left", "right", "top", "bottom"):
            return nearest_edge(s.point.x, s.point.y, s.screen.w, s.screen.h)
        return edge
    region = getattr(s, "region", None)
    corner = getattr(region, "corner", None)
    if getattr(s, "method", None) == "corner" and corner in (
            "top_left", "top_right", "bottom_left", "bottom_right"):
        return corner.split("_")[1]
    return getattr(region, "edge", "right")


def _towards(edge):
    return {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}[edge]


def _colour(s):
    return s.palette[0] if getattr(s, "palette", None) else "#55d8f4"


def _path(pen, points, colour, width, alpha=1.0):
    pen.save()
    pen.globalAlpha = clamp(alpha)
    pen.lineCap = pen.lineJoin = "round"
    pen.beginPath()
    pen.moveTo(*points[0])
    for point in points[1:]:
        pen.lineTo(*point)
    pen.strokeStyle, pen.lineWidth = INK, width + 2.2
    pen.stroke()
    pen.strokeStyle, pen.lineWidth = colour, width
    pen.stroke()
    pen.restore()


def _circuit(pen, s, arriving):
    edge = _edge(s, arriving)
    nx, ny = _towards(edge)
    nx, ny = -nx, -ny
    x, y = s.point.x, s.point.y
    t = max(0.0, getattr(s, "since", 0.0) or 0.0)
    pressure = clamp(getattr(s, "pressure", 0.0))
    if s.reduced:
        progress, alpha = 1.0, 0.72
    elif arriving:
        progress, alpha = clamp(t / ARRIVE_SECONDS), 1.0 - clamp(t / ARRIVE_SECONDS)
    elif getattr(s, "since", None) is None:
        progress, alpha = max(0.16, pressure), 0.65
    else:
        progress, alpha = 1.0 - clamp(t / DEPART_SECONDS), 1.0 - clamp(t / DEPART_SECONDS)
    reach = 36.0 * (0.24 + 0.76 * progress)
    ex, ey = x + nx * reach, y + ny * reach
    bend = min(20.0, max(6.0, reach * 0.12))
    side_x, side_y = -ny, nx
    def inside(px, py):
        return (max(0.0, min(s.screen.w, px)), max(0.0, min(s.screen.h, py)))

    points = ((x, y), inside(x + nx * reach * 0.34 + side_x * bend,
                             y + ny * reach * 0.34 + side_y * bend),
              inside(x + nx * reach * 0.68 - side_x * bend * 0.45,
                     y + ny * reach * 0.68 - side_y * bend * 0.45), inside(ex, ey))
    if s.reduced:
        ex, ey = x + nx * 18.0, y + ny * 18.0
        points = ((x, y), (ex, ey))
    _path(pen, points, _colour(s), 1.8, alpha)


def _shadow(pen, s, arriving):
    edge = _edge(s, arriving)
    nx, ny = _towards(edge)
    nx, ny = -nx, -ny
    t = max(0.0, getattr(s, "since", 0.0) or 0.0)
    if s.reduced:
        distance, alpha = 0.0, 0.22
    elif arriving:
        settle = clamp(t / ARRIVE_SECONDS)
        distance, alpha = (1.0 - settle) * 46.0, 0.34 * (1.0 - settle)
    elif getattr(s, "since", None) is None:
        distance, alpha = 30.0 + 8.0 * clamp(getattr(s, "pressure", 0.0)), 0.32
    else:
        fade = clamp(t / DEPART_SECONDS)
        distance, alpha = 22.0 * (1.0 - fade), 0.34 * (1.0 - fade)
    pointer_x = s.point.x + nx * distance
    pointer_y = s.point.y + ny * distance
    left = 4.5 - min(x for x, _y in PREVIEW_POINTER) * 22.0
    right = s.screen.w - 4.5 - max(x for x, _y in PREVIEW_POINTER) * 22.0
    top = 4.5 - min(y for _x, y in PREVIEW_POINTER) * 22.0
    bottom = s.screen.h - 4.5 - max(y for _x, y in PREVIEW_POINTER) * 22.0
    pointer_x = max(left, min(right, pointer_x))
    pointer_y = max(top, min(bottom, pointer_y))
    pen.save()
    pen.translate(pointer_x, pointer_y)
    pen.scale(22.0, 22.0)
    pen.globalAlpha = alpha
    pen.lineJoin = "round"
    pen.beginPath()
    for index, (px, py) in enumerate(PREVIEW_POINTER):
        (pen.moveTo if index == 0 else pen.lineTo)(px, py)
    pen.closePath()
    pen.fillStyle = INK if s.dark else "#ffffff"
    pen.fill()
    pen.strokeStyle = _colour(s)
    pen.lineWidth = 0.10
    pen.stroke()
    pen.restore()


def _depart_circuit(pen, s):
    _circuit(pen, s, False)


def _arrive_circuit(pen, s):
    _circuit(pen, s, True)


def _depart_shadow(pen, s):
    _shadow(pen, s, False)


def _arrive_shadow(pen, s):
    _shadow(pen, s, True)


EFFECTS = [
    Effect("circuit_run", N_("Circuit run"), "quiet",
           N_("A fine filament bends through the boundary, then draws itself away."),
           _depart_circuit, _arrive_circuit, DEPART_SECONDS, ARRIVE_SECONDS),
    Effect("shadow_handoff", N_("Shadow handoff"), "quiet",
           N_("A soft echo slips ahead; the ordinary pointer settles into its place."),
           _depart_shadow, _arrive_shadow, DEPART_SECONDS, ARRIVE_SECONDS),
]

PACKS = {}
