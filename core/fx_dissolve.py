"""A fine particle pointer, dispersed on departure and gathered on arrival."""

from core.i18n import N_
import math
from functools import lru_cache
from .effects import Effect, clamp, ease_out, hash_n


# Even the longest supported pace (2.5) finishes the flecks within 350 ms.
SECONDS = 0.14
_ROWS = ("x", "xx", "xxx", "xxxx", "xxxxx", "xxxxxx", "xxxxxxx",
         "xxxxxxxx", "xxxxxxxxx", "xxxxxx", "xx  xxx", "x    xxx", "      xx")
_PARTICLES = tuple((col * 1.8, row * 1.8, 0.7 + hash_n(row * 13 + col))
                   for row, cells in enumerate(_ROWS) for col, cell in enumerate(cells) if cell == "x")


@lru_cache(maxsize=8)
def _pixels(snapshot):
    # shortcut: sample large cursors into 1024 blocks; use image masks if native fidelity fails.
    step = math.ceil(math.sqrt(snapshot.width * snapshot.height / 1024))
    while math.ceil(snapshot.width / step) * math.ceil(snapshot.height / step) > 1024:
        step += 1
    groups = {}
    for y in range(0, snapshot.height, step):
        for x in range(0, snapshot.width, step):
            offset = (y * snapshot.width + x) * 4
            rgba = tuple(snapshot.rgba[offset:offset + 4])
            if rgba[3]:
                groups.setdefault(rgba, []).append((x, y, min(step, snapshot.width - x),
                                                    min(step, snapshot.height - y)))
    return groups


def _captured(pen, s, arriving, snapshot, u):
    spread = (1.0 - ease_out(u)) if arriving else ease_out(u)
    if s.reduced:
        spread = 0.0
    alpha = ease_out(u) if arriving else 1.0 - u
    k = snapshot.scale
    hx, hy = snapshot.hotspot
    for rgba, pixels in _pixels(snapshot).items():
        pen.fillStyle = tuple(value / 255.0 for value in rgba)
        pen.globalAlpha = alpha
        for start in range(0, len(pixels), 256):
            pen.beginPath()
            for x, y, width, height in pixels[start:start + 256]:
                drift = 0.7 + hash_n(y * snapshot.width + x)
                dx = (x - snapshot.width / 2) * spread * drift
                dy = (y - snapshot.height / 2) * spread * drift
                pen.rect(s.point.x + (x - hx + dx) / k,
                         s.point.y + (y - hy + dy) / k, width / k, height / k)
            pen.fill()


def _draw(pen, s, arriving):
    since = s.since
    if since is not None and since >= SECONDS:
        return
    pushing = not arriving and since is None
    u = 0.0 if pushing else clamp((since or 0.0) / SECONDS)
    snapshot = getattr(s, "cursor_snapshot", None)
    if snapshot is not None:
        if not pushing:
            _captured(pen, s, arriving, snapshot, u)
        return
    if pushing:
        spread, alpha = 0.12 * s.pressure, s.pressure
    else:
        spread = 1.4 * (1.0 - ease_out(u) if arriving else ease_out(u))
        alpha = (0.25 + 0.75 * ease_out(u)) * (1.0 - clamp((u - 0.65) / 0.35)) if arriving else 1.0 - u
    if s.reduced:
        spread = 0.0
        if arriving:
            alpha = 4.0 * u * (1.0 - u)
    lip = s.notch.h if s.method == "notch" and getattr(s, "notch", None) is not None else 0.0
    x = clamp(s.point.x, 2.0, s.screen.w - 20.0)
    y = clamp(s.point.y, lip + 2.0, s.screen.h - 27.0)
    colours = s.palette or ("#55d8f4",)
    # Batch the flecks by pigment; native replay builds at most six paths per frame.
    for pigment, colour in enumerate(colours[:3]):
        particles = []
        for index in range(pigment, len(_PARTICLES), min(3, len(colours))):
            px, py, drift = _PARTICLES[index]
            particles.append((clamp(x + px + (px - 7.2) * spread * drift, 1.0, s.screen.w - 2.0),
                              clamp(y + py + (py - 10.8) * spread * drift, lip + 1.0, s.screen.h - 2.0)))
        pen.globalAlpha = alpha * 0.95
        for size, ink in ((2.0, "#000000" if s.dark else "#ffffff"), (1.1, colour)):
            pen.beginPath()
            for px, py in particles:
                pen.rect(px - size / 2, py - size / 2, size, size)
            pen.fillStyle = ink
            pen.fill()


EFFECTS = [Effect("dissolve", N_("Dissolve"), "quiet",
                  N_("Fine particles disperse from the pointer and gather where it arrives."),
                  lambda pen, s: _draw(pen, s, False), lambda pen, s: _draw(pen, s, True),
                  SECONDS, SECONDS)]
PACKS = {}
