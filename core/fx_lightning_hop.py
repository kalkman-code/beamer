"""Lightning hop: a drawn charge crackles at the boundary, then strikes and scorches the landing."""

from __future__ import annotations

import math

from core.i18n import N_

from .effects import Effect, clamp, ease_out, lerp
from .fx_material import stroke, surface

SIGNATURE = "#f6c31c"
PALETTE = (SIGNATURE, "#2b6cb0", "#191817")
TAU = math.tau


def _trace(pen, at, points, close=False):
    pen.beginPath()
    for index, (u, v) in enumerate(points):
        x, y = at(u, v)
        if index:
            pen.lineTo(x, y)
        else:
            pen.moveTo(x, y)
    if close:
        pen.closePath()


def _bolt(pen, at, scale, colour, alpha, dark, offset=0.0):
    points = [(-6, 0), (8, 0), (2, 13), (12, 10), (-9, 40),
              (-3, 22), (-12, 24), (-4, 10), (-13, 13)]
    _trace(pen, lambda u, v: at(u * scale, v * scale + offset), points, close=True)
    pen.fillStyle = colour
    pen.globalAlpha = alpha
    pen.fill()
    stroke(pen, "#191817", 2.5 * scale, alpha, dark)
    _trace(pen, lambda u, v: at(u * scale, v * scale + offset),
           [(-2, 3), (4, 3), (-2, 17), (5, 15), (-5, 31)])
    pen.globalAlpha = alpha * 0.84
    pen.strokeStyle = "#ffffff"
    pen.lineWidth = max(0.8, scale * 1.15)
    pen.stroke()


def _crackle(pen, at, phase, palette, alpha, dark, size):
    branches = (
        ((-3, 8), (-13, 12), (-17, 19)),
        ((4, 15), (14, 18), (17, 24)),
        ((-5, 24), (-14, 28), (-18, 35)),
    )
    for index, branch in enumerate(branches):
        reach = 0.25 + 0.75 * phase
        pts = [(u * size, v * size) for u, v in branch[:2]]
        pts.append((branch[1][0] * size + (branch[2][0] - branch[1][0]) * size * reach,
                    branch[1][1] * size + (branch[2][1] - branch[1][1]) * size * reach))
        _trace(pen, at, pts)
        stroke(pen, palette[1], 1.8 * size, alpha * (0.55 + 0.45 * phase), dark)


def _scorch(pen, at, radius, palette, alpha, dark, reduced):
    count = 16
    points = []
    for i in range(count + 1):
        angle = TAU * i / count
        jitter = 1.0 if reduced else 1.0 + 0.11 * math.sin(i * 5.1)
        points.append((math.cos(angle) * radius * jitter, math.sin(angle) * radius * 0.66 * jitter))
    _trace(pen, at, points)
    stroke(pen, palette[-1], 2.4, alpha * 0.78, dark)
    for index in range(4):
        angle = TAU * (index + 0.5) / 4
        x, y = math.cos(angle), math.sin(angle)
        _trace(pen, at, [(x * radius * 1.03, y * radius * 0.68),
                         (x * radius * 1.22, y * radius * 0.81)])
        stroke(pen, palette[1], 1.3, alpha * 0.72, dark)


def _depart(pen, s):
    t = s.since
    duration = 0.48
    if t is not None and t >= duration:
        return
    pushing = t is None
    pressure = clamp(s.pressure) if pushing else 1.0
    u = 0.0 if pushing else clamp(t / duration)
    at = surface(pen, s, True)
    palette = PALETTE
    if s.reduced:
        alpha = clamp(pressure * 3.5) if pushing else 1 - u
        scale = 0.82
        offset = 0.0
        phase = 0.55
    else:
        alpha = clamp(pressure * 3.5) if pushing else 1 - clamp((u - 0.56) / 0.44)
        scale = (0.35 + pressure * 0.65) if pushing else lerp(1.0, 0.44, ease_out(clamp(u / 0.55)))
        offset = 0.0 if pushing else 25 * ease_out(clamp(u / 0.32))
        phase = pressure if pushing else 1 - ease_out(clamp(u / 0.42))
    if alpha <= 0.002:
        return
    _crackle(pen, at, phase, palette, alpha, s.dark, scale)
    _bolt(pen, at, scale, palette[0], alpha, s.dark, offset)
    if s.tick is not None and s.tick.age < 0.16:
        flash = 1 - clamp(s.tick.age / 0.16)
        _trace(pen, at, [(-18 * scale, 6 * scale), (0, 0), (18 * scale, 6 * scale)])
        stroke(pen, palette[-1], 1.4, alpha * flash, s.dark)


def _arrive(pen, s):
    t = s.since
    duration = 0.56
    if t is None or t >= duration:
        return
    u = clamp(t / duration)
    palette = PALETTE
    at = surface(pen, s, False)
    if s.reduced:
        alpha, scale, radius, offset = 1 - u, 0.78, 22.0, -18.0
    else:
        alpha = clamp(t / 0.035) * (1 - clamp((u - 0.62) / 0.38))
        scale = lerp(1.0, 0.62, ease_out(clamp(u / 0.5)))
        radius = lerp(12.0, 34.0, ease_out(clamp(u / 0.56)))
        offset = -36.0 * (1 - ease_out(clamp(u / 0.18)))
    _scorch(pen, at, radius, palette, alpha, s.dark, s.reduced)
    _bolt(pen, at, scale, palette[0], alpha, s.dark, offset)


EFFECTS = [
    Effect(
        "lightning_hop", N_("Lightning hop"), "showpiece",
        N_("Crackle gathers at the boundary before an original zigzag bolt jumps through; a short scorch ring marks the landing."),
        _depart, _arrive, 0.48, 0.56,
    ),
]

PACKS = {
    "storm": (N_("Storm"), list(PALETTE)),
    "alloy": (N_("Alloy"), list(PALETTE)),
    "static": (N_("Static"), list(PALETTE)),
}
