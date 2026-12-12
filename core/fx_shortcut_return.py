"""Compact native feedback for shortcut returns."""

import math

from core.i18n import N_
from . import effects


SECONDS = 0.76


def _hex(colour, dark, amount):
    r, g, b, _a = effects.parse_colour(colour)
    target = 1.0 if dark else 0.0
    r, g, b = (round((value + (target - value) * amount) * 255) for value in (r, g, b))
    return f"#{r:02x}{g:02x}{b:02x}"


def _place(s, width, height, dx=30.0, dy=26.0):
    x, y = s.point.x, s.point.y
    dx = dx if x < s.screen.w * 0.52 else -dx - width
    dy = dy if y < s.screen.h * 0.52 else -dy - height
    return (min(max(x + dx, 4.0), max(4.0, s.screen.w - width - 4.0)),
            min(max(y + dy, 4.0), max(4.0, s.screen.h - height - 4.0)))


def _alpha(t, duration=SECONDS):
    return 1.0 - effects.ease_out(effects.clamp((t - duration * 0.48) / (duration * 0.52)))


def _spring(t):
    return 1.0 - math.exp(-11.0 * t) * math.cos(15.0 * t)


def _fold_arrive(pen, s):
    t = s.since
    if t is None or t >= SECONDS:
        return
    alpha = 1.0 if s.reduced else _alpha(t)
    if alpha <= 0.0:
        return
    colour = (s.palette or ["#5fd4f4"])[0]
    dark = s.dark
    x, y = _place(s, 124.0, 104.0, 18.0, 8.0)
    progress = 0.5 if s.reduced else effects.clamp(_spring(t))
    angle = 0.12 if s.reduced else 1.42 * (1.0 - progress)
    spread = 40.0 * max(0.14, math.cos(angle))
    lift = 29.0 * math.sin(angle)
    pen.save()
    pen.globalAlpha = alpha
    # A quiet bent stroke keeps the fold tied to the landing point.
    pen.beginPath()
    pen.moveTo(x + 27, y + 72)
    pen.quadraticCurveTo(x + 62, y + 17, x + 100, y + 69)
    pen.strokeStyle = colour
    pen.lineWidth = 1.35
    pen.globalAlpha = alpha * 0.46
    pen.stroke()
    for side in (-1.0, 1.0):
        pen.beginPath()
        pen.moveTo(x + 62, y + 37)
        pen.lineTo(x + 62 + side * spread, y + 5 + lift)
        pen.lineTo(x + 62 + side * spread * 0.72, y + 70)
        pen.closePath()
        face = pen.createLinearGradient(x + 24, y + 12, x + 102, y + 72)
        face.addColorStop(0.0, _hex(colour, dark, 0.30 if side < 0 else 0.12))
        face.addColorStop(1.0, _hex(colour, dark, 0.72 if side < 0 else 0.58))
        pen.fillStyle = face
        pen.globalAlpha = alpha * (0.92 if side < 0 else 0.86)
        pen.fill()
        pen.strokeStyle = _hex(colour, dark, 0.08)
        pen.lineWidth = 0.9
        pen.stroke()
    pen.restore()


def _key_arrive(pen, s):
    t = s.since
    if t is None or t >= SECONDS:
        return
    alpha = 1.0 if s.reduced else _alpha(t)
    if alpha <= 0.0:
        return
    dark = s.dark
    palette = list(s.palette or ["#5fd4f4"])
    accent = palette[0]
    x, y = _place(s, 82.0, 72.0, 28.0, 24.0)
    bounce = 0.5 if s.reduced else effects.clamp(_spring(t * 0.85))
    press = 0.0 if s.reduced else math.exp(-t * 12.0) * math.cos(t * 20.0)
    pen.save()
    pen.globalAlpha = alpha
    # Two offset silhouettes give the small key a soft, readable lift.
    for offset, opacity in ((7.0, 0.08), (4.0, 0.13), (2.0, 0.18)):
        effects.round_rect(pen, x + 4, y + 4 + offset, 72, 54, 12)
        pen.fillStyle = "#000000" if dark else "#293542"
        pen.globalAlpha = alpha * opacity
        pen.fill()
    pen.globalAlpha = alpha
    scale = 0.86 + (0.14 * bounce if not s.reduced else 0.0)
    pen.translate(x + 40, y + 31 + (1.0 - bounce) * 5.0 * press)
    pen.scale(scale, scale)
    pen.translate(-40, -31)
    effects.round_rect(pen, 4, 4, 72, 54, 12)
    pen.fillStyle = _hex(accent, dark, 0.82)
    pen.fill()
    effects.round_rect(pen, 2, 1, 72, 54, 12)
    face = pen.createLinearGradient(0, 1, 0, 55)
    face.addColorStop(0.0, _hex(accent, dark, 0.82))
    face.addColorStop(1.0, _hex(accent, dark, 0.52))
    pen.fillStyle = face
    pen.fill()
    pen.strokeStyle = _hex(accent, dark, 0.12)
    pen.lineWidth = 1.0
    pen.stroke()
    # Return arrow: rise, turn left, and finish with a short open head.
    pen.beginPath()
    pen.moveTo(48, 16)
    pen.lineTo(48, 26)
    pen.quadraticCurveTo(48, 31, 43, 31)
    pen.lineTo(27, 31)
    pen.moveTo(35, 24)
    pen.lineTo(27, 31)
    pen.lineTo(35, 38)
    pen.lineCap = pen.lineJoin = "round"
    pen.strokeStyle = "#e9f5ff" if dark else "#17293a"
    pen.lineWidth = 2.1
    pen.globalAlpha = alpha * 0.96
    pen.stroke()
    pen.beginPath()
    pen.moveTo(14, 9)
    pen.lineTo(61, 9)
    pen.strokeStyle = "#ffffff"
    pen.lineWidth = 0.8
    pen.globalAlpha = alpha * (0.32 if dark else 0.62)
    pen.stroke()
    pen.restore()


def _quiet_depart(_pen, _s):
    return None


EFFECTS = [
    effects.Effect("home_fold", N_("Home fold"), "medium",
                   N_("A hinged fold opens beside the pointer after a shortcut return."),
                   _quiet_depart, _fold_arrive, 0.0, SECONDS),
    effects.Effect("key_imprint", N_("Key imprint"), "quiet",
                   N_("A small return key presses and releases beside the pointer."),
                   _quiet_depart, _key_arrive, 0.0, SECONDS),
]

PACKS = {}
