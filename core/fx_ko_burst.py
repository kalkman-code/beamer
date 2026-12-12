"""A boundary blast: hot jagged layers punch open, then recoil into smoke."""

from __future__ import annotations

import math
from types import SimpleNamespace

from core.i18n import N_

from . import effects
from .effects import Effect, clamp, lerp

TAU = math.tau
SIGNATURE = "#e84424"
INK = "#36201f"
WHITE = "#fff7df"
MID = "#ff9028"
YELLOW = "#ffe05b"
SMOKE = "#b8a8a0"
PALETTE = (SIGNATURE, MID, YELLOW)


def ease_out(u):
    return 1.0 - (1.0 - clamp(u)) ** 3


def fade(t, end):
    return 1.0 - clamp((t - end * 0.58) / (end * 0.42))


def colour(s, index):
    return PALETTE[index % len(PALETTE)]


def frame(ctx, s, arriving):
    edge = s.edge if arriving else s.region.edge
    notch_data = getattr(s, "notch", None)
    notch = bool(notch_data and edge == "top" and s.method == "notch")
    corner = not notch and (min(s.point.x, s.screen.w - s.point.x) < 12
                            and min(s.point.y, s.screen.h - s.point.y) < 12 if arriving
                            else s.region.kind == "corner")
    x, y = s.point.x, s.point.y
    angle = {"top": 0.0, "right": math.pi / 2, "bottom": math.pi, "left": -math.pi / 2}[edge]
    if notch:
        x, y, angle = notch_data.x + notch_data.w / 2, notch_data.h + 5, 0.0
    if corner:
        if arriving:
            right, bottom = x > s.screen.w / 2, y > s.screen.h / 2
        else:
            right, bottom = "right" in s.region.corner, "bottom" in s.region.corner
        x = s.screen.w - 2 if right else 2
        y = s.screen.h - 2 if bottom else 2
        angle = (3 if right else 5) * math.pi / 4 if bottom else (1 if right else -1) * math.pi / 4
    ctx.translate(x, y)
    ctx.rotate(angle)
    ctx.globalCompositeOperation = "source-over"
    ctx.lineCap = "round"
    ctx.lineJoin = "round"
    return SimpleNamespace(notch=notch, corner=corner, half=s.notch.w / 2 + 7 if notch else 0)


def stroke_line(ctx, points, fill, width=3.5):
    ctx.beginPath()
    for index, (x, y) in enumerate(points):
        (ctx.moveTo if index == 0 else ctx.lineTo)(x, y)
    ctx.strokeStyle = INK
    ctx.lineWidth = width + 2
    ctx.stroke()
    ctx.strokeStyle = fill
    ctx.lineWidth = width
    ctx.stroke()


def oval(ctx, x, y, radius_x, radius_y, fill, width=4.0, hole=0.0):
    ctx.save()
    ctx.translate(x, y)
    ctx.scale(1.0, radius_y / radius_x)
    ctx.beginPath()
    ctx.arc(0, 0, radius_x, 0, TAU)
    if hole:
        ctx.moveTo(hole, 0)
        ctx.arc(0, 0, hole, 0, -TAU, True)
    if fill:
        ctx.fillStyle = fill
        ctx.fill("evenodd" if hole else "nonzero")
    ctx.strokeStyle = INK
    ctx.lineWidth = width
    ctx.stroke()
    ctx.restore()


