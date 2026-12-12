"""Swirl gate: a rippling green vortex winds inward and pinches shut."""

import math

from core.i18n import N_

from .effects import Effect, clamp, ease_out, lerp

TAU = math.pi * 2
SIGNATURE = "#4dba27"
INK = "#123b19"
WHITE = "#e4f58b"
MID = "#9ee83a"
# The notch portal's eye as a fraction of the hardware's half width and height: small enough
# that the hardware covers it whole, rounded corners included.
EYE = 0.7
# How much of the ring, in points out from the eye, stays under the hardware: there the eye
# widens to the hardware's edges and the curls' flared roots, which would lie along the edge,
# stay hidden. The rest of the ring stretches to the side ring's full depth.
HIDDEN = 12
# The ring depth, eye to rim, from which the portal reaches round the hardware's sides.
RING_WRAP = 40
# The superellipse exponent of the eye's rail at the hardware's edges.
CORNER = 3
# The notch curls' total winding, as a fraction of the side's.
WIND = 0.5


def _frame(pen, s, departing):
    edge = s.region.edge if departing else s.edge
    notch = s.method == "notch" and edge == "top" and getattr(s, "notch", None) is not None
    corner = not notch and (s.region.kind == "corner" if departing else
                            min(s.point.x, s.screen.w - s.point.x) < 12 and
                            min(s.point.y, s.screen.h - s.point.y) < 12)
    x, y = s.point.x, s.point.y
    angle = {"top": 0, "right": math.pi / 2, "bottom": math.pi, "left": -math.pi / 2}[edge]
    if notch:
        x, y, angle = 0, s.notch.y, 0
    if corner:
        right, bottom = x > s.screen.w / 2, y > s.screen.h / 2
        x = s.screen.w - 2 if right else 2
        y = s.screen.h - 2 if bottom else 2
        angle = (3 if right else 5) * math.pi / 4 if bottom else (1 if right else -1) * math.pi / 4
    pen.translate(x, y)
    pen.rotate(angle)
    pen.lineCap = pen.lineJoin = "round"
    return notch


def _stroke(pen, colour, width, alpha, weight=1):
    pen.strokeStyle, pen.lineWidth, pen.globalAlpha = INK, (width + 2) * weight, alpha
    pen.stroke()
    pen.strokeStyle, pen.lineWidth = colour, width * weight
    pen.stroke()


def winding(v, notch):
    """How far a curl has wound at `v` along it, eye 0 to tip 1. Round an eye as wide as the
    notch the side's full winding would lay each curl flat along the hardware, a line round the
    notch, so there it winds by WIND of it."""
    return 4.6 * (1 - v) * (WIND if notch else 1)


def _spiral(pen, s, radius, turn, squash, hole, y, alpha, notch=False):
    pen.save()
    pen.translate(0, y)
    if notch:
        # The side vortex itself, its eye widened into an oval tucked just inside the
        # hardware: the portal swirls out of the notch, which hides the eye and the
        # curls' inner ends, and nothing traces the hardware's outline.
        n = s.notch
        cx, eye_x, eye_y = n.x + n.w / 2, n.w / 2 * EYE, n.h * EYE
        # A closing ring hides at most half of itself, and fades as it narrows instead of
        # thinning to a sliver along the hardware; squared, as its field, contours and curls
        # stack.
        ring = max(1e-6, radius - hole)
        hidden = min(HIDDEN, ring / 2)
        alpha *= clamp(ring / (2 * HIDDEN)) ** 2
        stretch = ring / (ring - hidden)
        # Small, the portal swells from under the notch's bottom edge; as it grows it reaches
        # round the hardware's sides, and closing it retracts the same way.
        wide = n.w / 2 * clamp(ring / RING_WRAP)
        eye_x = min(eye_x, wide * EYE)
        # The side squashes its strokes with its geometry; mapped by hand, these match it.
        weight = math.sqrt(squash)
    else:
        weight = 1
        pen.scale(1, squash)

    def point(r, a):
        if not notch:
            return math.cos(a) * r, math.sin(a) * r
        d = r - hole
        reach, d = min(1, max(0, d) / hidden), max(0, d - hidden) * stretch
        c, s_ = math.cos(a), math.sin(a)
        # The eye's rail, an ellipse where it starts, squares up as it widens so that at the
        # hardware's edges it reaches its corners too and no corner pokes out past the ring.
        k = 2 / (2 + (CORNER - 2) * reach)
        return (cx + math.copysign(abs(c) ** k, c) * (eye_x + (wide - eye_x) * reach) + c * d,
                math.copysign(abs(s_) ** k, s_) * (eye_y + (n.h - eye_y) * reach) + s_ * d * squash)

    pen.beginPath()
    # The widened notch artwork needs more samples to stay as smooth as the side's.
    segments = 144 if notch else 72
    for j in range(segments + 1):
        a = j * TAU / segments
        r = radius * (1 + 0.035 * math.sin(a * 7 + turn) + 0.018 * math.sin(a * 11 - turn))
        x, y0 = point(r, a)
        if j:
            pen.lineTo(x, y0)
        else:
            pen.moveTo(x, y0)
    pen.closePath()
    if notch:
        for j in range(segments + 1):
            x, y0 = point(hole, -j * TAU / segments)
            if j:
                pen.lineTo(x, y0)
            else:
                pen.moveTo(x, y0)
        pen.closePath()
    else:
        pen.moveTo(hole, 0)
        pen.arc(0, 0, hole, 0, -TAU, True)
    pen.fillStyle, pen.globalAlpha = SIGNATURE, alpha
    pen.fill("evenodd")
    _stroke(pen, MID, 2.8, alpha, weight)
    for i in range(4):
        pen.beginPath()
        steps = 64 if notch else 32
        for side in (1, -1):
            for j in (range(steps + 1) if side == 1 else range(steps, -1, -1)):
                v = j / steps
                r = lerp(hole + 1, max(hole + 1, radius * 0.91), v)
                angle = (turn + i * TAU / 4 + winding(v, notch)
                         + 0.09 * math.sin(v * TAU + i)
                         + side * 0.22 * math.sin(v * math.pi) ** 0.7)
                x, y0 = point(r, angle)
                if side == 1 and j == 0:
                    pen.moveTo(x, y0)
                else:
                    pen.lineTo(x, y0)
        pen.closePath()
        pen.fillStyle = MID if i % 2 else WHITE
        pen.fill()
        pen.strokeStyle, pen.lineWidth = INK, 0.9 * weight
        pen.stroke()
    pen.restore()


