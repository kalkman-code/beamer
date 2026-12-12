"""Bubble: a quiet, flat sphere swells into an edge and pops through it."""

import math

from core.i18n import N_

from .effects import Effect, clamp, ease_out

SIGNATURE = "#168d83"
INKS = ("#a9d5dc", "#c7a5c9", "#e9cf9a")


DEPART_SECONDS = 0.38
ARRIVE_SECONDS = 0.42
TAU = math.pi * 2.0


def _anchor(s, departing):
    if departing:
        x, y = s.point.x, s.point.y
        region = getattr(s, "region", None)
        kind = getattr(region, "kind", "edge")
        if kind == "notch":
            notch = getattr(s, "notch", None)
            lip = getattr(notch, "h", 0.0) if notch else 0.0
            return x, max(y, lip), "notch"
        if kind == "corner":
            return x, y, "corner"
        return x, y, "edge"
    method = getattr(s, "method", "edge")
    if method == "corner":
        return s.point.x, s.point.y, "corner"
    return s.point.x, s.point.y, getattr(s, "edge", "left")


def _centre(s, x, y, kind):
    if kind == "corner":
        region = getattr(s, "region", None)
        corner = getattr(region, "corner", None)
        if corner is None:
            corner = ("top" if s.point.y < s.screen.h / 2 else "bottom") + "_" + (
                "left" if s.point.x < s.screen.w / 2 else "right")
        dx = -1.0 if corner.endswith("right") else 1.0
        dy = 1.0 if corner.startswith("top") else -1.0
        return x + dx * 16.0, y + dy * 16.0
    if kind == "notch":
        return x, y + 15.0
    edge = kind if kind in ("left", "right", "top", "bottom") else getattr(
        getattr(s, "region", None), "edge", "right")
    if edge == "left":
        return x + 18.0, y
    if edge == "right":
        return x - 18.0, y
    if edge == "top":
        return x, y + 18.0
    return x, y - 18.0


def _circle(pen, x, y, radius):
    pen.beginPath()
    pen.arc(x, y, max(0.1, radius), 0.0, TAU)
    pen.closePath()


def _dot(pen, x, y, radius, colour, alpha):
    if alpha <= 0.0:
        return
    _circle(pen, x, y, radius)
    pen.fillStyle, pen.globalAlpha = colour, alpha
    pen.fill()


def _palette(s):
    return INKS


def _sphere(pen, x, y, radius, colour, alpha, dark, squash=1.0):
    if radius <= 0.1 or alpha <= 0.0:
        return
    pen.save()
    pen.translate(x, y)
    pen.scale(squash, 1.0 / squash)
    x, y = 0.0, 0.0
    _circle(pen, x, y, radius)
    pen.fillStyle, pen.globalAlpha = colour, alpha
    pen.fill()
    _circle(pen, x, y, radius)
    pen.strokeStyle = "#e3f4f6" if dark else SIGNATURE
    pen.lineWidth = 1.6
    pen.globalAlpha = alpha
    pen.stroke()
    pen.beginPath()
    pen.arc(x - radius * 0.18, y - radius * 0.2, radius * 0.58, math.pi * 1.12, math.pi * 1.62)
    pen.strokeStyle = "#ffffff"
    pen.lineWidth = max(0.8, radius * 0.055)
    pen.globalAlpha = alpha
    pen.stroke()
    for start, end, tint in ((0.10, 0.36, INKS[2]), (0.42, 0.86, INKS[1])):
        pen.beginPath()
        pen.arc(x, y, radius * 0.84, math.pi * start, math.pi * end)
        pen.strokeStyle = tint
        pen.lineWidth = max(1.0, radius * 0.09)
        pen.stroke()
    pen.restore()


def _depart(pen, s):
    t = getattr(s, "since", None)
    if t is not None and t >= DEPART_SECONDS:
        return
    x, y, kind = _anchor(s, True)
    cx, cy = _centre(s, x, y, kind)
    colours = _palette(s)
    colour = colours[0]
    if t is None:
        pressure = clamp(s.pressure)
        radius = 7.0 + 22.0 * ease_out(pressure)
        alpha = clamp(pressure * 4.0)
        if s.reduced:
            radius, alpha = 19.0, clamp(pressure * 4.0)
        squash = 1.0 if s.reduced else 1.0 + 0.06 * math.sin(math.pi * pressure)
        _sphere(pen, cx, cy, radius, colour, alpha, s.dark, squash)
        return
    u = clamp(t / DEPART_SECONDS)
    if s.reduced:
        _sphere(pen, cx, cy, 19.0, colour, 1.0 - u, s.dark)
        return
    radius = 28.0 + 3.0 * math.sin(math.pi * clamp(u / 0.46))
    alpha = 1.0 - clamp((u - 0.32) / 0.14)
    _sphere(pen, cx, cy, radius, colour, alpha, s.dark, 1.0 + 0.10 * math.sin(math.pi * u))
    edge = getattr(s.region, "edge", "right")
    vx, vy = {"left": -1.0, "right": 1.0, "top": 0.0, "bottom": 0.0}.get(edge, 1.0), \
        {"left": 0.0, "right": 0.0, "top": -1.0, "bottom": 1.0}.get(edge, 0.0)
    for i in range(3):
        spread = (i - 1) * 8.0
        travel = 8.0 + 22.0 * ease_out(u)
        _dot(pen, cx + vx * travel + (-vy) * spread, cy + vy * travel + vx * spread,
             1.6, colours[i % len(colours)], 1.0 - clamp(u / 0.9))


def _arrive(pen, s):
    t = getattr(s, "since", 0.0)
    if t >= ARRIVE_SECONDS:
        return
    x, y, edge = _anchor(s, False)
    kind = "corner" if s.method == "corner" else edge
    cx, cy = _centre(s, x, y, kind)
    colours = _palette(s)
    u = clamp(t / ARRIVE_SECONDS)
    colour = colours[0]
    if s.reduced:
        _sphere(pen, cx, cy, 20.0, colour, clamp(1.0 - u), s.dark)
        return
    radius = 5.0 + 23.0 * ease_out(clamp(u / 0.54))
    alpha = 1.0 - clamp((u - 0.48) / 0.14)
    _sphere(pen, cx, cy, radius, colour, alpha, s.dark, 1.0 + 0.08 * math.sin(TAU * u))
    spray_edge = getattr(s, "edge", edge) if kind == "corner" else edge
    vx, vy = {"left": 1.0, "right": -1.0, "top": 0.0, "bottom": 0.0}.get(spray_edge, 0.0), \
        {"left": 0.0, "right": 0.0, "top": 1.0, "bottom": -1.0}.get(spray_edge, 0.0)
    travel = 5.0 + 26.0 * ease_out(u)
    for i in range(5):
        angle = (i - 2) * 0.48
        dx = vx * math.cos(angle) - vy * math.sin(angle)
        dy = vx * math.sin(angle) + vy * math.cos(angle)
        colour = colours[i % len(colours)]
        _dot(pen, cx + dx * travel, cy + dy * travel, 1.6 + (i % 2) * 0.4,
             colour, 1.0 - clamp(u / 0.95))


EFFECTS = [
    Effect("bubble", N_("Bubble"), "quiet",
           N_("A flat little bubble swells at the edge, pops through, then lands with a few light spray dots."),
           _depart, _arrive, DEPART_SECONDS, ARRIVE_SECONDS),
]

PACKS = {
    "bubble_print": (N_("Bubble print"), list(INKS)),
}