def blast_path(ctx, radius):
    tips = (1.0, 0.72, 0.94, 0.8, 1.12, 0.76, 1.04, 0.86, 0.93)
    for index in range(18):
        angle = -0.16 + index * TAU / 18
        r = radius * (0.57 if index % 2 else tips[index // 2])
        x, y = math.cos(angle) * r, math.sin(angle) * r * 1.12
        (ctx.moveTo if index == 0 else ctx.lineTo)(x, y)
    ctx.closePath()


def paint(ctx, fill, width=4.0, rule="nonzero"):
    if fill:
        ctx.fillStyle = fill
        ctx.fill(rule)
    ctx.strokeStyle = INK
    ctx.lineWidth = width
    ctx.stroke()


def burst(ctx, radius, core=False):
    for factor, fill, hole in ((1.0, SIGNATURE, 14), (0.78, MID, 14), (0.55, YELLOW, 10)):
        ctx.beginPath()
        blast_path(ctx, radius * factor)
        ctx.moveTo(hole, 0)
        ctx.arc(0, 0, hole, 0, -TAU, True)
        paint(ctx, fill, 2.0, "evenodd")
    if core:
        ctx.beginPath()
        ctx.arc(0, 0, 15, 0, TAU)
        ctx.strokeStyle = WHITE
        ctx.lineWidth = 5
        ctx.stroke()


def notch_rim(ctx, s, f, alpha):
    if not f.notch:
        return
    ctx.save()
    ctx.globalAlpha *= alpha
    stroke_line(ctx, [(-f.half, -29), (-f.half, -2), (-f.half + 9, 3),
                      (f.half - 9, 3), (f.half, -2), (f.half, -29)], colour(s, 1), 3.0)
    ctx.restore()


def speed_lines(ctx, s, pressure, arriving=False):
    count = 9
    for index in range(count):
        angle = (index + 0.5) * math.pi / count
        inner = 78 if arriving else 18 + (1 - pressure) * 20
        outer = 103 if arriving else 42 + 62 * pressure
        dx, dy = math.cos(angle), math.sin(angle)
        stroke_line(ctx, [(dx * outer, dy * outer), (dx * inner, dy * inner)],
                    colour(s, index), 2.0 if index % 3 else 3.0)


def smoke(ctx, t, reduced=False):
    u = 0.42 if reduced else clamp((t - 0.025) / 0.52)
    if u <= 0:
        return
    ctx.save()
    ctx.globalAlpha *= 0.9 if reduced else math.sin(u * math.pi) * 0.95
    for index in range(7):
        angle = (index + 0.5) * math.pi / 7
        distance = 40 + 54 * ease_out(u)
        x = math.cos(angle) * distance
        y = math.sin(angle) * distance
        radius = 8 + 12 * u + (index % 3)
        oval(ctx, x, y, radius, radius * 0.8, SMOKE, 2.0)
        oval(ctx, x - 2, y - 3, radius * 0.72, radius * 0.5, WHITE, 0.8)
    for index in range(5):
        angle = (index + 0.5) * math.pi / 5
        distance = 72 if reduced else 42 + 66 * ease_out(u)
        ctx.save()
        ctx.translate(math.cos(angle) * distance, math.sin(angle) * distance)
        ctx.rotate(0.2 if reduced else u * 2.4 + index * 0.7)
        ctx.beginPath()
        for vertex in range(10):
            a = -math.pi / 2 + vertex * math.pi / 5
            r = (4 if vertex % 2 else 9) * (1 if reduced else 1 - u * 0.3)
            (ctx.moveTo if vertex == 0 else ctx.lineTo)(math.cos(a) * r, math.sin(a) * r)
        ctx.closePath()
        paint(ctx, YELLOW, 1.5)
        ctx.restore()
    ctx.restore()


def render(ctx, s, arriving):
    duration = 0.58 if arriving else 0.32
    t = s.since
    if (t is not None and t >= duration) or (not arriving and t is None and s.pressure <= 0):
        return
    pressure = 1.0 if arriving or t is not None else clamp(s.pressure)
    f = frame(ctx, s, arriving)
    reduced = s.reduced
    alpha = fade(t, duration) if arriving or t is not None else clamp(pressure * 6) * (0.55 + pressure * 0.45)
    ctx.globalAlpha *= alpha
    if reduced:
        notch_rim(ctx, s, f, 1.0)
        ctx.translate(0, 49 if f.notch else 0)
        smoke(ctx, 0, reduced=True)
        burst(ctx, 44)
        return

    notch_rim(ctx, s, f, 0.9)
    if arriving:
        ctx.translate(0, 48 if f.notch else 0)
        smoke(ctx, t)
        radius = lerp(38, 82, ease_out(t / 0.08))
        radius *= 1 - ease_out(max(0, t - 0.18) / 0.28) * 0.55
        ctx.save()
        ctx.globalAlpha *= 1 - clamp((t - 0.1) / 0.24)
        burst(ctx, max(36, radius), core=t < 0.09)
        ctx.restore()
        if t < 0.19:
            ctx.globalAlpha *= 1 - t / 0.19
            speed_lines(ctx, s, 1.0, True)
    elif t is None:
        speed_lines(ctx, s, pressure)
        oval(ctx, 0, 0, 8 + pressure * 8, 4 + pressure * 5, YELLOW, 2.0)
    else:
        ctx.translate(0, (44 if f.notch else 0) - 40 * ease_out(t / duration))
        burst(ctx, max(36, 82 * (1 - ease_out(t / duration) * 0.56)), core=t < 0.09)


def depart(ctx, s):
    render(ctx, s, False)


def arrive(ctx, s):
    render(ctx, s, True)


EFFECTS = [
    Effect(
        "ko_burst", N_("Knock-out burst"), "showpiece",
        N_("Speed lines tighten into a hot impact. A brief blast kicks out pale smoke and tumbling gold stars at the landing point."),
        depart, arrive, 0.32, 0.58,
    ),
]

PACKS = {
    "ko_burst_sunday_print": (N_("Sunday print"), list(PALETTE)),
    "ko_burst_halftone": (N_("Halftone"), list(PALETTE)),
    "ko_burst_felt_tip": (N_("Felt tip"), list(PALETTE)),
}
