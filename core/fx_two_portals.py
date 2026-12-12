"""Linked oval apertures: blue at departure, orange at arrival."""

import math

from core.i18n import N_
from . import effects

BLUE = "#187bcd"
ORANGE = "#d96816"
DEPART_SECONDS = 0.52
ARRIVE_SECONDS = 0.64


def _frame(pen, s, departing):
    x, y = s.point.x, s.point.y
    edge = s.region.edge if departing else s.edge
    corner = s.region.kind == "corner" if departing else (
        min(x, s.screen.w - x) < 12 and min(y, s.screen.h - y) < 12)
    angle = {"top": 0, "right": math.pi / 2, "bottom": math.pi,
             "left": -math.pi / 2}[edge]
    notch = getattr(s, "notch", None)
    if edge == "top" and s.method == "notch" and notch is not None:
        x = effects.clamp(x, notch.x + notch.r + 20, notch.x + notch.w - notch.r - 20)
        y, angle, corner = notch.h + 4, 0, False
    elif corner:
        right, bottom = x > s.screen.w / 2, y > s.screen.h / 2
        x, y = (s.screen.w - 2 if right else 2), (s.screen.h - 2 if bottom else 2)
        angle = {(False, False): -math.pi / 4, (True, False): math.pi / 4,
                 (False, True): -3 * math.pi / 4, (True, True): 3 * math.pi / 4}[(right, bottom)]
    pen.translate(x, y)
    pen.rotate(angle)
    if corner:
        # The diagonal inset keeps the complete energy rim inside both screen edges.
        pen.translate(0, 20)
    return corner


def _oval(pen, rx, ry):
    k = 0.552284749831
    pen.beginPath()
    pen.moveTo(rx, 24)
    pen.bezierCurveTo(rx, 24 + k * ry, k * rx, 24 + ry, 0, 24 + ry)
    pen.bezierCurveTo(-k * rx, 24 + ry, -rx, 24 + k * ry, -rx, 24)
    pen.bezierCurveTo(-rx, 24 - k * ry, -k * rx, 24 - ry, 0, 24 - ry)
    pen.bezierCurveTo(k * rx, 24 - ry, rx, 24 - k * ry, rx, 24)
    pen.closePath()


def _rim_arc(pen, rx, ry, angle, sweep):
    end = angle + sweep
    k = 4 / 3 * math.tan(sweep / 4)
    c0, s0, c1, s1 = math.cos(angle), math.sin(angle), math.cos(end), math.sin(end)
    pen.beginPath()
    pen.moveTo(rx * c0, 24 + ry * s0)
    pen.bezierCurveTo(rx * (c0 - k * s0), 24 + ry * (s0 + k * c0),
                       rx * (c1 + k * s1), 24 + ry * (s1 - k * c1),
                       rx * c1, 24 + ry * s1)


def _portal(pen, s, departing):
    t = s.since
    duration = DEPART_SECONDS if departing else ARRIVE_SECONDS
    charging = departing and t is None
    if t is not None and t >= duration or charging and s.pressure <= 0:
        return
    colour = BLUE if departing else ORANGE
    cavity = "#051424" if departing else "#271006"
    energy = "#55c8ff" if departing else "#ffb34c"
    highlight = "#d3f5ff" if departing else "#fff0d0"
    if s.reduced:
        openness = 0.85
        alpha = effects.clamp(s.pressure * 3) if charging else 1 - effects.clamp(t / duration)
    elif charging:
        pressure = effects.clamp(s.pressure)
        openness = 0.24 + 0.76 * effects.ease_out(pressure)
        alpha = effects.clamp(pressure * 4)
    elif departing:
        openness = 1 - effects.ease_in_out(effects.clamp((t - 0.07) / 0.36))
        alpha = 1 - effects.clamp((t - 0.38) / 0.14)
    else:
        # A short overshoot opens the destination before it settles and closes.
        if t < 0.12:
            openness = 0.18 + 1.0 * effects.ease_out(t / 0.12)
        elif t < 0.24:
            openness = effects.lerp(1.18, 1.0, effects.ease_out((t - 0.12) / 0.12))
        else:
            openness = 1 - effects.ease_in_out(effects.clamp((t - 0.30) / 0.34))
        alpha = effects.clamp(t / 0.025) * (1 - effects.clamp((t - 0.52) / 0.12))
    if alpha <= 0:
        return
    pen.save()
    corner = _frame(pen, s, departing)
    pen.lineJoin = pen.lineCap = "round"
    rx = (24 if corner else 34) * (0.8 + 0.2 * openness)
    ry = max(0.7, (9 if corner else 13) * openness)
    _oval(pen, rx, ry)
    # The normal cavity remains visible when a live frame is unavailable.
    pen.fillStyle, pen.globalAlpha = cavity, alpha * 0.94
    pen.fill()
    frame = getattr(s, 'portal_frame', None)
    if frame is not None:
        pen.globalAlpha = alpha
        pen.portal_image(frame, -rx, 24-ry, rx*2, ry*2)
    for width, paint, opacity in ((11, colour, 0.18), (7, colour, 0.48),
                                  (4.5, colour, 1), (2.2, energy, 1)):
        pen.strokeStyle, pen.lineWidth, pen.globalAlpha = paint, width, alpha * opacity
        pen.stroke()
    phase = 0.5 if s.reduced else (s.pressure * 0.8 if charging else t * (-3 if departing else 3))
    # Unequal moving hot arcs read as rim energy, rather than a second solid outline.
    for index in range(6):
        angle = phase + index * math.tau / 6
        _rim_arc(pen, rx, ry, angle, 0.26 + 0.06 * (index % 3))
        pen.strokeStyle, pen.lineWidth = highlight, 1.25
        pen.globalAlpha = alpha * (0.95 if index % 2 else 0.65)
        pen.stroke()
    if not s.reduced:
        for index in range(3):
            angle = -phase + index * math.tau / 3
            _rim_arc(pen, rx + 2, ry + 1, angle, 0.16)
            pen.strokeStyle, pen.lineWidth, pen.globalAlpha = energy, 1.1, alpha * 0.65
            pen.stroke()
    pen.restore()


def _depart(pen, s):
    _portal(pen, s, True)


def _arrive(pen, s):
    _portal(pen, s, False)


EFFECTS = [effects.Effect(
    "two_portals", N_("Two portals"), "showpiece",
    N_("A blue aperture draws the pointer through the boundary; an orange aperture snaps open on arrival, with a bright flowing energy rim."),
    _depart, _arrive, DEPART_SECONDS, ARRIVE_SECONDS,
)]

PACKS = {"linked_portals": (N_("Linked portals"), [BLUE])}
