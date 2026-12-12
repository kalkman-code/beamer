"""Rocket Wash: a smoke launch shrinks towards the boundary and ends in a distant glint."""

from __future__ import annotations

import math
from types import SimpleNamespace

from core.i18n import N_
from . import effects

clamp = effects.clamp
lerp = effects.lerp

SIGNATURE = "#ef8050"
INK = "#343345"
SMOKE = ("#f0edf2", "#c3bfce", "#9793aa")
HEAT = (SIGNATURE, "#ffe59a")
GLINT = "#eff8ff"


def _factor(s):
    return effects.effect_depth_scale(s)


def _frame(s, arriving):
    w, h, p = s.screen.w, s.screen.h, s.point
    edge = s.edge if arriving else s.region.edge
    if not arriving and s.region.kind == "notch":
        notch = getattr(s, "notch", None)
        if notch:
            return SimpleNamespace(x=p.x, y=notch.y + notch.h + 4, angle=0.0, kind="notch")
        return SimpleNamespace(x=p.x, y=p.y + 4, angle=0.0, kind="notch")
    if arriving and s.method == "switch":
        return SimpleNamespace(x=p.x, y=p.y, angle=0.0, kind="point")
    if arriving and getattr(s, "notch", None) and edge == "top":
        n = s.notch
        if n.x - 4 <= p.x <= n.x + n.w + 4:
            x = clamp(p.x, n.x + n.r + 8, n.x + n.w - n.r - 8)
            return SimpleNamespace(x=x, y=n.y + n.h + 4, angle=0.0, kind="notch")
    if not arriving and s.region.kind == "corner":
        corner = s.region.corner
        right, bottom = "right" in corner, "bottom" in corner
        nx, ny = (-1 if right else 1), (-1 if bottom else 1)
        x, y = (w - 2 if right else 2), (h - 2 if bottom else 2)
        return SimpleNamespace(x=x, y=y, angle=math.atan2(-nx, ny), kind="corner")
    if arriving:
        near = 28.0
        corner_x = p.x < near or p.x > w - near
        corner_y = p.y < near or p.y > h - near
        if corner_x and corner_y:
            right, bottom = p.x > w / 2, p.y > h / 2
            nx, ny = (-1 if right else 1), (-1 if bottom else 1)
            return SimpleNamespace(x=w - 2 if right else 2, y=h - 2 if bottom else 2,
                                   angle=math.atan2(-nx, ny), kind="corner")
    normals = {"left": (1, 0, -math.pi / 2), "right": (-1, 0, math.pi / 2),
               "top": (0, 1, 0), "bottom": (0, -1, math.pi)}
    _nx, _ny, angle = normals[edge]
    return SimpleNamespace(x=p.x, y=p.y, angle=angle, kind="edge")


def _style(pen, s):
    pen.lineCap = "round"
    pen.lineJoin = "round"
    return INK


def _oval(pen, x, y, rx, ry, fill, ink, width=2.5, hole=0):
    k = 0.5522847498307936
    pen.beginPath()
    pen.moveTo(x + rx, y)
    pen.bezierCurveTo(x + rx, y + k * ry, x + k * rx, y + ry, x, y + ry)
    pen.bezierCurveTo(x - k * rx, y + ry, x - rx, y + k * ry, x - rx, y)
    pen.bezierCurveTo(x - rx, y - k * ry, x - k * rx, y - ry, x, y - ry)
    pen.bezierCurveTo(x + k * rx, y - ry, x + rx, y - k * ry, x + rx, y)
    pen.closePath()
    if hole > 0:
        inner_ry = hole * ry / max(rx, 0.01)
        pen.moveTo(x + hole, y)
        pen.bezierCurveTo(x + hole, y - k * inner_ry, x + k * hole, y - inner_ry, x, y - inner_ry)
        pen.bezierCurveTo(x - k * hole, y - inner_ry, x - hole, y - k * inner_ry, x - hole, y)
        pen.bezierCurveTo(x - hole, y + k * inner_ry, x - k * hole, y + inner_ry, x, y + inner_ry)
        pen.bezierCurveTo(x + k * hole, y + inner_ry, x + hole, y + k * inner_ry, x + hole, y)
        pen.closePath()
        pen.fillStyle = fill
        pen.fill("evenodd")
    else:
        pen.fillStyle = fill
        pen.fill()
    pen.strokeStyle = ink
    pen.lineWidth = width
    pen.stroke()


