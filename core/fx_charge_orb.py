"""Charge orb: pressure draws energy into an outlined core; arrival scatters it into shards."""

from __future__ import annotations

import math

from core.i18n import N_

from . import effects
from .effects import Effect, clamp, lerp

SIGNATURE = "#934bdf"
PALETTE = [SIGNATURE, "#f7efff", "#e35bf5", "#482078"]
TAU = math.tau
SQ = math.sqrt(0.5)

PACKS = {
    "ion_drive": (N_("Ion drive"), PALETTE[:]),
    "solar_arc": (N_("Solar arc"), PALETTE[:]),
    "prismatic": (N_("Prismatic"), PALETTE[:]),
}


def _frame(pen, s, departing):
    """Orient local x along the boundary and local y towards the display interior."""
    p = s.point
    x, y = float(p.x), float(p.y)
    edge = s.region.edge if departing else s.edge
    kind = s.region.kind if departing else "edge"
    corner = getattr(s.region, "corner", "") if departing else ""
    notch = getattr(s, "notch", None)

    if departing and kind == "notch" and notch is not None:
        x = clamp(x, notch.x + notch.r + 4, notch.x + notch.w - notch.r - 4)
        y = notch.y + notch.h + 40
        tx, ty, nx, ny = 1.0, 0.0, 0.0, 1.0
    elif kind == "corner":
        right, bottom = "right" in corner, "bottom" in corner
        x = s.screen.w - 1 if right else 0
        y = s.screen.h - 1 if bottom else 0
        nx, ny = (-SQ if right else SQ), (-SQ if bottom else SQ)
        tx, ty = ny, -nx
    else:
        nx, ny = {
            "left": (1.0, 0.0), "right": (-1.0, 0.0),
            "top": (0.0, 1.0), "bottom": (0.0, -1.0),
        }[edge]
        tx, ty = (0.0, 1.0) if edge in ("left", "right") else (1.0, 0.0)
        if not departing and edge in ("left", "right"):
            near = 36.0
            if y <= near or y >= s.screen.h - near:
                bottom = y >= s.screen.h - near
                nx, ny = (SQ if edge == "left" else -SQ), (-SQ if bottom else SQ)
                tx, ty = ny, -nx
                x = 0 if edge == "left" else s.screen.w - 1
                y = 0 if not bottom else s.screen.h - 1
        elif not departing and edge in ("top", "bottom"):
            near = 36.0
            if x <= near or x >= s.screen.w - near:
                right = x >= s.screen.w - near
                nx, ny = (-SQ if right else SQ), (SQ if edge == "top" else -SQ)
                tx, ty = ny, -nx
                x = s.screen.w - 1 if right else 0
                y = 0 if edge == "top" else s.screen.h - 1

        if not departing and edge == "top" and notch is not None and notch.x - 4 <= x <= notch.x + notch.w + 4:
            x = clamp(x, notch.x + notch.r + 4, notch.x + notch.w - notch.r - 4)
            y = notch.y + notch.h + 60
            tx, ty, nx, ny = 1.0, 0.0, 0.0, 1.0

    pen.transform(tx, ty, nx, ny, x, y)


def _ink(pen, colour, width, dark, alpha=1.0):
    pen.lineCap = "round"
    pen.lineJoin = "round"
    pen.globalAlpha = clamp(alpha)
    pen.strokeStyle = "rgba(32, 10, 55, 0.82)" if dark else "rgba(32, 10, 55, 0.68)"
    pen.lineWidth = width + (3.2 if dark else 2.6)
    pen.stroke()
    pen.globalAlpha = clamp(alpha)
    pen.strokeStyle = colour
    pen.lineWidth = width
    pen.stroke()


def _orb(pen, s, radius, alpha, palette):
    if alpha <= 0.002:
        return
    # Uneven flame teeth and a white-hot core suggest stored energy without a copied silhouette.
    pen.beginPath()
    for i in range(24):
        angle = TAU * i / 24
        reach = radius * (1.38 if i % 2 == 0 else 1.02)
        x, y = math.cos(angle) * reach, 26 + math.sin(angle) * reach
        if i == 0:
            pen.moveTo(x, y)
        else:
            pen.lineTo(x, y)
    pen.closePath()
    pen.fillStyle = palette[2]
    pen.globalAlpha = alpha * 0.7
    pen.fill()
    pen.beginPath()
    pen.arc(0, 26, radius, 0, TAU)
    pen.fillStyle = palette[0]
    pen.globalAlpha = alpha
    pen.fill()
    pen.beginPath()
    pen.arc(0, 26, radius * 0.72, 0, TAU)
    pen.globalAlpha = alpha
    pen.fillStyle = palette[1 % len(palette)]
    pen.fill()
    for i in range(6):
        angle = TAU * i / 6 + 0.2
        reach = 0.82 + 0.18 * effects.hash_n(i + 12)
        pen.beginPath()
        pen.moveTo(math.cos(angle) * radius * 1.35, 26 + math.sin(angle) * radius * 1.35)
        pen.lineTo(math.cos(angle + 0.12) * radius * 1.65, 26 + math.sin(angle + 0.12) * radius * 1.65)
        pen.lineTo(math.cos(angle) * radius * (1.7 + 0.34 * reach), 26 + math.sin(angle) * radius * (1.7 + 0.34 * reach))
        _ink(pen, palette[2], 1.6, s.dark, alpha)
    pen.beginPath()
    pen.arc(0, 26, radius, 0, TAU)
    _ink(pen, palette[0], 2.8, s.dark, alpha)
    pen.beginPath()
    pen.arc(0, 26, radius * 0.72, 0, TAU)
    _ink(pen, palette[1 % len(palette)], 1.5, s.dark, alpha)


