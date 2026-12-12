"""A plain cartoon hatch swings open under the pointer and springs shut on arrival."""

import math

from core.i18n import N_
from . import effects

SIGNATURE = "#b66d38"
INK = "#282124"
PAPER = "#f6edda"
VOID = "#151316"
WOOD_LIGHT = "#e5bc7c"
WOOD_GRAIN = "#754226"
STEEL = "#7c929c"
STEEL_LIGHT = "#dce6df"
DEPART_SECONDS = 0.48
ARRIVE_SECONDS = 0.56


def _path(pen, x, y, w, h, radius=4.0):
    r = min(radius, w / 2.0, h / 2.0)
    pen.beginPath()
    pen.moveTo(x + r, y)
    pen.lineTo(x + w - r, y)
    pen.quadraticCurveTo(x + w, y, x + w, y + r)
    pen.lineTo(x + w, y + h - r)
    pen.quadraticCurveTo(x + w, y + h, x + w - r, y + h)
    pen.lineTo(x + r, y + h)
    pen.quadraticCurveTo(x, y + h, x, y + h - r)
    pen.lineTo(x, y + r)
    pen.quadraticCurveTo(x, y, x + r, y)
    pen.closePath()


def _ellipse(pen, cx, cy, rx, ry):
    k = 0.552284749831
    pen.beginPath()
    pen.moveTo(cx + rx, cy)
    pen.bezierCurveTo(cx + rx, cy + k * ry, cx + k * rx, cy + ry, cx, cy + ry)
    pen.bezierCurveTo(cx - k * rx, cy + ry, cx - rx, cy + k * ry, cx - rx, cy)
    pen.bezierCurveTo(cx - rx, cy - k * ry, cx - k * rx, cy - ry, cx, cy - ry)
    pen.bezierCurveTo(cx + k * rx, cy - ry, cx + rx, cy - k * ry, cx + rx, cy)
    pen.closePath()


def _paint(pen, fill, dark, width=3.0):
    pen.fillStyle = fill
    pen.fill()
    pen.strokeStyle = PAPER if dark else INK
    pen.lineWidth = width + 2.2
    pen.lineJoin = "round"
    pen.stroke()
    pen.strokeStyle = INK
    pen.lineWidth = width
    pen.stroke()


def _anchor(s, departing):
    x, y = s.point.x, s.point.y
    size = {"small": 0.78, "medium": 1.0, "large": 1.24}.get(getattr(s, "effect_size", "medium"), 1.0)
    edge = s.region.edge if departing else s.edge
    notch = getattr(s, "notch", None) if edge == "top" else None
    get = (lambda key: notch[key]) if isinstance(notch, dict) else (lambda key: getattr(notch, key))
    is_notch = departing and s.region.kind == "notch"
    is_corner = departing and s.region.kind == "corner"
    if not departing:
        is_corner = min(x, s.screen.w - x) < 12 and min(y, s.screen.h - y) < 12
        is_notch = (getattr(s, "method", "") == "notch" and notch is not None
                    and get("x") - 24 < x < get("x") + get("w") + 24)
    angle = {"top": 0.0, "right": math.pi / 2.0, "bottom": math.pi, "left": -math.pi / 2.0}[edge]
    if is_notch and notch is not None:
        x = get("x") + get("w") / 2.0
        y = get("h") + 20.0 * size
        angle = 0.0
    elif is_corner:
        if departing:
            corner = s.region.corner
            right, bottom = corner.endswith("right"), corner.startswith("bottom")
        else:
            right, bottom = x > s.screen.w / 2.0, y > s.screen.h / 2.0
        inset = 36.0 * size
        x = s.screen.w - inset if right else inset
        y = s.screen.h - inset if bottom else inset
        angle = {
            (False, False): -math.pi / 4.0,
            (True, False): math.pi / 4.0,
            (False, True): -3.0 * math.pi / 4.0,
            (True, True): 3.0 * math.pi / 4.0,
        }[(right, bottom)]
    elif edge == "top":
        y = max(y, 20.0 * size)
        x = effects.clamp(x, 48.0 * size, s.screen.w - 48.0 * size)
    elif edge == "bottom":
        y = min(y, s.screen.h - 20.0 * size)
        x = effects.clamp(x, 48.0 * size, s.screen.w - 48.0 * size)
    elif edge == "right":
        x = min(x, s.screen.w - 20.0 * size)
        y = effects.clamp(y, 48.0 * size, s.screen.h - 48.0 * size)
    else:
        x = max(x, 20.0 * size)
        y = effects.clamp(y, 48.0 * size, s.screen.h - 48.0 * size)
    return x, y, angle, is_notch, is_corner


