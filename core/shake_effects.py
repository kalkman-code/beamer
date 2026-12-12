"""Native particle frames for the optional shake-to-come-home finish."""

import math

from .effects import Pen, TAU, clamp

STYLES = ("standard", "cloud-dust", "firefly-flick")
DURATION = 0.9


def _circle(pen, x, y, radius, colour, alpha):
    if radius <= 0 or alpha <= 0:
        return
    gradient = pen.createRadialGradient(x, y, 0, x, y, radius)
    gradient.addColorStop(0, colour)
    gradient.addColorStop(0.42, colour + "80")
    gradient.addColorStop(1, colour + "00")
    pen.fillStyle = gradient
    pen.globalAlpha = clamp(alpha)
    pen.beginPath()
    pen.arc(x, y, radius, 0, TAU)
    pen.fill()


def frame(style, elapsed, point, *, dark=True, reduced=False):
    """Return one frame at desktop point `point`; standard and reduced motion draw nothing."""
    if style not in STYLES or style == "standard" or reduced or elapsed < 0 or elapsed >= DURATION:
        return None
    x, y = point
    pen = Pen((64, 512))
    if style == "cloud-dust":
        colour = "#b8c5d2" if dark else "#60758b"
        for index in range(16):
            delay = (index % 5) * 0.018
            age = elapsed - delay
            if age < 0:
                continue
            angle = index * 2.399963
            speed = 48 + index * 29 % 100
            drag = (1 - math.exp(-age * 3.2)) / 3.2
            radius = (34 + index * 13 % 24) * (0.55 + age * 1.5)
            px = x + (index % 5) * 9 + math.cos(angle) * speed * drag + age * 13
            py = y - 8 + index // 5 * 6 + math.sin(angle) * speed * drag - age * 38 - age * age * 11
            fade = math.sin(min(1, age / 0.12) * math.pi / 2) * max(0, 1 - age / DURATION) ** 1.7 * 0.32
            _circle(pen, px, py, radius, colour, fade)
        for index in range(10):
            angle = index * 2.399963
            px = x + 4 + math.cos(angle) * elapsed * 110
            py = y + math.sin(angle) * elapsed * 80 + elapsed * elapsed * 42
            _circle(pen, px, py, 3.5, "#ffbd55" if dark else "#a55b13",
                    max(0, 1 - elapsed / 0.65) ** 2 * 0.28)
    else:
        for index in range(15):
            age = max(0, elapsed - (index % 3) * 0.012)
            angle = index * 2.399963
            speed = 65 + index * 31 % 100
            drag = (1 - math.exp(-age * 3.0)) / 3.0
            px = x + math.cos(angle) * speed * drag
            py = y + math.sin(angle) * speed * drag + age * age * 45
            fade = max(0, 1 - age / (0.38 + index % 5 * 0.07)) ** 1.4
            _circle(pen, px, py, 22, "#ffb94f", fade * 0.12)
            _circle(pen, px, py, 4.2 + age * 4, "#ffd06c", fade * 0.58)
            _circle(pen, px, py, 1.2, "#fff5d0" if dark else "#9b5f13", fade)
    return pen if pen.ops else None