def _shard(pen, angle, inner, outer, width, colour, dark, alpha):
    c, si = math.cos(angle), math.sin(angle)
    tx, ty = -si, c
    middle = (inner + outer) * 0.5
    points = (
        (c * inner + tx * width * 0.5, si * inner + ty * width * 0.5),
        (c * middle, si * middle),
        (c * outer - tx * width * 0.5, si * outer - ty * width * 0.5),
        (c * (outer - width * 0.24), si * (outer - width * 0.24)),
    )
    pen.beginPath()
    pen.moveTo(*points[0])
    for point in points[1:]:
        pen.lineTo(*point)
    pen.closePath()
    pen.fillStyle = colour
    pen.globalAlpha = clamp(alpha)
    pen.fill()
    pen.beginPath()
    pen.moveTo(*points[0])
    for point in points[1:]:
        pen.lineTo(*point)
    pen.closePath()
    _ink(pen, colour, 2.4, dark, alpha)


def _depart(pen, s):
    t = s.since
    if t is not None and t >= 0.46:
        return
    palette = PALETTE
    pen.save()
    _frame(pen, s, True)
    if t is None:
        pressure = clamp(s.pressure)
        alpha = clamp(pressure * 3.0)
        radius = 12.0 if s.reduced else 10.0 + 13.0 * pressure
    elif s.reduced:
        pressure = 1.0
        alpha = 1.0 - clamp(t / 0.46)
        radius = 12.0
    else:
        u = clamp(t / 0.46)
        pressure = 1.0
        alpha = 1.0 - clamp((u - 0.72) / 0.28)
        radius = lerp(22.0, 3.0, effects.ease_out(u))
    _orb(pen, s, radius, alpha, palette)
    if t is None and not s.reduced and pressure > 0.01:
        for i in range(8):
            angle = TAU * i / 8 + 0.15
            travel = (pressure * 2.0 + (s.tick.age if s.tick else 0.0) * 2.5 + i * 0.17) % 1.0
            inner = radius + 5 + 18 * (1 - travel)
            outer = inner + 7 + 6 * pressure
            pen.beginPath()
            pen.moveTo(math.cos(angle) * outer, 26 + math.sin(angle) * outer)
            pen.lineTo(math.cos(angle) * inner, 26 + math.sin(angle) * inner)
            _ink(pen, palette[1 if i % 2 else 2], 1.2, s.dark, alpha * 0.65)
    if t is None and not s.reduced and pressure > 0.01:
        pulse = 1.0 + 0.12 * math.sin(pressure * TAU * 1.5 + (s.tick.age if s.tick else 0.0) * 8.0)
        pen.beginPath()
        pen.arc(0, 26, radius * pulse + 5, 0, TAU)
        _ink(pen, palette[2 % len(palette)], 1.3, s.dark, alpha * 0.78)
    pen.restore()


def _arrive(pen, s):
    t = s.since
    if t >= 0.62:
        return
    palette = PALETTE
    reduced = bool(s.reduced)
    alpha = (1.0 - clamp(t / 0.62)) if reduced else (1.0 - clamp((t - 0.4) / 0.22))
    if not reduced:
        u = clamp(t / 0.38)
        growth = 1.16 * effects.ease_out(u / 0.32) if u <= 0.32 else 1.16 - 0.16 * clamp((u - 0.32) / 0.68)
        inner, outer = 12.0 * growth, 42.0 * growth
    else:
        inner, outer = 12.0, 38.0
    pen.save()
    _frame(pen, s, False)
    # Keep the centre clear so the real pointer remains unobscured above the overlay.
    for i in range(11):
        angle = TAU * i / 11.0 + math.pi / 18.0
        jitter = 0.84 + 0.16 * effects.hash_n(i + 41)
        _shard(pen, angle, inner * jitter, outer * jitter, 10.0 if i % 3 else 13.0,
               palette[(0, 2, 1)[i % 3]], s.dark, alpha)
    pen.beginPath()
    pen.arc(0, 0, inner * 0.82, 0, TAU)
    _ink(pen, palette[1 % len(palette)], 1.5, s.dark, alpha * 0.82)
    pen.restore()


EFFECTS = [
    Effect("charge_orb", N_("Charge orb"), "showpiece",
           N_("An energy orb gathers under pressure, then bursts into a ring of shards."),
           _depart, _arrive, 0.46, 0.62),
]
