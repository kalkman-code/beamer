"""A flat comic ink splat gathers at the edge, flicks through, and dries at the landing point."""

from __future__ import annotations

import math
from core.i18n import N_

from . import effects

CYAN = "#10c6cf"
MAGENTA = "#ed168c"
YELLOW = "#ffe149"
PAPER = "#fff6df"
INK = "#17152b"


def clamp(value):
    return effects.clamp(value)


def smooth(a, b, value):
    t = clamp((value - a) / (b - a))
    return t * t * (3.0 - 2.0 * t)


def axes(s, departing):
    p = s.point
    w, h = s.screen.w, s.screen.h
    if departing:
        region = s.region
        if region.kind == "notch" and getattr(s, "notch", None):
            n = s.notch
            return (p.x, n.y + n.h + 5.0), (0.0, 1.0), (1.0, 0.0), True
        if region.kind == "corner":
            right = "right" in region.corner
            bottom = "bottom" in region.corner
            inward = (-1.0 if right else 1.0, -1.0 if bottom else 1.0)
            length = math.sqrt(2.0)
            inward = (inward[0] / length, inward[1] / length)
            return (p.x, p.y), inward, (-inward[1], inward[0]), False
        edge = region.edge
    else:
        edge = s.edge
        if s.method == "corner":
            right = p.x > w / 2
            bottom = p.y > h / 2
            inward = (1.0 if not right else -1.0, 1.0 if not bottom else -1.0)
            length = math.sqrt(2.0)
            inward = (inward[0] / length, inward[1] / length)
            return (p.x, p.y), inward, (-inward[1], inward[0]), False
        n = getattr(s, "notch", None)
        if s.method == "notch" and n and edge == "top" and n.x <= p.x <= n.x + n.w:
            return (p.x, n.y + n.h + 5.0), (0.0, 1.0), (1.0, 0.0), True

    inward = {"left": (1.0, 0.0), "right": (-1.0, 0.0),
              "top": (0.0, 1.0), "bottom": (0.0, -1.0)}[edge]
    return (p.x, p.y), inward, (-inward[1], inward[0]), False


def point(origin, inward, tangent, x, y):
    return (origin[0] + inward[0] * y + tangent[0] * x,
            origin[1] + inward[1] * y + tangent[1] * x)


def blob_path(ctx, origin, inward, tangent, radius, phase=0.0, stretch=1.0):
    lobes = (1.0, 0.64, 1.25, 0.62, 0.92, 0.66, 1.14, 0.60,
             1.02, 0.62, 1.22, 0.63, 0.94, 0.60, 1.12, 0.66)
    count = len(lobes)
    pts = []
    for i in range(count):
        angle = 2.0 * math.pi * i / count + phase
        pts.append(point(origin, inward, tangent, math.cos(angle) * radius * lobes[i] / stretch,
                         math.sin(angle) * radius * lobes[i] * stretch))
    ctx.beginPath()
    ctx.moveTo((pts[-1][0] + pts[0][0]) / 2.0, (pts[-1][1] + pts[0][1]) / 2.0)
    for i in range(count):
        current, following = pts[i], pts[(i + 1) % count]
        middle = ((current[0] + following[0]) / 2.0, (current[1] + following[1]) / 2.0)
        ctx.quadraticCurveTo(*current, *middle)
    ctx.closePath()


def paint_blob(ctx, s, origin, inward, tangent, radius, colour, alpha=1.0, phase=0.0,
               stretch=1.0, wet=0.0):
    if radius <= 0.3 or alpha <= 0.01:
        return
    blob_path(ctx, origin, inward, tangent, radius, phase, stretch)
    ctx.globalAlpha = alpha
    ctx.fillStyle = colour
    ctx.fill()
    if s.dark:
        ctx.strokeStyle = PAPER
        ctx.lineWidth = 4.8
        ctx.lineJoin = "round"
        ctx.stroke()
    ctx.strokeStyle = INK
    ctx.lineWidth = 2.2
    ctx.lineJoin = "round"
    ctx.lineCap = "round"
    ctx.stroke()
    if wet > 0.01 and radius > 10.0:
        ctx.beginPath()
        ctx.moveTo(*point(origin, inward, tangent, -0.44 * radius, -0.10 * radius))
        ctx.quadraticCurveTo(*point(origin, inward, tangent, -0.32 * radius, -0.50 * radius),
                             *point(origin, inward, tangent, 0.12 * radius, -0.39 * radius))
        ctx.strokeStyle = PAPER
        ctx.lineWidth = 2.6
        ctx.globalAlpha = alpha * wet
        ctx.stroke()
    ctx.globalAlpha = 1.0


def droplet(ctx, s, origin, inward, tangent, x, y, radius, colour, alpha, phase):
    centre = point(origin, inward, tangent, x, y)
    paint_blob(ctx, s, centre, inward, tangent, radius, colour, alpha, phase)