def _flame(pen, length, width, fill, ink, alpha=1.0):
    pen.globalAlpha = clamp(alpha)
    pen.beginPath()
    pen.moveTo(-width * 0.43, 4)
    pen.quadraticCurveTo(-width * 0.72, length * 0.36, 0, length)
    pen.quadraticCurveTo(width * 0.72, length * 0.36, width * 0.43, 4)
    pen.quadraticCurveTo(0, length * 0.19, -width * 0.43, 4)
    pen.closePath()
    pen.strokeStyle = ink
    pen.lineWidth = 3.2
    pen.stroke()
    pen.fillStyle = fill
    pen.fill()
    pen.globalAlpha = 1


def _puff(pen, x, y, rx, ry, fill, ink, alpha=1.0, width=2.3):
    pen.globalAlpha = clamp(alpha)
    _oval(pen, x, y, rx, ry, fill, ink, width)
    pen.globalAlpha = 1


def _spark(pen, x, y, dx, dy, colour, ink, alpha=1.0, width=2.3):
    pen.globalAlpha = clamp(alpha)
    pen.beginPath()
    pen.moveTo(x - dx * 0.22, y - dy * 0.22)
    pen.lineTo(x + dx, y + dy)
    pen.strokeStyle, pen.lineWidth = ink, width + 2.1
    pen.stroke()
    pen.beginPath()
    pen.moveTo(x - dx * 0.22, y - dy * 0.22)
    pen.lineTo(x + dx, y + dy)
    pen.strokeStyle, pen.lineWidth = colour, width
    pen.stroke()
    pen.globalAlpha = 1


def _glint(pen, y, radius, alpha):
    pen.globalAlpha = clamp(alpha)
    pen.beginPath()
    for i in range(8):
        angle = -math.pi / 2 + i * math.pi / 4
        r = radius if i % 2 == 0 else radius * 0.22
        x, sy = math.cos(angle) * r, y + math.sin(angle) * r
        (pen.moveTo if i == 0 else pen.lineTo)(x, sy)
    pen.closePath()
    pen.strokeStyle, pen.lineWidth = "#586c94", 1.5
    pen.stroke()
    pen.fillStyle = GLINT
    pen.fill()
    pen.globalAlpha = 1


def _draw_depart(pen, s, variant):
    since = s.since
    pressure = 0.0 if since is not None else clamp(s.pressure)
    t = 0.0 if since is None else max(0.0, since)
    duration, size, puff_limit, _spark_count = variant
    if (since is None and pressure <= 0) or t >= duration:
        return
    f = _frame(s, False)
    ink = _style(pen, s)
    scale = _factor(s)
    pen.save()
    pen.translate(f.x, f.y)
    pen.rotate(f.angle)
    if s.reduced:
        alpha = clamp(pressure if since is None else 1.0 - t / duration)
        length = 15 * scale * size
        _flame(pen, length, 18 * scale * size, HEAT[0], ink, alpha)
        for i, (x, y) in enumerate(((-7, 17), (6, 27), (-4, 38), (8, 47))[:puff_limit]):
            _puff(pen, x * scale * size, y * scale * size, 5.0 * scale * size, 4.1 * scale * size,
                  SMOKE[i % 3], ink, alpha * 0.84)
    else:
        if since is None:
            tick = getattr(s, "tick", None)
            recoil = 1 - 0.18 * (1 - clamp(tick.age / 0.2)) if tick else 1
            length = scale * size * (7 + 23 * pressure) * recoil
            width = scale * size * (8 + 12 * pressure) / recoil
            _flame(pen, length, width, HEAT[0], ink, 0.5 + 0.45 * pressure)
            _flame(pen, length * 0.64, width * 0.45, HEAT[1], ink, 0.5 + 0.45 * pressure)
            for i in range(1 + int(pressure * (puff_limit - 1))):
                x = scale * size * math.sin(i * 1.8) * (6 + i * 2)
                y = scale * size * (20 + i * 10)
                radius = scale * size * (5 + i * 1.6) * (0.65 + pressure * 0.35)
                _puff(pen, x, y, radius, radius * 0.78, SMOKE[i % 3], ink, 0.34 + pressure * 0.58)
        else:
            q = t / duration
            # A collapsing trail reads as rapid recession; a lingering flame reads as a parked engine.
            if q < 0.72:
                retreat = (1 - q / 0.72) ** 2
                for i in range(puff_limit + 2):
                    distance = (10 + i * 12) * retreat
                    x = scale * size * math.sin(i * 1.8) * (2 + i * 1.8) * retreat
                    y = scale * size * (8 + distance)
                    radius = scale * size * (2.5 + i * 1.8) * (0.2 + retreat * 0.8)
                    _puff(pen, x, y, radius, radius * 1.15, SMOKE[i % 3], ink,
                          clamp((0.72 - q) / 0.22), max(0.8, 2.3 * retreat))
            if q > 0.55:
                pulse = math.sin(math.pi * clamp((q - 0.55) / 0.45))
                _glint(pen, 8 * scale * size, (2 + 5 * pulse) * scale * size, pulse)
    pen.restore()


