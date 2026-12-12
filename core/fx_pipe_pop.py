"""Pipe pop: a green flanged pipe gulps, pops open and retracts through the boundary."""

import math

from core.i18n import N_

from .effects import Effect, clamp, ease_out, round_rect


TAU = math.tau
SIGNATURE = "#36b83f"
INK = "#102315"
WHITE = "#f5f6dc"
MID = "#b2ee60"
SHADE = "#146b2d"
DEPART_SECONDS = 0.44
ARRIVE_SECONDS = 0.62


def _fade(t, end):
    return 1.0 - clamp((t - end * 0.58) / (end * 0.42))


def _frame(pen, s, arriving):
    edge = s.edge if arriving else s.region.edge
    notch_data = getattr(s, "notch", None)
    notch = bool(notch_data and edge == "top" and s.method == "notch")
    corner = False
    if not notch and arriving:
        corner = min(s.point.x, s.screen.w - s.point.x) < 12 and min(s.point.y, s.screen.h - s.point.y) < 12
    elif not notch:
        corner = s.region.kind == "corner"

    x, y = s.point.x, s.point.y
    angle = {"top": 0.0, "right": math.pi / 2, "bottom": math.pi, "left": -math.pi / 2}[edge]
    if notch:
        x, y, angle = notch_data.x + notch_data.w / 2, notch_data.h + 5, 0.0
    elif corner:
        right, bottom = x > s.screen.w / 2, y > s.screen.h / 2
        x = s.screen.w - 2 if right else 2
        y = s.screen.h - 2 if bottom else 2
        angle = ((3 if right else 5) if bottom else (1 if right else -1)) * math.pi / 4

    pen.translate(x, y)
    pen.rotate(angle)
    pen.lineCap = pen.lineJoin = "round"
    return notch_data.w / 2 + 7 if notch else 0.0, notch


def _paint(pen, fill, width=4.0):
    if fill is not None:
        pen.fillStyle = fill
        pen.fill()
    pen.strokeStyle = INK
    pen.lineWidth = width
    pen.stroke()


def _line(pen, points, colour, width=3.5):
    pen.beginPath()
    for i, (x, y) in enumerate(points):
        (pen.moveTo if i == 0 else pen.lineTo)(x, y)
    pen.strokeStyle = INK
    pen.lineWidth = width + 2
    pen.stroke()
    pen.strokeStyle = colour
    pen.lineWidth = width
    pen.stroke()


def _oval(pen, x, y, rx, ry, fill, width=4.0):
    pen.save()
    pen.translate(x, y)
    pen.scale(1, ry / rx)
    pen.beginPath()
    pen.arc(0, 0, rx, 0, TAU)
    _paint(pen, fill, width)
    pen.restore()


def _rounded(pen, x, y, w, h, radius, fill, width=4.0):
    round_rect(pen, x, y, w, h, radius)
    _paint(pen, fill, width)


def _pipe(pen, s, half, depth, stretch, arriving, shift=0.0):
    width = half * 2 if half else 70.0
    pen.save()
    pen.translate(0, shift)
    pen.scale(1, stretch)
    _rounded(pen, -width / 2 + 7, -14, width - 14, depth + 14, 2, SIGNATURE)
    pen.fillStyle = MID
    pen.fillRect(-width / 2 + 11, -10, 9, depth + 6)
    pen.fillStyle = SHADE
    pen.fillRect(width / 2 - 18, -10, 10, depth + 6)
    _rounded(pen, -width / 2 - 5, depth - 5, width + 10, 21, 2, SIGNATURE, 4.5)
    pen.fillStyle = MID
    pen.fillRect(-width / 2 - 1, depth - 1, 10, 12)
    pen.fillStyle = SHADE
    pen.fillRect(width / 2 - 9, depth - 1, 10, 12)
    _line(pen, [(-width / 2 + 12, depth), (width / 2 - 13, depth)], MID, 2)
    _oval(pen, 0, depth + 14, width / 2 - 3, 6, INK, 3)
    pen.restore()


def _puff(pen, s, t):
    radius = 32 + 47 * ease_out(t / 0.28)
    alpha = 1 - clamp(t / 0.28)
    pen.save()
    pen.globalAlpha *= alpha
    for i in range(7):
        angle = 0.2 + i * math.pi / 7
        _oval(pen, math.cos(angle) * radius, math.sin(angle) * radius + 22, 7, 5, WHITE, 3)
    pen.restore()


def _render(pen, s, arriving):
    seconds = ARRIVE_SECONDS if arriving else DEPART_SECONDS
    t = s.since
    if t is not None and t >= seconds or not arriving and t is None and s.pressure <= 0:
        return

    p = 1.0 if arriving or t is not None else clamp(s.pressure)
    half, _notch = _frame(pen, s, arriving)
    alpha = _fade(t, seconds) if arriving or t is not None else clamp(p * 6) * (0.55 + p * 0.45)
    pen.globalAlpha = alpha
    reduced = s.reduced
    tick = getattr(s, "tick", None)
    tick_age = tick.age if tick else 99.0
    kick = 0.0 if reduced or t is not None else math.exp(-max(0.0, tick_age) * 18) * math.sin(max(0.0, tick_age) * 35)
    v = 1.0 if arriving and reduced else 0.38 + 0.62 * p if not arriving and t is None else (
        0.8 if reduced else max(0.035, (1 - t / seconds) ** 2))
    if arriving and not reduced:
        v = (1 - (1 - t / 0.12) ** 3) * 0.78 + 0.38 if t < 0.12 else (
            1.16 + (1 - (1 - clamp((t - 0.12) / 0.14)) ** 3) * (1 - 1.16) if t < 0.26 else 1.0)

    if reduced:
        _pipe(pen, s, half, 32, 1, arriving)
        return

    if arriving:
        depth = 39 * v * (1 - ease_out(max(0.0, t - 0.25) / 0.37))
        stretch = 1 + math.sin(t * 24) * 0.16 * (1 - t / seconds)
        shift = -70 * (1 - clamp(depth / 48))
    elif t is None:
        depth = 13 + 39 * p + kick * 6
        stretch = 1 - 0.12 * p
        shift = 0.0
    else:
        depth = 52 * v
        stretch = 0.73 + 0.27 * ease_out(t / 0.2)
        shift = -80 * (1 - v)

    _pipe(pen, s, half, depth, stretch, arriving, shift)
    if arriving:
        _puff(pen, s, t)


EFFECTS = [
    Effect("pipe_pop", N_("Pipe pop"), "medium",
           N_("A green pipe gulps the pointer through the edge, then pops open and withdraws where you arrive."),
           lambda pen, s: _render(pen, s, False),
           lambda pen, s: _render(pen, s, True), DEPART_SECONDS, ARRIVE_SECONDS),
]


PACKS = {
    "pipe_pop_sunday_print": (N_("Sunday print"), [SIGNATURE]),
    "pipe_pop_halftone": (N_("Halftone"), [SIGNATURE]),
    "pipe_pop_felt_tip": (N_("Felt tip"), [SIGNATURE]),
}