def depart(ctx, s):
    t = s.since
    pressure = clamp(s.pressure) if t is None else 1.0
    origin, inward, tangent, _notch = axes(s, True)
    if s.reduced:
        alpha = 0.32 + 0.68 * pressure if t is None else 1.0 - smooth(0.18, 0.43, t)
        paint_blob(ctx, s, point(origin, inward, tangent, 0.0, 18.0), inward, tangent,
                   25.0, CYAN, alpha, -0.15)
        paint_blob(ctx, s, point(origin, inward, tangent, -7.0, 20.0), inward, tangent,
                   12.0, MAGENTA, alpha, 0.35)
        return
    if t is None:
        radius = 7.0 + 25.0 * pressure
        centre = point(origin, inward, tangent, 0.0, 12.0 + 10.0 * pressure)
        paint_blob(ctx, s, centre, inward, tangent, radius, CYAN, pressure, -0.15,
                   1.0 - 0.16 * pressure, 0.9)
        return
    gather = 1.0 - smooth(0.0, 0.12, t)
    flick = smooth(0.08, 0.36, t)
    alpha = 1.0 - smooth(0.31, 0.43, t)
    centre = point(origin, inward, tangent, 0.0, 22.0 * gather - 25.0 * flick)
    radius = 32.0 * (1.0 - 0.78 * flick)
    paint_blob(ctx, s, centre, inward, tangent, radius, CYAN, alpha, -0.15,
               0.84 + 0.9 * flick, 0.9)
    for i in range(4):
        angle = -0.9 + i * 0.6
        distance = 13.0 + flick * (29.0 + 3.0 * (i % 2))
        x, y = math.sin(angle) * distance, -math.cos(angle) * distance * 0.7
        droplet(ctx, s, centre, inward, tangent, x, y, (3.0 + i % 2) * (1.0 - 0.55 * flick),
                (CYAN, MAGENTA, CYAN, YELLOW)[i], alpha * (0.65 + 0.1 * i), angle)


def arrive(ctx, s):
    t = max(0.0, s.since)
    origin, inward, tangent, _notch = axes(s, False)
    colours = (CYAN, MAGENTA, YELLOW)
    if s.reduced:
        alpha = 1.0 - smooth(0.2, 0.58, t)
        centre = point(origin, inward, tangent, 0.0, 18.0)
        paint_blob(ctx, s, centre, inward, tangent, 32.0, MAGENTA, alpha, -0.15)
        paint_blob(ctx, s, point(centre, inward, tangent, -7.0, -5.0), inward, tangent,
                   19.0, CYAN, alpha, 0.35)
        for i, (x, y, radius) in enumerate(((-21, 3, 4.5), (20, -4, 3.8), (-7, -23, 3.2), (9, 22, 3.5))):
            droplet(ctx, s, centre, inward, tangent, x, y, radius, colours[(i + 1) % len(colours)],
                    alpha * 0.82, i * 0.4)
        return
    pop = smooth(0.0, 0.085, t)
    dry = smooth(0.28, 0.66, t)
    alpha = 1.0 - smooth(0.58, 0.76, t)
    settle = 1.0 + 0.16 * (1.0 - smooth(0.085, 0.19, t))
    radius = 36.0 * pop * settle * (1.0 - 0.12 * dry)
    centre = point(origin, inward, tangent, 0.0, 5.0 + 15.0 * pop)
    paint_blob(ctx, s, centre, inward, tangent, radius, MAGENTA, alpha, -0.15,
               1.0, 0.85 * (1.0 - dry))
    paint_blob(ctx, s, point(centre, inward, tangent, -7.0 * pop, -5.0 * pop), inward, tangent,
               radius * 0.59, CYAN, alpha, 0.35, 1.0, 0.65 * (1.0 - dry))
    for i in range(6):
        angle = i * math.pi / 3.0 + 0.18
        travel = 8.0 + 39.0 * pop
        x, y = math.sin(angle) * travel, -math.cos(angle) * travel * 0.78
        size = (3.6 + (i % 3) * 0.8) * (1.0 - 0.72 * dry)
        droplet(ctx, s, centre, inward, tangent, x, y, size, colours[(i + 1) % len(colours)],
                alpha * (0.92 - 0.08 * (i % 3)), angle)


EFFECTS = [effects.Effect(
    "ink-splat", N_("Ink splat"), "medium",
    N_("A flat ink drop swells at the edge, flicks through, then lands as a splat with droplets that dry away."),
    depart, arrive, 0.43, 0.76,
)]

PACKS = {
    "ink_splat_sunday_print": (N_("Wet print"), [CYAN, MAGENTA, YELLOW]),
}
