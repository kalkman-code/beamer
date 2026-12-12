"""A wooden fork, stretched elastic, sharp recoil and a dotted ballistic trail."""

import math

from core.i18n import N_
from .effects import Effect, clamp, ease_out, nearest_edge


DEPART_SECONDS = 0.42
ARRIVE_SECONDS = 0.48
SIGNATURE = "#a95f2b"
INK = "#302017"
WOOD_LIGHT = "#d59548"
ELASTIC = "#d5ac74"
POUCH = "#8b4b27"
PAPER = "#fff4d8"


def _frame(pen, s, arriving=False):
    x, y = s.point.x, s.point.y
    edge = s.edge if arriving else s.region.edge
    notch = getattr(s, "notch", None)
    if s.method == "notch" and notch is not None and edge == "top" and notch.x <= x <= notch.x + notch.w:
        y = notch.y + notch.h + 5.0
    # A Corner departure may land on a peer's ordinary edge. Only rotate an actual corner.
    if arriving:
        if s.method == "switch":
            edge = nearest_edge(x, y, s.screen.w, s.screen.h)
            # The trail reaches 82 points inward and 44 sideways; near a corner it must
            # face diagonally into this display, regardless of the switch's old route edge.
            corner = min(x, s.screen.w - x) <= 90 and min(y, s.screen.h - y) <= 90
        else:
            corner = s.method == "corner" and min(x, s.screen.w - x) <= 8 and min(y, s.screen.h - y) <= 8
        left, top = x < s.screen.w / 2, y < s.screen.h / 2
    else:
        corner = getattr(s.region, "kind", "edge") == "corner"
        name = getattr(s.region, "corner", "top_right")
        left, top = name.endswith("left"), name.startswith("top")
    if corner:
        angle = (-math.pi / 4 if left else math.pi / 4) if top else (-3 * math.pi / 4 if left else 3 * math.pi / 4)
        if s.method != "switch":
            x -= math.sin(angle) * 38
            y += math.cos(angle) * 38
    else:
        angle = {"top": 0, "right": math.pi / 2, "bottom": math.pi, "left": -math.pi / 2}[edge]
    pen.translate(x, y)
    pen.rotate(angle)


def _line(pen, points, colour, width):
    pen.beginPath()
    pen.moveTo(*points[0])
    for point in points[1:]:
        pen.lineTo(*point)
    pen.lineCap = pen.lineJoin = "round"
    pen.strokeStyle, pen.lineWidth = INK, width + 3
    pen.stroke()
    pen.strokeStyle, pen.lineWidth = colour, width
    pen.stroke()


def _oval(pen, x, y, rx, ry, colour):
    pen.save()
    pen.translate(x, y)
    pen.scale(rx, ry)
    pen.beginPath()
    pen.arc(0, 0, 1, 0, math.tau)
    pen.fillStyle = colour
    pen.fill()
    pen.restore()


def _trail_point(u):
    return -44 * u, 8 + 20 * u + 54 * u * u


def _trail(pen, progress, alpha):
    for i in range(9):
        u = (i + 1) / 10
        x, y = _trail_point(u)
        pen.globalAlpha = alpha * clamp((progress - u) * 9)
        _oval(pen, x, y, 3.6, 3.6, INK)
        _oval(pen, x, y, 2.1, 2.1, PAPER)


def _depart(pen, s):
    t = s.since
    if t is not None and t >= DEPART_SECONDS:
        return
    if t is None:
        pressure = clamp(s.pressure)
        pull = 30 if s.reduced else 12 + 35 * pressure * pressure
        tick = getattr(s, "tick", None)
        if tick is not None and not s.reduced:
            pull += 3 * math.exp(-max(0, tick.age) * 16)
        alpha = clamp(pressure * 3)
    else:
        pull = 30 if s.reduced else 8 + 37 * math.exp(-t * 18) * math.cos(t * 38)
        alpha = 1 - ease_out(clamp(t / DEPART_SECONDS))
    pen.save()
    _frame(pen, s)
    pen.globalAlpha = alpha
    _line(pen, [(-34, 12), (-18, 42), (0, 51), (0, 80)], SIGNATURE, 12)
    _line(pen, [(0, 51), (18, 42), (34, 12)], SIGNATURE, 12)
    _line(pen, [(-32, 14), (-16, 40), (-3, 48), (-3, 76)], WOOD_LIGHT, 2)
    pouch_y = 12 + pull
    _line(pen, [(-34, 12), (0, pouch_y), (34, 12)], ELASTIC, 5)
    _oval(pen, 0, pouch_y, 9, 5.5, INK)
    _oval(pen, 0, pouch_y, 7, 3.5, POUCH)
    if not s.reduced and t is not None:
        _trail(pen, ease_out(clamp(t / 0.16)), alpha)
    pen.restore()


def _arrive(pen, s):
    t = s.since
    if t >= ARRIVE_SECONDS:
        return
    alpha = clamp(t / 0.035) * (1 - ease_out(clamp((t - 0.20) / 0.28)))
    progress = 1 if s.reduced else ease_out(clamp(t / 0.19))
    pen.save()
    _frame(pen, s, arriving=True)
    _trail(pen, progress, alpha)
    x, y = _trail_point(progress)
    pen.globalAlpha = alpha
    # An empty chalk ring marks the flight; no bird, face, feathers or projectile character.
    _oval(pen, x, y, 6, 6, INK)
    _oval(pen, x, y, 4.2, 4.2, PAPER)
    _oval(pen, x, y, 2.2, 2.2, INK)
    pen.restore()


EFFECTS = [
    Effect("slingshot", N_("Slingshot"), "medium",
           N_("A wooden fork stretches its elastic, snaps back and leaves a short dotted flight trail."),
           _depart, _arrive, DEPART_SECONDS, ARRIVE_SECONDS),
]

PACKS = {"elastic": (N_("Wood and elastic"), [SIGNATURE, ELASTIC, PAPER])}