def _draw_arrive(pen, s, variant):
    t = max(0.0, s.since)
    duration, size, _puff_limit, spark_count = variant
    if t >= duration:
        return
    f = _frame(s, True)
    ink = _style(pen, s)
    scale = _factor(s)
    fade = clamp(1 - t / duration)
    pen.save()
    pen.translate(f.x, f.y)
    pen.rotate(f.angle)
    if s.reduced:
        pen.globalAlpha = fade
        _oval(pen, 0, 11 * scale * size, 15 * scale * size, 8 * scale * size, "transparent", GLINT if s.dark else ink,
              2.5 * scale * size, hole=9 * scale * size)
        pen.globalAlpha = 1
    else:
        pop = 1.0 + 0.16 * math.exp(-((t - 0.11) / 0.09) ** 2)
        radius = scale * size * (8 + 18 * (1 - math.exp(-t * 15))) * pop
        thickness = scale * size * (7 * (1 - clamp(t / 0.28)) + 2)
        pen.globalAlpha = fade
        _oval(pen, 0, 9 * scale * size, radius, radius * 0.63,
              SMOKE[1], ink, max(1.6, 2.2 * scale), hole=max(1, radius - thickness))
        if t < 0.34:
            _oval(pen, 0, 9 * scale * size, radius * 0.82, radius * 0.51,
                  "transparent", SMOKE[0], max(1.4, scale * 1.8), hole=max(1, radius * 0.82 - thickness * 0.55))
        pen.globalAlpha = 1
        spark_fade = fade * (1 - clamp(max(0, t - 0.3) / 0.32))
        for i in range(spark_count):
            a = math.pi * (0.1 + 0.8 * i / max(1, spark_count - 1)) + math.sin(i * 2.1) * 0.13
            x, y = math.cos(a) * 11 * scale * size, (24 + math.sin(a) * 3) * scale * size
            reach = scale * size * (6 + 8 * (1 - clamp(t / 0.22)))
            _spark(pen, x, y, math.cos(a) * reach, math.sin(a) * reach,
                   HEAT[i % 2], ink, spark_fade * (0.7 + 0.3 * (i % 2)))
        for i in range(5):
            angle = math.tau * i / 5
            _puff(pen, math.cos(angle) * radius * 0.66, 9 * scale * size + math.sin(angle) * radius * 0.42,
                  (5.5 + 2 * math.sin(i * 2)) * scale * size, 4.8 * scale * size,
                  SMOKE[i % 3], ink, fade * 0.85)
    pen.restore()


def _effect(effect_id, name, intensity, description, variant):
    duration, _size, _puffs, sparks = variant
    return effects.Effect(
        effect_id, name, intensity, description,
        lambda pen, s: _draw_depart(pen, s, variant),
        lambda pen, s: _draw_arrive(pen, s, variant), duration, duration,
    )


EFFECTS = [
    _effect("rocket_spark", N_("Rocket Spark"), "quiet",
            N_("A small smoke launch shrinks to a distant glint and lands with a compact ring and five sparks."),
            (0.42, 0.78, 2, 5)),
    _effect("rocket", N_("Rocket Wash"), "medium",
            N_("A warm ignition launches a pale smoke trail that shrinks to a glint; a billowing ring marks arrival."),
            (0.52, 1.0, 4, 7)),
    _effect("rocket_blast", N_("Rocket Blast"), "showpiece",
            N_("A fuller smoke launch shrinks to a bright glint and lands with a billowing ring and nine sparks."),
            (0.64, 1.2, 4, 9)),
]

PACKS = {
    "smoke_ink": (N_("Smoke and ignition"), [*SMOKE, *HEAT]),
}