def _spring(t):
    if t < 0.12:
        return effects.lerp(0.38, 1.16, effects.ease_out(t / 0.12))
    if t < 0.26:
        return effects.lerp(1.16, 1.0, effects.ease_out((t - 0.12) / 0.14))
    return 1.0


def _hatch(pen, s, departing):
    t = s.since
    duration = DEPART_SECONDS if departing else ARRIVE_SECONDS
    if t is not None and t >= duration:
        return
    if departing and t is None and s.pressure <= 0.0:
        return

    x, y, angle, is_notch, is_corner = _anchor(s, departing)
    size = {"small": 0.78, "medium": 1.0, "large": 1.24}.get(getattr(s, "effect_size", "medium"), 1.0)
    width, height = 68.0 * size, 43.0 * size
    if departing:
        if s.reduced:
            alpha = (0.46 + 0.54 * effects.clamp(s.pressure)) if t is None else 0.72 * (1.0 - effects.clamp(t / duration))
            open_amount = 0.0 if t is None else 0.34
            tilt = 0.0
            drop = 0.0
        elif t is None:
            pressure = effects.clamp(s.pressure)
            tick = getattr(s, "tick", None)
            recoil = 0.0 if tick is None else 0.09 * math.exp(-14.0 * tick.age) * math.sin(42.0 * tick.age)
            alpha = 0.46 + 0.54 * pressure
            open_amount = 0.10 * pressure
            tilt = 0.08 * pressure + recoil
            drop = 0.0
        else:
            u = effects.clamp(t / duration)
            alpha = 1.0 - effects.clamp((t - 0.31) / 0.17)
            open_amount = effects.ease_out(effects.clamp(t / 0.16))
            tilt = effects.lerp(0.08, 1.48, effects.ease_out(effects.clamp(t / 0.16)))
            drop = 36.0 * effects.ease_in_out(effects.clamp((t - 0.04) / 0.30))
            if u > 0.9:
                alpha *= 1.0 - effects.clamp((u - 0.9) / 0.1)
    else:
        u = effects.clamp(t / duration)
        if s.reduced:
            alpha = effects.clamp(t / 0.06) * (1.0 - effects.clamp((t - 0.36) / 0.20))
            open_amount = 0.22
            tilt = 0.0
            drop = 0.0
        else:
            alpha = effects.clamp(t / 0.06) * (1.0 - effects.clamp((t - 0.40) / 0.16))
            open_amount = 1.0 - effects.clamp((_spring(t) - 0.38) / 0.62)
            tilt = 1.48 * (1.0 - effects.clamp(_spring(t)))
            drop = 0.0
    if alpha <= 0.0:
        return

    pen.save()
    pen.translate(x, y)
    pen.rotate(angle)
    pen.globalAlpha = alpha
    pen.lineCap = "round"
    pen.lineJoin = "round"

    _path(pen, -width / 2.0, 3.0, width, height, 5.0 * size)
    _paint(pen, WOOD_GRAIN, s.dark, 3.2 * size)

    # The opening stays bounded and flat; the live system pointer remains above this overlay.
    if open_amount > 0.025:
        pen.save()
        pen.globalAlpha *= open_amount
        _path(pen, -width / 2.0 + 2.0, 5.0, width - 4.0, height - 3.0, 3.0 * size)
        pen.fillStyle = VOID
        pen.fill()
        pen.strokeStyle = WOOD_LIGHT
        pen.lineWidth = 2.0 * size
        pen.stroke()
        pen.restore()

    # Foreshortening about the full hinge edge keeps the lid over the hole as it folds down.
    pen.save()
    pen.translate(-width / 2.0, 3.0)
    fold = max(0.09, math.cos(tilt))
    _path(pen, 0.0, 0.0, width, height * fold, 5.0 * size)
    _paint(pen, SIGNATURE, s.dark, 3.2 * size)
    pen.beginPath()
    for seam_x in (width / 3.0, width * 2.0 / 3.0):
        pen.moveTo(seam_x, 4.0 * size * fold)
        pen.lineTo(seam_x, (height - 4.0 * size) * fold)
    pen.strokeStyle = WOOD_GRAIN
    pen.lineWidth = 1.6 * size
    pen.stroke()
    pen.beginPath()
    pen.moveTo(7.0 * size, 12.0 * size * fold)
    pen.quadraticCurveTo(11.0 * size, 18.0 * size * fold, 8.0 * size, 29.0 * size * fold)
    pen.moveTo(width - 12.0 * size, 18.0 * size * fold)
    pen.quadraticCurveTo(width - 7.0 * size, 23.0 * size * fold, width - 10.0 * size, 35.0 * size * fold)
    pen.strokeStyle = WOOD_LIGHT
    pen.lineWidth = 1.3 * size
    pen.stroke()
    for hinge_x in (width * 0.17, width * 0.83):
        _path(pen, hinge_x - 4.0 * size, 1.0 * size * fold, 8.0 * size, 11.0 * size * fold, 1.3 * size)
        pen.fillStyle = STEEL
        pen.fill()
        pen.strokeStyle = INK
        pen.lineWidth = 1.3 * size
        pen.stroke()
        pen.beginPath()
        pen.moveTo(hinge_x - 2.0 * size, 4.0 * size * fold)
        pen.lineTo(hinge_x + 2.0 * size, 4.0 * size * fold)
        pen.strokeStyle = STEEL_LIGHT
        pen.lineWidth = 1.2 * size
        pen.stroke()
    _ellipse(pen, width / 2.0, height * 0.74 * fold, 4.5 * size, 3.5 * size * fold)
    pen.strokeStyle = INK
    pen.lineWidth = 3.5 * size
    pen.stroke()
    pen.strokeStyle = STEEL_LIGHT
    pen.lineWidth = 1.6 * size
    pen.stroke()
    pen.restore()

    if departing and t is not None and not s.reduced and drop > 0.0:
        pen.save()
        pen.globalAlpha *= 1.0 - effects.clamp(t / 0.34)
        pen.beginPath()
        _ellipse(pen, 0.0, (15.0 + drop * 0.65) * size, (4.5 - 2.0 * effects.clamp(t / 0.30)) * size,
                 (4.0 + 5.0 * effects.clamp(t / 0.18)) * size)
        pen.fillStyle = PAPER
        pen.fill()
        pen.strokeStyle = INK
        pen.lineWidth = 2.0 * size
        pen.stroke()
        pen.restore()

    if not departing or s.reduced and t is not None:
        ring_t = t if not departing else t / duration * 0.12
        ring_scale = 0.55 + 0.61 * _spring(ring_t) if not s.reduced else 0.78
        ring_alpha = alpha * (1.0 - effects.clamp((t - 0.30) / 0.26)) if not s.reduced else alpha * 0.8
        if ring_alpha > 0.0:
            pen.save()
            pen.globalAlpha = ring_alpha
            _ellipse(pen, 0.0, 22.0 * size, 34.0 * size * ring_scale, 34.0 * size * ring_scale * 0.72)
            pen.strokeStyle = PAPER if s.dark else INK
            pen.lineWidth = 6.0 * size
            pen.stroke()
            pen.strokeStyle = WOOD_LIGHT
            pen.lineWidth = 3.0 * size
            pen.stroke()
            pen.restore()

    pen.restore()


def _make():
    def depart(pen, s):
        _hatch(pen, s, True)

    def arrive(pen, s):
        _hatch(pen, s, False)

    return effects.Effect(
        "trapdoor", N_("Trapdoor"), "medium",
        N_("A timber hatch strains under pressure, folds into a dark opening as the pointer drops, then springs shut with a comic ring on arrival."),
        depart, arrive, DEPART_SECONDS, ARRIVE_SECONDS,
    )


EFFECTS = [_make()]
PACKS = {
    "trapdoor_sunday_print": (N_("Sunday print"), [SIGNATURE, STEEL, VOID]),
    "trapdoor_halftone": (N_("Halftone"), [SIGNATURE, STEEL, VOID]),
    "trapdoor_felt_tip": (N_("Felt tip"), [SIGNATURE, STEEL, VOID]),
}