def _draw(pen, s, arriving):
    seconds = 0.48 if not arriving else 0.72
    t = s.since
    if t is not None and t >= seconds or not arriving and t is None and s.pressure <= 0:
        return
    # The vortex winds with pressure, so it follows Player's eased pressure: raw, it jerked
    # forward on each pointer event and slipped back between them. Departure starts from
    # wherever the push left it.
    eased = getattr(s, "pressure_eased", None)
    eased = clamp(eased if eased is not None else s.pressure if t is None else 1)
    p = 1 if arriving or t is not None else eased
    notch = _frame(pen, s, not arriving)
    # A push's opacity stays on the raw pressure, which ends it: eased, a drained push was cut
    # off still showing.
    if arriving or t is not None:
        alpha = 1 - clamp((t - seconds * 0.58) / (seconds * 0.42))
    else:
        raw = clamp(s.pressure)
        alpha = clamp(raw * 6) * (0.55 + raw * 0.45)
    if s.reduced:
        if t is not None:
            alpha = 1 - clamp(t / seconds)
        _spiral(pen, s, 52, 0.3, 0.8, 29 if arriving and not notch else 10, 0, alpha, notch)
        return
    tick = getattr(s, "tick", None)
    tick_age = tick.age if tick else 99
    kick = 0 if t is not None else math.exp(-max(0, tick_age) * 18) * math.sin(max(0, tick_age) * 35)
    if arriving:
        v = (0.38 + 0.78 * ease_out(t / 0.12) if t < 0.12 else
             1.16 - 0.16 * ease_out((t - 0.12) / 0.14) if t < 0.26 else 1)
        radius = 66 * v * (1 - clamp((t - 0.38) / 0.34) * 0.58)
        spin, squash = 2.4 - 8 * t, 0.82 + 0.08 * math.sin(t * 23)
        # The side opens an eye for the pointer; at the notch the hardware is that eye, and a
        # ring thinned round it would read as a line drawn round the notch.
        hole = min(radius * 0.4, 29 / squash) if notch else min(radius - 4, 29 / squash)
        y = 0
    elif t is None:
        v = 0.38 + 0.62 * p
        radius = 64 * v
        spin, squash = p * p * 11 + kick * 0.35, 0.76 - 0.13 * p + kick * 0.08
        hole, y = min(radius * 0.2, 10), 0
    else:
        v = max(0.035, (1 - t / seconds) ** 2)
        radius = 64 * (0.38 + 0.62 * eased) * v
        spin, squash = eased * eased * 11 + 24 * t, 0.76 - 0.13 * eased + kick * 0.08
        hole, y = min(radius * 0.2, 10), 0
    _spiral(pen, s, radius, spin, squash, max(1, hole), y, alpha, notch)


def _make():
    return Effect("swirl_gate", N_("Swirl gate"), "showpiece",
                  N_("A rippling green vortex winds tighter under pressure, pinches shut at the crossing and unfurls on arrival."),
                  lambda pen, s: _draw(pen, s, False),
                  lambda pen, s: _draw(pen, s, True), 0.48, 0.72)


EFFECTS = [_make()]

PACKS = {
    "swirl_gate_sunday_print": (N_("Sunday print"), [SIGNATURE]),
    "swirl_gate_halftone": (N_("Halftone"), [SIGNATURE]),
    "swirl_gate_felt_tip": (N_("Felt tip"), [SIGNATURE]),
}
