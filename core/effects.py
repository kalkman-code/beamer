"""Crossing effects: the departure and arrival animations, drawn once here and replayed natively by
each app.

An effect draws into a Pen, which offers the part of the HTML canvas API the original designs were
written against, so each fx_*.py module is a line-for-line port of its design's animation logic. The
Pen does not draw: it records operations in screen points with every transform already applied, arcs
already turned into curves, and colours already parsed. The Mac replays them into Core Graphics and
Windows into QPainter, both checked against the original animation for fidelity.

`Player` owns the timing both apps share: pressure, the quarter ticks, breakthrough, the departure
finishing and the arrival playing out, so an effect looks the same on both machines.
"""

from __future__ import annotations

import colorsys
import functools
import math
import random
import re
from types import SimpleNamespace

from . import custom_colours
from core.i18n import N_

TAU = math.pi * 2.0
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def hash_n(n):
    """The harness's stable pseudo-random number in [0, 1) for integer `n`; the designs' only
    randomness, so every frame is a function of its state."""
    x = math.sin(n * 127.1 + 311.7) * 43758.5453
    return x - math.floor(x)


def clamp(v, a=0.0, b=1.0):
    # max(a, min(b, v)) without the calls, NaN included (it gives b); the designs call this a
    # million times a second.
    v = v if v < b else b
    return v if v > a else a


def lerp(a, b, u):
    return a + (b - a) * u


def ease_out(u):
    return 1.0 - (1.0 - u) ** 3


def ease_in_out(u):
    return 2.0 * u * u if u < 0.5 else 1.0 - ((-2.0 * u + 2.0) ** 2) / 2.0


_NAMED = {"black": (0.0, 0.0, 0.0, 1.0), "white": (1.0, 1.0, 1.0, 1.0), "transparent": (0.0, 0.0, 0.0, 0.0)}
_RGB = re.compile(r"rgba?\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)\s*(?:,\s*([-\d.]+)\s*)?\)$")


def parse_colour(value):
    """A CSS colour as the designs write them, "#rgb", "#rrggbb", "#rrggbbaa", "rgb()" or "rgba()",
    or an (r, g, b[, a]) tuple of 0 to 1 floats, as (r, g, b, a) floats. Anything else is black, as
    a canvas would leave the previous style; a design that relies on that is a bug to fix there."""
    if isinstance(value, tuple):
        return value if len(value) == 4 else (value[0], value[1], value[2], 1.0)
    return _parse_text(str(value))


@functools.lru_cache(maxsize=4096)
def _parse_text(value):
    """parse_colour for text. Cached: the heavier effects parse the same few colours a hundred
    times a frame."""
    text = value.strip().lower()
    if text in _NAMED:
        return _NAMED[text]
    if text.startswith("#"):
        digits = text[1:]
        if len(digits) in (3, 4):
            digits = "".join(c * 2 for c in digits)
        if len(digits) in (6, 8):
            parts = [int(digits[i:i + 2], 16) / 255.0 for i in range(0, len(digits), 2)]
            return tuple(parts) if len(parts) == 4 else (parts[0], parts[1], parts[2], 1.0)
    match = _RGB.match(text)
    if match:
        r, g, b = (clamp(float(match.group(i)) / 255.0) for i in (1, 2, 3))
        a = clamp(float(match.group(4))) if match.group(4) is not None else 1.0
        return (r, g, b, a)
    return (0.0, 0.0, 0.0, 1.0)


# The least HLS lightness a colour is drawn at on a dark wallpaper, and the most on a light one
# by the effects in LIGHT_AS_GIVEN.
DARK_FLOOR = 0.45
LIGHT_CEILING = 0.6


def legible(palette, dark, fx=None):
    lifted = _legible(tuple(palette), bool(dark), getattr(fx, "id", None) in LIGHT_AS_GIVEN)
    return _palette_result(palette, lifted)


@functools.lru_cache(maxsize=64)
def _legible(palette, dark, as_given):
    """`palette` as `fx` draws it. On a dark wallpaper every colour darker than DARK_FLOOR is
    lifted to it, keeping its hue and saturation: the Ink packs lead with near-black inks and Ember
    ends on a deep red, and effects that drew those, additively on dark most of all, all but
    vanished. On a light one the effects that draw a pack's colours as given have every colour
    lighter than LIGHT_CEILING brought down to it, as Mono, Pearl and Contrast all but vanished."""
    if not dark and palette in NEW_LIGHT_PACKS:
        return tuple(NEW_LIGHT_PACKS[palette])
    if dark and palette in NEW_DARK_PACKS:
        return tuple(NEW_DARK_PACKS[palette])
    if dark:
        low, high = DARK_FLOOR, 1.0
    elif as_given:
        low, high = 0.0, LIGHT_CEILING
    else:
        return palette
    out = []
    for colour in palette:
        r, g, b, _a = parse_colour(colour)
        h, lightness, sat = colorsys.rgb_to_hls(r, g, b)
        if not low <= lightness <= high:
            r, g, b = colorsys.hls_to_rgb(h, clamp(lightness, low, high), sat)
        out.append("#%02x%02x%02x" % tuple(int(round(v * 255)) for v in (r, g, b)))
    return tuple(out)


def _palette_result(source, colours):
    angle = getattr(source, "angle", None)
    return custom_colours.Palette(colours, angle) if angle is not None else list(colours)


def _apply(m, x, y):
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _multiply(m, n):
    """m then n in canvas order: the result maps a point through n first, then m."""
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (a * a2 + c * b2, b * a2 + d * b2, a * c2 + c * d2, b * c2 + d * d2, a * e2 + c * f2 + e, b * e2 + d * f2 + f)


def _scale_of(m):
    return math.sqrt(abs(m[0] * m[3] - m[1] * m[2]))


from . import design_policy


class Gradient:
    """A canvas gradient, its geometry already in screen points. `kind` is "linear" (x0, y0, x1, y1),
    "radial" (x0, y0, r0, x1, y1, r1) or "conic" (start angle, cx, cy); stops are (offset, rgba)."""

    def __init__(self, kind, geometry):
        self.kind = kind
        self.geometry = geometry
        self.stops = []

    def addColorStop(self, offset, colour):
        if len(self.stops) >= design_policy.MAX_STOPS:
            raise design_policy.RenderLimit("gradient stop budget exceeded")
        design_policy.finite((offset,))
        self.stops.append((clamp(float(offset)), parse_colour(colour)))


class Mask:
    """Opacity steps along one screen axis, the line (x0, y0, x1, y1) already in screen points.
    Cell k spans `edges[k]` to `edges[k + 1]` of the way along the line and has opacity
    `values[k]`; past either end the end cell carries on, so the path, not the mask, is the edge.
    Replay resolves the cells per device pixel by coverage, which is what the same cells drawn as
    abutting antialiased rects add up to under "lighter", without their seams."""

    def __init__(self, geometry, edges, values):
        self.geometry = geometry
        self.edges = tuple(edges)
        self.values = tuple(values)
        design_policy.validate_mask(self)

    def _key(self):
        return self.geometry, self.edges, self.values

    def __eq__(self, other):
        return isinstance(other, Mask) and self._key() == other._key()

    def __hash__(self):
        return hash(self._key())


def mask_coverage(mask, a, b, first, count):
    """`mask`'s opacity for device pixels `first` to `first + count` along its axis, where its
    line runs from device coordinate `a` to `b` (either way round): each pixel the coverage-weighted
    mean of the cells over it, the end cells extended past the line's ends."""
    edges, values = mask.edges, mask.values
    span = b - a
    points = [a + edge * span for edge in edges]
    if span < 0:
        points.reverse()
        values = values[::-1]
    out = [0.0] * count
    last = first + count
    # The end cells carry on past the line, as far as the pixels asked for.
    points[0] = min(points[0], first)
    points[-1] = max(points[-1], last)
    for k, value in enumerate(values):
        lo, hi = max(points[k], first), min(points[k + 1], last)
        if hi <= lo or value <= 0.0:
            continue
        pixel = math.floor(lo)
        while pixel < hi:
            out[pixel - first] += value * (min(hi, pixel + 1) - max(lo, pixel))
            pixel += 1
    return [min(1.0, value) for value in out]


class Pen:
    """The recording canvas. Style properties keep their canvas names so ports stay line-for-line.

    `ops` is a list of ("fill", path, paint, alpha, composite, rule),
    ("masked", path, paint, alpha, composite, rule, masks), a fill whose opacity is also every
    Mask in `masks`, and
    ("stroke", path, paint, alpha, composite, width, cap, join), where path is a list of
    ("M", x, y), ("L", x, y), ("Q", cx, cy, x, y), ("C", c1x, c1y, c2x, c2y, x, y) and ("Z",),
    and paint is an rgba tuple or a Gradient. `bounds` is a conservative box round everything drawn."""

    def __init__(self, limits=None):
        self.ops = []
        self.limits = limits or (design_policy.MAX_OPS, design_policy.MAX_SEGMENTS)
        self._segments = 0
        self.bounds = None
        self._stack = []
        self._path = design_policy.BoundedPath()
        self._kept = (None, 0, None, None)
        self._start = None
        self._current = None
        self.fillStyle = "#000"
        self.strokeStyle = "#000"
        self.lineWidth = 1.0
        self.lineCap = "butt"
        self.lineJoin = "miter"
        self.globalAlpha = 1.0
        self.globalCompositeOperation = "source-over"
        self._matrix = IDENTITY
        # (left, top, right, bottom) of the display this Pen is for, which the replay clips to.
        self.clip = None

    def save(self):
        self._stack.append((self.fillStyle, self.strokeStyle, self.lineWidth, self.lineCap, self.lineJoin,
                            self.globalAlpha, self.globalCompositeOperation, self._matrix))

    def restore(self):
        if self._stack:
            (self.fillStyle, self.strokeStyle, self.lineWidth, self.lineCap, self.lineJoin,
             self.globalAlpha, self.globalCompositeOperation, self._matrix) = self._stack.pop()

    def transform(self, a, b, c, d, e, f):
        self._matrix = _multiply(self._matrix, (a, b, c, d, e, f))

    def setTransform(self, a, b, c, d, e, f):
        self._matrix = (a, b, c, d, e, f)

    def translate(self, x, y):
        self.transform(1, 0, 0, 1, x, y)

    def scale(self, x, y):
        self.transform(x, 0, 0, y, 0, 0)

    def rotate(self, angle):
        cos, sin = math.cos(angle), math.sin(angle)
        self.transform(cos, sin, -sin, cos, 0, 0)

    def beginPath(self):
        self._path = design_policy.BoundedPath()
        self._start = None
        self._current = None

    def moveTo(self, x, y):
        a, b, c, d, e, f = self._matrix
        px, py = a * x + c * y + e, b * x + d * y + f
        self._path.append(("M", px, py))
        self._start = self._current = (px, py)

    def lineTo(self, x, y):
        if self._current is None:
            self.moveTo(x, y)
            return
        a, b, c, d, e, f = self._matrix
        px, py = a * x + c * y + e, b * x + d * y + f
        self._path.append(("L", px, py))
        self._current = (px, py)

    def polyline(self, points):
        """moveTo the first of `points` and lineTo the rest, as that loop of calls would record, with
        the matrix applied once and the numbers checked together."""
        a, b, c, d, e, f = self._matrix
        segments = [("L" if i else "M", a * x + c * y + e, b * x + d * y + f) for i, (x, y) in enumerate(points)]
        if not segments:
            return
        if len(self._path) + len(segments) > design_policy.MAX_PATH:
            raise design_policy.RenderLimit("drawing path budget exceeded")
        design_policy.finite_bulk([v for segment in segments for v in segment[1:]])
        list.extend(self._path, segments)
        self._start = segments[0][1:]
        self._current = segments[-1][1:]

    def quadraticCurveTo(self, cx, cy, x, y):
        if self._current is None:
            self.moveTo(cx, cy)
        c = _apply(self._matrix, cx, cy)
        p = _apply(self._matrix, x, y)
        self._path.append(("Q",) + c + p)
        self._current = p

    def bezierCurveTo(self, c1x, c1y, c2x, c2y, x, y):
        if self._current is None:
            self.moveTo(c1x, c1y)
        a, b, c, d, e, f = self._matrix
        px, py = a * x + c * y + e, b * x + d * y + f
        self._path.append(("C", a * c1x + c * c1y + e, b * c1x + d * c1y + f,
                           a * c2x + c * c2y + e, b * c2x + d * c2y + f, px, py))
        self._current = (px, py)

    def closePath(self):
        if self._current is not None:
            self._path.append(("Z",))
            self._current = self._start

    def rect(self, x, y, w, h):
        self.moveTo(x, y)
        self.lineTo(x + w, y)
        self.lineTo(x + w, y + h)
        self.lineTo(x, y + h)
        self.closePath()
        self.moveTo(x, y)

    def arc(self, x, y, r, a0, a1, anticlockwise=False):
        """Canvas arc semantics: a line from the current point to the arc's start, then the sweep,
        drawn as cubic curves in user space so any transform, mirrors included, stays exact."""
        r = abs(r)
        if anticlockwise:
            sweep = -TAU if a0 - a1 >= TAU else -((a0 - a1) % TAU)
        else:
            sweep = TAU if a1 - a0 >= TAU else (a1 - a0) % TAU
        sx, sy = x + r * math.cos(a0), y + r * math.sin(a0)
        if self._current is None:
            self.moveTo(sx, sy)
        else:
            self.lineTo(sx, sy)
        if sweep == 0.0 or r == 0.0:
            return
        # An eighth of a turn per curve: a quarter's error, 0.03% of the radius at its midpoint,
        # moved the antialiasing of thin stroked rings visibly against a native arc.
        pieces = max(1, int(math.ceil(abs(sweep) / (math.pi / 4.0) - 1e-9)))
        step = sweep / pieces
        k = 4.0 / 3.0 * math.tan(step / 4.0)
        angle = a0
        c0, s0 = math.cos(angle), math.sin(angle)
        for _ in range(pieces):
            end = angle + step
            c1, s1 = math.cos(end), math.sin(end)
            self.bezierCurveTo(x + r * (c0 - k * s0), y + r * (s0 + k * c0),
                               x + r * (c1 + k * s1), y + r * (s1 - k * c1),
                               x + r * c1, y + r * s1)
            angle, c0, s0 = end, c1, s1

    def createLinearGradient(self, x0, y0, x1, y1):
        return Gradient("linear", _apply(self._matrix, x0, y0) + _apply(self._matrix, x1, y1))

    def createRadialGradient(self, x0, y0, r0, x1, y1, r1):
        k = _scale_of(self._matrix)
        return Gradient("radial", _apply(self._matrix, x0, y0) + (r0 * k,) + _apply(self._matrix, x1, y1) + (r1 * k,))

    def createConicGradient(self, angle, x, y):
        m = self._matrix
        return Gradient("conic", (angle + math.atan2(m[1], m[0]),) + _apply(m, x, y))

    def _snapshot(self):
        path, length, copy, _extent = self._kept
        if path is not self._path or length != len(path):
            copy = list(self._path)
            self._kept = (self._path, len(copy), copy, None)
        return copy

    def _extent_of(self, path):
        held = self._kept
        if held[2] is path and held[3] is not None:
            return held[3]
        xs, ys = [], []
        for segment in path:
            xs.extend(segment[1::2])
            ys.extend(segment[2::2])
        extent = (min(xs), min(ys), max(xs), max(ys)) if xs else ()
        if held[2] is path:
            self._kept = held[:3] + (extent,)
        return extent

    def fill(self, rule="nonzero"):
        if self._path:
            self._record(("fill", self._snapshot(), self._paint(self.fillStyle), clamp(self.globalAlpha),
                          self.globalCompositeOperation, rule), 0.0)

    def stroke(self):
        if self._path and self.lineWidth > 0:
            width = self.lineWidth * _scale_of(self._matrix)
            self._record(("stroke", self._snapshot(), self._paint(self.strokeStyle), clamp(self.globalAlpha),
                          self.globalCompositeOperation, width, self.lineCap, self.lineJoin), width)

    def portal_image(self, frame, x, y, width, height):
        """Keep the screen upright beneath the transformed aperture, with a proportional cover crop."""
        if not self._path:
            return
        corners = [_apply(self._matrix, px, py)
                   for px, py in ((x, y), (x+width, y), (x, y+height), (x+width, y+height))]
        left, top = min(p[0] for p in corners), min(p[1] for p in corners)
        right, bottom = max(p[0] for p in corners), max(p[1] for p in corners)
        scale = max((right-left)/frame.width, (bottom-top)/frame.height)
        image_width, image_height = frame.width*scale, frame.height*scale
        origin = ((left+right-image_width)/2, (top+bottom-image_height)/2)
        right = (origin[0]+image_width, origin[1])
        bottom = (origin[0], origin[1]+image_height)
        self._record(('image', self._snapshot(), frame, clamp(self.globalAlpha),
                      'source-over', origin+right+bottom), 0.0)

    def fillRect(self, x, y, w, h):
        saved = (self._path, self._start, self._current)
        self.beginPath()
        self.rect(x, y, w, h)
        self.fill()
        self._path, self._start, self._current = saved

    def createMask(self, x0, y0, x1, y1, edges, values):
        """A Mask along the line from (x0, y0) to (x1, y1), which must stay level or upright."""
        return Mask(_apply(self._matrix, x0, y0) + _apply(self._matrix, x1, y1), edges, values)

    def fillRectMasked(self, x, y, w, h, masks):
        """fillRect, its opacity also each of `masks` (no canvas equivalent)."""
        saved = (self._path, self._start, self._current)
        self.beginPath()
        self.rect(x, y, w, h)
        if self._path:
            self._record(("masked", self._snapshot(), self._paint(self.fillStyle), clamp(self.globalAlpha),
                          self.globalCompositeOperation, "nonzero", tuple(masks)), 0.0)
        self._path, self._start, self._current = saved

    @staticmethod
    def _paint(style):
        return style if isinstance(style, Gradient) else parse_colour(style)

    def _record(self, op, width):
        if len(self.ops) >= self.limits[0] or self._segments + len(op[1]) > self.limits[1]:
            raise design_policy.RenderLimit("drawing recording budget exceeded")
        design_policy.finite((op[3], width))
        if op[3] <= 0.0:
            return
        paint = op[2]
        if op[0] != 'image' and not isinstance(paint, Gradient) and paint[3] <= 0.0:
            return
        extent = self._extent_of(op[1])
        if not extent:
            return
        pad = width / 2.0 + (width * 5.0 if op[0] == "stroke" and op[7] == "miter" else 0.0) + 2.0
        box = (extent[0] - pad, extent[1] - pad, extent[2] + pad, extent[3] + pad)
        if self.bounds is None:
            self.bounds = box
        else:
            b = self.bounds
            self.bounds = (min(b[0], box[0]), min(b[1], box[1]), max(b[2], box[2]), max(b[3], box[3]))
        self.ops.append(op)
        self._segments += len(op[1])


def round_rect(pen, x, y, w, h, r):
    """The harness's BeamerDraw.roundRect: a new path, not a fill."""
    pen.beginPath()
    pen.moveTo(x + r, y)
    _arc_to(pen, x + w, y, x + w, y + h, r)
    _arc_to(pen, x + w, y + h, x, y + h, r)
    _arc_to(pen, x, y + h, x, y, r)
    _arc_to(pen, x, y, x + w, y, r)
    pen.closePath()


def _arc_to(pen, x1, y1, x2, y2, r):
    """canvas arcTo from the pen's current point, in user space. Only round_rect uses it, whose
    corners are always right angles, so the tangent points are r along each side."""
    m = pen._matrix
    inverse = _invert(m)
    x0, y0 = _apply(inverse, *pen._current)
    d1 = math.hypot(x1 - x0, y1 - y0) or 1.0
    d2 = math.hypot(x2 - x1, y2 - y1) or 1.0
    ax, ay = x1 - (x1 - x0) / d1 * r, y1 - (y1 - y0) / d1 * r
    bx, by = x1 + (x2 - x1) / d2 * r, y1 + (y2 - y1) / d2 * r
    pen.lineTo(ax, ay)
    k = 0.5522847498
    pen.bezierCurveTo(ax + (x1 - ax) * k, ay + (y1 - ay) * k, bx + (x1 - bx) * k, by + (y1 - by) * k, bx, by)


def _invert(m):
    a, b, c, d, e, f = m
    det = a * d - b * c or 1.0
    return (d / det, -b / det, -c / det, a / det, (c * f - d * e) / det, (b * e - a * f) / det)


def point(x, y):
    return SimpleNamespace(x=float(x), y=float(y))


def state(screen_w, screen_h, os_name, method, palette, *, reduced=False, dark=True, notch=None,
          effect_size="medium", effect_size_fraction=None, **fields):
    """The `s` an effect reads, with the harness's field names. Departure passes region, point,
    along (the fraction along the edge), pressure, tick (the last quarter tick, or None) and since
    (seconds since breakthrough); arrival passes point, edge and since (seconds since landing)."""
    s = SimpleNamespace(
        screen=SimpleNamespace(w=float(screen_w), h=float(screen_h), os=os_name),
        method=method, palette=_palette_result(palette, palette), reduced=bool(reduced), scale=1.0, dark=bool(dark),
        effect_size=effect_size, effect_size_fraction=effect_size_fraction, hash=hash_n, memo={},
    )
    if notch is not None:
        s.notch = SimpleNamespace(**notch)
    for key, value in fields.items():
        setattr(s, key, value)
    return s


def nearest_edge(x, y, w, h):
    """The screen edge closest to (x, y). A switch arrival is oriented by it: every effect reads
    `s.edge`, and the ones that would draw at the edge itself look for method "switch" instead."""
    return min((("left", x), ("right", w - x), ("top", y), ("bottom", h - y)), key=lambda pair: pair[1])[0]


def display_for(at, displays):
    """The display in `displays`, each (x, y, w, h), that holds the point `at`, else the nearest,
    and `at` moved onto it: a point on no display is where the OS puts the pointer, on the nearest."""
    x, y = at

    def gap(rect):
        rx, ry, rw, rh = rect
        return math.hypot(max(rx - x, 0.0, x - (rx + rw - 1.0)), max(ry - y, 0.0, y - (ry + rh - 1.0)))

    rx, ry, rw, rh = (float(v) for v in min(displays, key=gap))
    return (rx, ry, rw, rh), (min(max(float(x), rx), rx + rw - 1.0), min(max(float(y), ry), ry + rh - 1.0))


class Effect:
    def __init__(self, id, name, intensity, blurb, depart, arrive, depart_seconds, arrive_seconds):
        self.id = id
        self.name = name
        self.intensity = intensity
        self.blurb = blurb
        self.depart = depart
        self.arrive = arrive
        self.depart_seconds = min(0.8, float(depart_seconds))
        self.arrive_seconds = min(0.8, float(arrive_seconds))


def _light_aperture(pen, state, departing):
    from .fx_light import _aperture
    _aperture(pen, state, departing)


# Every direction built, in the order the Design pages list them: each direction's quiet, medium
# and showpiece effect, and its colour packs. Ids are settings values, so never rename one.
ALL_DIRECTIONS = (
    ("fx_two_portals", N_("Two portals"), ("two_portals",), ("linked_portals",)),
    ("fx_ko_burst", N_("Knock-out burst"), ("ko_burst",), ("ko_burst_sunday_print", "ko_burst_halftone", "ko_burst_felt_tip")),
    ("fx_bubble", N_("Bubble"), ("bubble",), ("bubble_print",)),
    ("fx_membrane", N_("Membrane"), ("skin", "film", "rupture"), ("oil_slick", "soap_bubble", "pearl", "opal", "sea_glass")),
    ("fx_pipe_pop", N_("Pipe pop"), ("pipe_pop",), ("pipe_pop_sunday_print", "pipe_pop_halftone", "pipe_pop_felt_tip")),
    ("fx_sparks", N_("Sparks"), ("flint", "filings", "discharge"), ("ember", "forge", "sparkler_gold", "arc", "magnesium")),
    ("fx_instrument", N_("Instrument"), ("rule", "gauge", "rangefinder"), ("phosphor", "sodium", "contrast", "ruby", "cobalt")),
    ("fx_folio", N_("Folio"), ("crease", "pleat", "concertina"), ("vellum", "carbon_copy", "marbled", "moss", "plum")),
    ("fx_selvedge", N_("Selvedge"), ("thread", "weave", "jacquard"), ("flax", "madder", "tide", "woad", "saffron")),
    ("fx_swirl_gate", N_("Swirl gate"), ("swirl_gate",), ("swirl_gate_sunday_print", "swirl_gate_halftone", "swirl_gate_felt_tip")),
    ("fx_rocket", N_("Rocket"), ("rocket_spark", "rocket", "rocket_blast"), ("smoke_ink",)),
    ("fx_ink_splat", N_("Ink splat"), ("ink-splat",), ("ink_splat_sunday_print",)),
    ("fx_lightning_hop", N_("Lightning hop"), ("lightning_hop",), ("storm", "alloy", "static")),
    ("fx_slingshot", N_("Slingshot"), ("slingshot",), ("elastic",)),
    ("fx_trapdoor", N_("Cartoon exits"), ("trapdoor",), ("trapdoor_sunday_print", "trapdoor_halftone", "trapdoor_felt_tip")),
    ("fx_charge_orb", N_("Charge"), ("charge_orb",), ("ion_drive", "solar_arc", "prismatic")),
    ("fx_pointer_handoff", N_("Pointer handoff"), ("circuit_run", "shadow_handoff"), ()),
    ("fx_dissolve", N_("Dissolve"), ("dissolve",), ()),
)
SWITCH_DIRECTIONS = (
    ("fx_shortcut_return", N_("Shortcut return"), ("home_fold", "key_imprint"), ()),
)
STAND_INS = {"capillary": "glow", "viscous_drop": "glow", "sumi_bloom": "glow",
             "indigo_ink": "colourful", "matcha": "colourful", "terracotta": "colourful",
             "light_slit": "beam", "hyperdrive": "glow", "wormhole": "glow",
             "neon": "colourful", "vaporwave": "colourful", "cyber": "colourful",
             "dig_through": "glow", "clay": "colourful", "blink": "glow",
             "blink_sunday_print": "colourful", "blink_halftone": "colourful",
             "blink_felt_tip": "colourful", "painted_tunnel": "glow", "brushwork": "colourful",
             "paper-tear": "glow", "plain_paper": "colourful", "warm_paper": "colourful",
             "blue_paper": "colourful", "whoosh": "glow", "speed": "colourful",
             "teleporter": "glow", "scanline": "colourful"}
RETIRED_EFFECTS = ("capillary", "viscous_drop", "sumi_bloom", "light_slit", "hyperdrive", "wormhole",
                   "dig_through", "blink", "painted_tunnel", "paper-tear", "whoosh", "teleporter")
DIRECTIONS = ALL_DIRECTIONS
EFFECT_IDS = ("aperture",) + tuple(effect for _module, _name, effects, _packs in DIRECTIONS for effect in effects)
SWITCH_ONLY_EFFECT_IDS = tuple(effect for _module, _name, effects, _packs in SWITCH_DIRECTIONS for effect in effects)
# The effects whose designs draw a pack's colours as given on a light wallpaper; the others shade
# them for light themselves.
LIGHT_AS_GIVEN = ("aperture", "crease", "pleat", "concertina", "thread", "weave", "jacquard")
MONO_PACKS = {
    'mono': (N_("White"), ['#ebebeb', '#969696', '#ebebeb']),
    'mono_silver': (N_("Silver"), ['#c9ced2', '#a8afb6', '#e1e5e8']),
    'mono_graphite': (N_("Graphite"), ['#65696f', '#4a4f55', '#868c94']),
    'mono_ink': (N_("Ink"), ['#25282c', '#101215', '#41464d']),
    'mono_warm': (N_("Warm grey"), ['#b7ada0', '#8a8074', '#d8cfc2']),
}
GROUP_LIGHT = N_("Light")
GROUP_MONO = N_("Mono")
GROUP_BRIGHT = N_("Bright")
INTENSITY_NAMES = {"quiet": N_("Quiet"), "medium": N_("Medium"), "showpiece": N_("Showpiece")}


def intensity_name(value):
    return INTENSITY_NAMES[value]
BRIGHT_PACKS = {
    'citron': (N_("Citron"), ['#d5ff00', '#c1f000', '#e3ff38']),
    'laser': (N_("Laser"), ['#1affbe', '#00efa9', '#42ffd0']),
    'electric': (N_("Electric"), ['#1aa7ff', '#0098f0', '#36b8ff']),
    'fuchsia': (N_("Fuchsia"), ['#ff66b3', '#ff4da6', '#ff80bf']),
    'ultraviolet': (N_("Ultraviolet"), ['#bf80ff', '#b570ff', '#cd99ff']),
}
# Same hue and saturation, luminance capped at .20 (over 3:1 on preview wells).
# Authored stops avoid doing colour-space searches in the animation frame loop.
NEW_LIGHT_PACKS = {
    ('#53dc91', '#9572eb', '#43c5b4'): ('#1d8d50', '#8962e9', '#2a897d'),
    ('#527cda', '#ac8cd2', '#d985b0', '#7eade0'): ('#4c78d9', '#9268c4', '#c8508e', '#337dce'),
    ('#48b8a0', '#8bd6b5', '#388f91', '#b4dfb0'): ('#358977', '#318a63', '#358789', '#408b39'),
    ('#69c8ff', '#269de8', '#b5e5ff', '#456ad0'): ('#0080cb', '#1581c6', '#0081c8', '#456ad0'),
    ('#c98bff', '#9255da', '#ead2ff', '#b064e8'): ('#a945ff', '#9255da', '#a846ff', '#a752e5'),
    ('#ef4471', '#d32859', '#ff9ab5'): ('#ec265b', '#d32859', '#f60042'),
    ('#478df5', '#2a6dd3', '#a4caff'): ('#2376f3', '#2a6dd3', '#1174ff'),
    ('#72965b', '#bfd0a0', '#465e3b'): ('#658450', '#6c8341', '#465e3b'),
    ('#9b6b9e', '#d2b5ce', '#8b6095'): ('#9b6b9e', '#a3679b', '#8b6095'),
    ('#8277b3', '#7268a4', '#c3b9df'): ('#7f73b1', '#7268a4', '#846fbd'),
    ('#d48238', '#976025', '#efc18a'): ('#b36927', '#976025', '#b16b18'),
    tuple(BRIGHT_PACKS['citron'][1]): ('#6f8400', '#6b8500', '#718300'),
    tuple(BRIGHT_PACKS['laser'][1]): ('#008d65', '#008d64', '#008c6a'),
    tuple(BRIGHT_PACKS['electric'][1]): ('#0080d0', '#0080cb', '#0081c8'),
    tuple(BRIGHT_PACKS['fuchsia'][1]): ('#f00079', '#f00078', '#f00077'),
    tuple(BRIGHT_PACKS['ultraviolet'][1]): ('#a449ff', '#a24bff', '#a648ff'),
}
# Packs drawn in their own colours on a dark wallpaper rather than lifted to DARK_FLOOR. Lifted, Ink's
# near-blacks kept their low saturation and became a steel grey lighter than lifted Graphite, which
# the effects then add as light, making them appear white. A deep blue-black reads as ink and
# still shows on a dark desktop.
NEW_DARK_PACKS = {
    tuple(MONO_PACKS['mono_ink'][1]): ('#2c3e66', '#1f2d4d', '#3b5287'),
}
PACK_IDS = tuple(pack for _module, _name, _effects, packs in DIRECTIONS for pack in packs) + tuple(BRIGHT_PACKS) + tuple(MONO_PACKS)


def colour_groups(light_choices, with_effects=True):
    """Shared colour catalogue; Mono is independent of every effect family."""
    groups = [(GROUP_LIGHT, [(value, name) for value, name in light_choices if value != 'mono']),
              (GROUP_MONO, [(value, name) for value, (name, _stops) in MONO_PACKS.items()])]
    if with_effects:
        groups.extend((title, [(value, pack(value)[0]) for value in values])
                      for _module, title, _effects, values in DIRECTIONS if values)
        groups.append((GROUP_BRIGHT, [(value, name) for value, (name, _stops) in BRIGHT_PACKS.items()]))
    return groups

_loaded = None


def _load():
    """Imports the offered fx_* modules on first use; each has EFFECTS (Effect list)
    and PACKS (dict of id to (name, colours)), in ALL_DIRECTIONS order."""
    global _loaded
    if _loaded is None:
        import importlib
        effects, packs = {}, {}
        effects["aperture"] = CLASSIC["aperture"]
        for module_name, _name, effect_ids, pack_ids in ALL_DIRECTIONS + SWITCH_DIRECTIONS:
            module = importlib.import_module(f"{__package__}.{module_name}")
            by_id = {effect.id: effect for effect in module.EFFECTS}
            for effect_id in effect_ids:
                effects[effect_id] = by_id[effect_id]
            for pack_id in pack_ids:
                packs[pack_id] = module.PACKS[pack_id]
        packs.update(BRIGHT_PACKS)
        packs.update(MONO_PACKS)
        _loaded = (effects, packs)
    return _loaded


def effect(effect_id):
    return _load()[0].get(effect_id)


def _locator_arrive(pen, s):
    """Glow and Beam have no arrival, so a switch into this machine shows where the pointer is with
    one ring in the chosen colours closing onto its tip: 220pt across to 32pt in 0.45s, decelerating,
    thickening as it closes, then a soft glow at the tip and gone by 0.72s. A dark halo under the
    colour keeps it legible on a light wallpaper. Reduce motion keeps the size fixed: two still
    rings fading in and out."""
    t = s.since
    x, y = s.point.x, s.point.y
    colours = s.palette or ["#5fd4f4"]
    if s.reduced:
        a = clamp(t / 0.1) * (1.0 - clamp((t - 0.35) / 0.35))
        rings = ((16.0, 3.0, a), (30.0, 2.0, 0.55 * a))
    else:
        # A cubic ease-out: a quintic closed the ring within 0.15s, too fast for the eye to follow in.
        k = ease_out(clamp(t / 0.45))
        a = clamp(t / 0.08) * (1.0 - clamp((t - 0.52) / 0.2))
        rings = ((lerp(110.0, 16.0, k), lerp(2.0, 3.0, k), a),)
        if t > 0.38:
            bloom = clamp((t - 0.38) / 0.12) * (1.0 - clamp((t - 0.5) / 0.22))
            glow = pen.createRadialGradient(x, y, 0.0, x, y, 26.0)
            r, g, b, _a = parse_colour(colours[0])
            glow.addColorStop(0.0, (r, g, b, 0.45 * bloom))
            glow.addColorStop(1.0, (r, g, b, 0.0))
            pen.globalCompositeOperation = "lighter" if s.dark else "source-over"
            pen.fillStyle = glow
            pen.beginPath()
            pen.arc(x, y, 26.0, 0.0, TAU)
            pen.fill()
            pen.globalCompositeOperation = "source-over"
    pen.lineJoin = "round"
    for radius, width, alpha in rings:
        if alpha <= 0.0:
            continue
        pen.globalAlpha = alpha
        pen.beginPath()
        pen.arc(x, y, radius, 0.0, TAU)
        pen.strokeStyle = "rgba(0,0,0,0.3)" if s.dark else "rgba(0,0,0,0.5)"
        pen.lineWidth = width + 3.0
        pen.stroke()
        if len(colours) == 1:
            pen.strokeStyle = colours[0]
        else:
            ring = pen.createConicGradient(-math.pi / 2.0, x, y)
            for index, colour in enumerate(list(colours) + [colours[0]]):
                ring.addColorStop(index / len(colours), colour)
            pen.strokeStyle = ring
        pen.lineWidth = width
        pen.stroke()
    pen.globalAlpha = 1.0


# What a switch plays when the chosen style is Glow or Beam, which have no arrival of their own.
LOCATOR = Effect("locator", N_("Ring"), "quiet", N_("A ring in the chosen colours closes onto the pointer."),
                 lambda pen, s: None, _locator_arrive, 0.0, 0.72)


# Glow and Beam as the Design pages' large previews draw them, in the same scene as the effects. On
# screen each app draws them with its own glow window, which these follow: a band along the edge,
# deepening with the push and flashing through at breakthrough, or a thin line with a comet running
# along it that runs off the end; in a corner, the band along both walls, brightest where they meet.
CLASSIC_ARM = 200.0
# The flash the real glow plays as the push goes through: the Mac's EdgeGlow.FLASH_SECONDS (the PC's
# is 0.14). The tiles had 0.35, so Glow lit on for twice as long as it does at the edge.
CLASSIC_FLASH_S = 0.18
CLASSIC_FINISH_S = 0.6
_CLASSIC_COMET = 0.3
_CLASSIC_STOPS = 24
_CLASSIC_LAYERS = 10


def _palette_at(palette, u):
    colours = [parse_colour(c) for c in (palette or ["#5fd4f4"])]
    if len(colours) == 1:
        return colours[0]
    at = clamp(u) * (len(colours) - 1)
    i = min(len(colours) - 2, int(at))
    a, b = colours[i], colours[i + 1]
    k = at - i
    return tuple(lerp(a[n], b[n], k) for n in range(4))


def _classic_wall(pen, s, beam, x, y, length, inward, horizontal, strength, depth, alpha_at):
    """One wall's light: `length` along from (x, y), horizontally or not, falling off over `depth`
    in the direction `inward` (+1 or -1). One gradient along the wall carries the palette and how lit
    each point is; canvas has no mask to cut it with a falloff inward, so it is stacked in layers of
    shrinking depth, which add up to the falloff."""
    # The beam is a thin line with a short glow behind it; the glow a band that falls off evenly.
    profile = ((0.05, 0.75), (0.16, 0.3), (0.45, 0.12)) if beam else tuple(((k + 1) / _CLASSIC_LAYERS, 1.0 / _CLASSIC_LAYERS)
                                                                       for k in range(_CLASSIC_LAYERS))
    if getattr(s.palette, "angle", None) is not None:
        _classic_custom_wall(pen, s, profile, x, y, length, inward, horizontal, strength, depth, alpha_at)
        return

    along = pen.createLinearGradient(x, y, x + length, y) if horizontal else pen.createLinearGradient(x, y, x, y + length)
    for i in range(_CLASSIC_STOPS + 1):
        u = i / _CLASSIC_STOPS
        r, g, b, _a = _palette_at(s.palette, u)
        along.addColorStop(u, (r, g, b, clamp(strength * alpha_at(u))))
    pen.fillStyle = along
    _classic_layers(pen, profile, x, y, length, inward, horizontal, depth, 1.0, None,
                    len({stop[1][3] for stop in along.stops}) == 1)


def _classic_custom_wall(pen, s, profile, x, y, length, inward, horizontal, strength, depth, alpha_at):
    """_classic_wall for a custom palette: the palette's own angled gradient, lit along the wall by
    `alpha_at` through a Mask of one cell per scene point."""
    if horizontal:
        origin_x, origin_y = x, y if inward > 0 else y - depth
        band_w, band_h = length, depth
    else:
        origin_x, origin_y = (x if inward > 0 else x - depth), y
        band_w, band_h = depth, length
    x0, y0, x1, y1 = custom_colours.endpoints(band_w, band_h, s.palette.angle)
    gradient = pen.createLinearGradient(origin_x + x0, origin_y + y0, origin_x + x1, origin_y + y1)
    if len(s.palette) == 1:
        colour = parse_colour(s.palette[0])
        gradient.addColorStop(0.0, colour)
        gradient.addColorStop(1.0, colour)
    else:
        for index, colour in enumerate(s.palette):
            gradient.addColorStop(index / (len(s.palette) - 1), colour)
    segments = max(1, min(design_policy.MAX_MASK_CELLS, math.ceil(length * _scale_of(pen._matrix))))
    opacity = [alpha_at((index + 0.5) / segments) for index in range(segments)]
    lit = None
    amount = opacity[0]
    if min(opacity) != max(opacity):
        end = (x + length, y) if horizontal else (x, y + length)
        lit = pen.createMask(x, y, *end, [index / segments for index in range(segments + 1)], opacity)
        amount = 1.0
    pen.fillStyle = gradient
    _classic_layers(pen, profile, x, y, length, inward, horizontal, depth, strength * amount, lit,
                    lit is None and len({stop[1][3] for stop in gradient.stops}) == 1)


def _classic_layers(pen, profile, x, y, length, inward, horizontal, depth, alpha, lit, uniform):
    """The wall's `profile` of (reach, alpha) layers in pen.fillStyle, each `alpha` times as opaque
    and lit along the wall by the Mask `lit` when there is one. Layers of equal alpha that add up
    to at most one, Glow's, merge into one fill with a Mask of their steps inward: exactly their sum
    under "lighter", and under "source-over" when every point of a layer is equally opaque
    (`uniform`), which makes stacking a single opacity per step."""
    def band(d):
        if horizontal:
            return (x, y if inward > 0 else y - d, length, d)
        return (x if inward > 0 else x - d, y, d, length)

    alphas = {layer_alpha for _reach, layer_alpha in profile}
    lighter = pen.globalCompositeOperation == "lighter"
    if len(alphas) == 1 and sum(a for _r, a in profile) <= 1.0 + 1e-9 and (lighter or uniform):
        reaches = [reach for reach, _a in profile]
        layer_alpha = profile[0][1]
        paint = pen.fillStyle
        stop_alpha = paint.stops[0][1][3] if isinstance(paint, Gradient) else parse_colour(paint)[3]
        steps = []
        for k in range(len(profile)):
            covering = len(profile) - k
            if lighter:
                steps.append(layer_alpha * covering)
            else:
                single = clamp(alpha * layer_alpha) * stop_alpha
                steps.append(0.0 if single <= 0.0 else (1.0 - (1.0 - single) ** covering) / (alpha * stop_alpha))
        full = depth * reaches[-1]
        if horizontal:
            line = (x, y, x, y + inward * full)
        else:
            line = (x, y, x + inward * full, y)
        steps_mask = pen.createMask(*line, [0.0] + [reach / reaches[-1] for reach in reaches],
                                    [clamp(step) for step in steps])
        pen.globalAlpha = clamp(alpha)
        pen.fillRectMasked(*band(full), (lit, steps_mask) if lit is not None else (steps_mask,))
        pen.globalAlpha = 1.0
        return
    for reach, layer_alpha in profile:
        pen.globalAlpha = clamp(alpha * layer_alpha)
        if lit is None:
            pen.fillRect(*band(depth * reach))
        else:
            pen.fillRectMasked(*band(depth * reach), (lit,))
    pen.globalAlpha = 1.0


def _comet(position, centre, flash):
    base = max(0.2, min(1.0, flash))
    reach = max(0.0, 1.0 - abs(position - centre) / (_CLASSIC_COMET / 2.0))
    return base + (1.0 - base) * reach * reach


def _classic_depart(beam):
    def depart(pen, s):
        since = getattr(s, "since", None)
        pressure = 0.0 if since is not None else s.pressure
        flash = 0.0 if since is None else max(0.0, 1.0 - since / CLASSIC_FLASH_S)
        finish = 0.0 if since is None else max(0.0, 1.0 - since / CLASSIC_FINISH_S)
        strength = max(pressure * 0.85, flash, finish if beam else 0.0)
        if strength <= 0.0:
            return
        w, h = s.screen.w, s.screen.h
        full_depth = edge_depth(w, h, getattr(s, "effect_size", "medium"), getattr(s, "effect_size_fraction", None))
        depth = full_depth if beam else full_depth * (0.35 + 0.65 * max(pressure, flash))
        # The comet sweeps as the push builds, then runs off the far end after breakthrough.
        centre = -0.15 + 1.1 * pressure if since is None else 0.95 + (1.0 + _CLASSIC_COMET) * (1.0 - finish)
        lit = (lambda u: _comet(u, centre, flash)) if beam else (lambda u: 1.0)
        r = s.region
        pen.globalCompositeOperation = "lighter" if s.dark else "source-over"
        if r.kind == "corner":
            vertical, horizontal = getattr(r, "corner", "top_right").split("_")
            arm = min(CLASSIC_ARM, w, h)
            right, bottom = horizontal == "right", vertical == "bottom"
            fade = lambda d: max(0.0, 1.0 - d) ** 1.4
            # The comet runs in along the top or bottom wall and out along the side.
            wall_y = h if bottom else 0.0
            x0 = w - arm if right else 0.0
            along_h = (lambda u: fade(1.0 - u) * (_comet(0.5 * u, centre, flash) if beam else 1.0)) if right else \
                (lambda u: fade(u) * (_comet(0.5 * (1.0 - u), centre, flash) if beam else 1.0))
            _classic_wall(pen, s, beam, x0, wall_y, arm, -1 if bottom else 1, True, strength, depth, along_h)
            wall_x = w if right else 0.0
            y0 = h - arm if bottom else 0.0
            along_v = (lambda u: fade(1.0 - u) * (_comet(1.0 - 0.5 * u, centre, flash) if beam else 1.0)) if bottom else \
                (lambda u: fade(u) * (_comet(0.5 + 0.5 * u, centre, flash) if beam else 1.0))
            _classic_wall(pen, s, beam, wall_x, y0, arm, -1 if right else 1, False, strength, depth, along_v)
        elif r.kind == "notch":
            # At the notch Glow and Beam do not draw: the Mac's notch style plays there instead.
            pass
        elif r.edge in ("left", "right"):
            x = r.x if r.edge == "left" else r.x + r.w
            _classic_wall(pen, s, beam, x, r.y, r.h, 1 if r.edge == "left" else -1, False, strength, depth, lit)
        else:
            y = r.y if r.edge == "top" else r.y + r.h
            _classic_wall(pen, s, beam, r.x, y, r.w, 1 if r.edge == "top" else -1, True, strength, depth, lit)
        pen.globalCompositeOperation = "source-over"
    return depart


CLASSIC = {
    "glow": Effect("glow", N_("Glow"), "quiet", N_("A band of light that deepens the harder you push."),
                   _classic_depart(False), lambda pen, s: None, CLASSIC_FLASH_S, 0.0),
    "beam": Effect("beam", N_("Beam"), "medium", N_("A thin line with a comet of light running along it."),
                   _classic_depart(True), lambda pen, s: None, CLASSIC_FINISH_S, 0.0),
    "aperture": Effect(
        "aperture", N_("Aperture"), "showpiece",
        N_("A ring of light opens as you push and closes behind the arriving pointer."),
        lambda pen, state: _light_aperture(pen, state, True),
        lambda pen, state: _light_aperture(pen, state, False), 0.62, 0.62,
    ),
}


def preview_effect(style):
    """The Effect the Design pages' previews play for `style`: one of the effects, or Glow and Beam
    as CLASSIC draws them. None for anything else."""
    return CLASSIC.get(style) or (effect(style) if style in EFFECT_IDS else None)


# What a switch into a machine may play, the Design pages' own choice for it: whatever the crossing
# style plays ("match", which is the ring for Glow and Beam), the ring, or any one effect.
SWITCH_STYLES = ("match", "locator", "random") + EFFECT_IDS + SWITCH_ONLY_EFFECT_IDS


def offered(style, colour, switch):
    """Replace retired saved styles and colours, and route retired switch styles to the crossing."""
    from core.colour_catalogue import migrate
    return (STAND_INS.get(style, style), migrate(STAND_INS.get(colour, colour)),
            "match" if switch in RETIRED_EFFECTS else switch)


def switch_style_groups():
    """The Design pages' choices for SWITCH_STYLES, as (group title or None, ((value, name), ...)),
    the effects grouped by direction as the style tiles are. Only the first group when the effects
    cannot load; the overlay has already said why."""
    groups = [(None, (("match", N_("Same as crossing")), ("locator", N_("Ring")), ("random", N_("Randomise"))))]
    try:
        _load()
        light = ((N_("Light"), (("aperture", CLASSIC["aperture"].name),)),)
        found = [(title, tuple((effect_id, effect(effect_id).name) for effect_id in effect_ids))
                 for _module, title, effect_ids, _packs in DIRECTIONS + SWITCH_DIRECTIONS]
    except Exception:
        return groups
    return groups + list(light) + found


def switch_effect(choice, crossing_style):
    """The Effect a switch plays for the `choice` setting beside the crossing's `crossing_style`."""
    if choice == "random":
        return random.choice((LOCATOR,) + tuple(effect(style) for style in EFFECT_IDS + SWITCH_ONLY_EFFECT_IDS))
    style = crossing_style if choice == "match" else choice
    return effect(style) if style in EFFECT_IDS or style in SWITCH_ONLY_EFFECT_IDS else LOCATOR


def pack(pack_id):
    """(name, colours) for a pack id, or None."""
    custom = custom_colours.parse(pack_id)
    if custom is not None:
        return ("Custom", custom_colours.Palette(custom["stops"], custom["angle"]))
    return _load()[1].get(pack_id)


def draw(effect_obj, kind, s, origin=(0.0, 0.0), scale=1.0):
    """One frame of `kind` ("depart" or "arrive") into a new Pen, or None when it draws nothing.
    `origin` shifts everything drawn, for a scene holding more than one screen, and `scale` shrinks
    it, strokes and gradients included, for a preview of a full-size screen. A failing effect
    raises; the caller logs it once and turns the effects off for the run."""
    limit = effect_obj.depart_seconds if kind == "depart" else effect_obj.arrive_seconds
    since = getattr(s, "since", None)
    if since is not None and since > limit + 0.05:
        return None
    if kind == "depart" and since is None and s.pressure <= 0.0:
        return None
    pen = Pen(design_policy.BUILTIN_LIMITS.get(effect_obj.id))
    if origin != (0.0, 0.0):
        pen.translate(*origin)
    if scale != 1.0:
        pen.scale(scale, scale)
    if effect_obj.id not in ("glow", "beam") and not (
            effect_obj.id == "dissolve" and getattr(s, "cursor_snapshot", None) is not None):
        k = effect_depth_scale(s)
        pen.scale(k, k)
        # Inverse-map the real geometry so authored distances grow while display edges,
        # the crossing point and the hardware notch stay in their original positions.
        s = SimpleNamespace(**vars(s))
        for field, dimensions in (("screen", ("w", "h")), ("point", ("x", "y")),
                                  ("region", ("x", "y", "w", "h")),
                                  ("notch", ("x", "y", "w", "h", "r"))):
            value = getattr(s, field, None)
            if value is not None:
                # Class-attribute fields count too: a region may be a plain class, not a namespace.
                values = (dict(vars(value)) if type(value) is SimpleNamespace else
                          {name: getattr(value, name) for name in dir(value)
                           if not name.startswith("_") and not callable(getattr(value, name))})
                for dimension in dimensions:
                    if dimension in values:
                        values[dimension] /= k
                setattr(s, field, SimpleNamespace(**values))
    (effect_obj.depart if kind == "depart" else effect_obj.arrive)(pen, s)
    if kind == "depart" and since is None and s.pressure < PUSH_FADE:
        # Several designs' reduced-motion pushes draw at a floor opacity however light the push, so
        # the first touch and the drain to nothing each popped by that floor.
        k = s.pressure / PUSH_FADE
        pen.ops = [op[:3] + (op[3] * k,) + op[4:] for op in pen.ops]
    # Pen enforces path and recording budgets as it is built; native replay validates the
    # completed recording again, including any mutation after this function returns.
    return pen if pen.ops else None


# The pressure below which a push fades in and out as a whole.
PUSH_FADE = 0.1
# How quickly Player's eased pressure follows the raw pressure, in seconds.
PRESSURE_EASE_S = 0.04


PREVIEW_SCREEN = (800.0, 450.0)
PREVIEW_GAP = 0.0
PREVIEW_NOTCH = {"x": 307.5, "y": 0.0, "w": 185.0, "h": 32.0, "r": 10.0}
PREVIEW_POINTER = ((0.0, 0.0), (0.0, 1.0), (0.26, 0.76), (0.44, 1.12),
                   (0.56, 1.06), (0.39, 0.7), (0.72, 0.7))
PREVIEW_LOOP_S = 4.4
# The previews' screens stand for screens this many times their size: the effects are drawn on a
# 1600 by 900 desktop, as large as they draw on a real one against its edge, and shrunk whole, so
# a tile shows the real thing scaled down rather than an effect drawn for a screen half the size.
PREVIEW_REAL = 2.0
_P_GLIDE, _P_PUSH, _P_CROSS, _P_REST = 0.4, 0.6, 2.2, 3.4
# Each tile's resting frame, in seconds from the crossing at pace 1 (before it, the push), picked from
# the effect's real crossing timeline at its most recognisable moment.
STILL_AT = {"glow": -0.05, "beam": 0.05, "aperture": 0.0, "skin": 0.10, "film": 0.18,
            "rupture": 0.20, "flint": 0.05, "filings": 0.10, "discharge": 0.10, "rule": 0.0,
            "gauge": 0.20, "rangefinder": 0.08, "crease": 0.03, "pleat": 0.03,
            "concertina": 0.03, "thread": 0.10, "weave": 0.10, "jacquard": 0.10,
            "lightning_hop": 0.035, "rocket_spark": 0.035, "dissolve": 0.04}
# Each half's moment for every shipped crossing style, still_halves' table: what measured_still_halves
# finds, written out so the Design page never measures. test_style_previews checks it still agrees.
STILL_HALVES = {
    "edge": {
        "glow": (2.2, 2.15), "beam": (2.2, 2.25), "aperture": (2.5, 2.2), "two_portals": (2.2, 2.3),
        "ko_burst": (2.2, 2.3), "bubble": (2.25, 2.4), "skin": (2.2, 2.5), "film": (2.2, 2.55),
        "rupture": (2.2, 2.6), "pipe_pop": (2.15, 2.3), "flint": (2.2, 2.25), "filings": (2.35, 2.3),
        "discharge": (2.2, 2.3), "rule": (1.7, 2.2), "gauge": (2.25, 2.2), "rangefinder": (1.15, 2.2),
        "crease": (2.25, 2.2), "pleat": (2.2, 2.2), "concertina": (2.2, 2.2), "thread": (2.3, 2.2),
        "weave": (2.3, 2.2), "jacquard": (2.3, 2.2), "swirl_gate": (2, 2.3), "rocket_spark": (2.15, 2.3),
        "rocket": (2.2, 2.3), "rocket_blast": (2.2, 2.3), "ink-splat": (2.2, 2.3),
        "lightning_hop": (2.2, 2.45), "slingshot": (2.2, 2.35), "trapdoor": (2.15, 2.3),
        "charge_orb": (2.15, 2.3), "circuit_run": (2.2, 2.45), "shadow_handoff": (2.2, 2.2),
        "dissolve": (2.3, 2.2),
    },
    "corner": {
        "glow": (2.2, 2.15), "beam": (2.2, 2.25), "aperture": (2.5, 2.2), "two_portals": (2.2, 2.3),
        "ko_burst": (2.2, 2.3), "bubble": (2.25, 2.4), "skin": (2.2, 2.45), "film": (2.2, 2.55),
        "rupture": (2.2, 2.6), "pipe_pop": (2.15, 2.3), "flint": (2.3, 2.25), "filings": (2.15, 2.3),
        "discharge": (2.2, 2.35), "rule": (1.8, 2.2), "gauge": (2.25, 2.2), "rangefinder": (1.2, 2.2),
        "crease": (2.5, 2.2), "pleat": (2.55, 2.2), "concertina": (2.65, 2.2), "thread": (2.3, 2.2),
        "weave": (2.3, 2.2), "jacquard": (2.3, 2.2), "swirl_gate": (2.2, 2.3), "rocket_spark": (2.15, 2.3),
        "rocket": (2.2, 2.3), "rocket_blast": (2.2, 2.3), "ink-splat": (2.2, 2.3),
        "lightning_hop": (2.2, 2.3), "slingshot": (2.2, 2.35), "trapdoor": (2.25, 2.3),
        "charge_orb": (2.15, 2.3), "circuit_run": (2.2, 2.45), "shadow_handoff": (2.2, 2.2),
        "dissolve": (2.25, 2.2),
    },
    "notch": {
        "glow": (2.15, 2.15), "beam": (2.25, 2.25), "aperture": (2.45, 2.2), "two_portals": (2.2, 2.3),
        "ko_burst": (2.2, 2.3), "bubble": (2.3, 2.35), "skin": (2.3, 2.5), "film": (2.3, 2.55),
        "rupture": (2.3, 2.6), "pipe_pop": (2.15, 2.3), "flint": (2.2, 2.25), "filings": (2.4, 2.3),
        "discharge": (2.2, 2.3), "rule": (1.7, 2.2), "gauge": (2.15, 2.2), "rangefinder": (1.2, 2.2),
        "crease": (2.5, 2.2), "pleat": (2.35, 2.2), "concertina": (2.25, 2.2), "thread": (2.3, 2.2),
        "weave": (2.3, 2.2), "jacquard": (2.3, 2.2), "swirl_gate": (2.05, 2.3), "rocket_spark": (2.15, 2.3),
        "rocket": (2.2, 2.3), "rocket_blast": (2.2, 2.3), "ink-splat": (2.2, 2.3),
        "lightning_hop": (2.2, 2.45), "slingshot": (2.2, 2.35), "trapdoor": (2.15, 2.3),
        "charge_orb": (2.15, 2.3), "circuit_run": (2.2, 2.45), "shadow_handoff": (2.2, 2.2),
        "dissolve": (2.3, 2.2),
    },
}
# A switch plays only the arrival, round a still pointer: normally from 0.1s, and Rupture's rings read
# best before they spread.
# Lightning's full-opacity strike precedes its dark scorch; Rocket's switch keeps its later smoke ring.
# Circuit run reaches its longest fully opaque preview at the end of its alpha plateau.
SWITCH_AT = {"rupture": 0.15, "lightning_hop": 0.035, "rocket_spark": 0.10, "circuit_run": 0.27, "dissolve": 0.04}
PREVIEW_TILE_CROPS = {
    "edge": (680.0, 142.0, 240.0, 120.0),
    "corner": (680.0, -20.0, 240.0, 120.0),
    "notch": (220.0, 400.0, 360.0, 180.0),
    "switch": (248.0, 138.0, 240.0, 120.0),
}
PREVIEW_TILE_GROUND = "#0e0f0d"
# A tile's view is zoomed until its marks fill it, within these many points across: tighter and a
# spark's burst crowds its tile. A crossing's marks stand along an upright edge in a landscape tile,
# so shown whole the tall ones shrink to slivers; past its limit their ends fade off instead. A
# switch's marks sit round a point, and the notch's along the tile's long side, so they stay whole.
PREVIEW_TILE_VIEW = {"edge": (150.0, 340.0), "corner": (150.0, 340.0), "notch": (150.0, 540.0),
                     "switch": (150.0, 540.0)}
PREVIEW_TILE_ROOM = 2.5
# Below and right of the pointer's tip, in scene points, the arrow's body: kept in every crossing's camera.
PREVIEW_POINTER_ROOM = 24.0
# Dark outlines recede against both preview grounds, leaving the coloured marks legible.
PREVIEW_CASING_ALPHA = 0.3
# The most relative luminance a mark keeps on the Light card (#f1f0ea, 0.86): 3.6:1 before antialiasing.
PREVIEW_LIGHT_MARK = 0.20
# Glow's translucent falloff needs darker ink to reach 3:1 on the Light card.
PREVIEW_LIGHT_GLOW = 0.10
# A tile is about this many points across, and no stroke in it is drawn thinner than
# PREVIEW_HAIRLINE points: shrunk whole, an effect's 1pt rules would fall to a third of a pixel and
# vanish, where on screen they read as the hairlines they are. Every mark is lifted by the same
# PREVIEW_MARK_ALPHA and PREVIEW_MARK_WIDTH keep every tile at least 3:1 on its card, still
# and hovering alike; the 5.9x strokes they replace merged Rupture's rings into one disc and hid its
# torn membrane.
PREVIEW_TILE_POINTS = 200.0
PREVIEW_HAIRLINE = 1.25
PREVIEW_MARK_ALPHA = 3.2
PREVIEW_MARK_WIDTH = 1.6
# Styles whose marks are hairlines at the large stage's scale: drawn at the tile's width they
# leave a few dozen pixels in the stage mid-play, so the stage widens them further.
PREVIEW_THIN_STYLES = ("rocket_spark", "rule", "circuit_run", "pipe_pop", "thread")
PREVIEW_THIN_WIDTH = 4.0



def preview_time(still_at, elapsed=None, reduced=False, switch=False):
    """Hold through hover intent; a crossing starts at approach, a switch resumes its still."""
    if elapsed is None or elapsed < 0.0 or reduced:
        return still_at
    return still_at + elapsed if switch else elapsed


def preview_size(method):
    """The preview scene's size in its own points: two screens side by side for an edge or a
    corner, stacked with the PC above for the notch. The Design pages scale it to fit."""
    w, h = PREVIEW_SCREEN
    if method == "switch":
        return (w, h)
    return (w, h * 2 + PREVIEW_GAP) if method == "notch" else (w * 2 + PREVIEW_GAP, h)


def preview_scene(fx, t, method, palette, reduced=False, dark=True, pace=1.0, effect_size="medium",
                  effect_size_fraction=None, notch_geometry=None):
    """The Design pages' loop, identical on both apps: the pointer glides to the Mac's boundary,
    pushes through with three ticks, lands on the PC, and rests. Returns dict(screens=[(x, y, w,
    h, os)], notch=(x, y, w, h, r) or None, pointer=(x, y, os) or None, pens=[Pen]) for time `t`
    seconds; the caller draws the screens, then the pens, then the pointer, then the notch."""
    t = t % PREVIEW_LOOP_S
    w, h = PREVIEW_SCREEN
    if method == "notch":
        pc_origin, mac_origin = (0.0, 0.0), (0.0, h + PREVIEW_GAP)
        # PREVIEW_NOTCH and `notch_geometry` are a real notch's points; the scene's screens stand for
        # screens PREVIEW_REAL times their size, so the notch shrinks with the effects drawn round it.
        notch = {key: value / PREVIEW_REAL for key, value in PREVIEW_NOTCH.items()}
        if notch_geometry is not None:
            notch["w"], notch["h"] = (value / PREVIEW_REAL for value in notch_geometry)
        notch["x"] = (w - notch["w"]) / 2.0
        region = {"kind": "notch", "edge": "top", "x": notch["x"], "y": 0.0, "w": notch["w"], "h": 1.0}
        at, start = (w / 2.0, 0.0), (w / 2.0 - 50.0, 80.0)
        land, land_edge, inside = (w / 2.0 + 10.0, h - 2.0), "bottom", (w / 2.0 + 30.0, h - 70.0)
    else:
        mac_origin, pc_origin = (0.0, 0.0), (w + PREVIEW_GAP, 0.0)
        if method == "corner":
            region = {"kind": "corner", "edge": "right", "corner": "top_right", "x": w - 8.0, "y": 0.0, "w": 8.0, "h": 8.0}
            at, start, land, inside = (w - 1.0, 0.0), (w - 120.0, 90.0), (2.0, 4.0), (100.0, 80.0)
        else:
            region = {"kind": "edge", "edge": "right", "x": w - 1.0, "y": 0.0, "w": 1.0, "h": h}
            at, start, land, inside = (w - 1.0, h * 0.45), (w - 110.0, h * 0.52), (2.0, h * 0.45), (100.0, h * 0.48)
        land_edge, notch = "left", None
    scene = {
        "screens": [mac_origin + (w, h, "mac"), pc_origin + (w, h, "windows")],
        "notch": None if notch is None else (mac_origin[0] + notch["x"], mac_origin[1], notch["w"], notch["h"], notch["r"]),
        "pointer": None,
        "pens": [],
    }
    common = dict(reduced=reduced, dark=dark)
    palette = legible(palette, dark, fx)
    k = PREVIEW_REAL
    rw, rh = w * k, h * k
    real_region = SimpleNamespace(**{key: value * k if key in ("x", "y", "w", "h") else value
                                     for key, value in region.items()})
    mac_notch = ({key: value * k for key, value in notch.items()} if method == "notch" else None)
    # At the notch the hardware covers a pointer pinned at y=0. Show the approach just below
    # that cutout and the arrival just inside B; effect states still use the real boundary points.
    pointer_at = (at[0], notch["h"] + 8.0) if method == "notch" else at
    pointer_land = (land[0], land[1] - 24.0) if method == "notch" else land
    if t < _P_CROSS:
        if t < _P_GLIDE:
            u = ease_in_out(t / _P_GLIDE)
            p = (lerp(start[0], pointer_at[0], u), lerp(start[1], pointer_at[1], u))
        else:
            p = pointer_at
        scene["pointer"] = (mac_origin[0] + p[0], mac_origin[1] + p[1], "mac")
        if t >= _P_PUSH:
            u = (t - _P_PUSH) / (_P_CROSS - _P_PUSH)
            pressure = clamp(0.5 - 0.5 * math.cos(math.pi * u))
            index = min(3, int(pressure * 4.0))
            tick = None
            if index:
                crossed_at = _P_PUSH + (_P_CROSS - _P_PUSH) * math.acos(1.0 - 2.0 * index / 4.0) / math.pi
                tick = SimpleNamespace(index=index, age=t - crossed_at)
            s = state(rw, rh, "mac", method, palette, notch=mac_notch, region=real_region,
                      point=point(at[0] * k, at[1] * k), along=at[1] / h if region["edge"] == "right" else at[0] / w,
                      pressure=pressure, tick=tick, since=None, pace=pace, effect_size=effect_size,
                      effect_size_fraction=effect_size_fraction, **common)
            pen = _clipped(draw(fx, "depart", s, mac_origin, 1.0 / k), scene["screens"][0][:4])
            if pen is not None:
                pen.on_pc = False
                scene["pens"].append(pen)
        return scene
    since = (t - _P_CROSS) / pace
    s = state(rw, rh, "mac", method, palette, notch=mac_notch, region=real_region, point=point(at[0] * k, at[1] * k),
              along=0.5, pressure=0.0, tick=None, since=since, pace=pace, effect_size=effect_size,
              effect_size_fraction=effect_size_fraction, **common)
    pen = _clipped(draw(fx, "depart", s, mac_origin, 1.0 / k), scene["screens"][0][:4])
    if pen is not None:
        pen.on_pc = False
        scene["pens"].append(pen)
    s = state(rw, rh, "windows", method, palette, point=point(land[0] * k, land[1] * k), edge=land_edge, since=since, pace=pace,
              effect_size=effect_size, effect_size_fraction=effect_size_fraction, **common)
    pen = _clipped(draw(fx, "arrive", s, pc_origin, 1.0 / k), scene["screens"][1][:4])
    if pen is not None:
        pen.on_pc = True
        scene["pens"].append(pen)
    u = ease_in_out(clamp((t - _P_CROSS - 0.1) / (_P_REST - _P_CROSS - 0.1)))
    p = (lerp(pointer_land[0], inside[0], u), lerp(pointer_land[1], inside[1], u))
    scene["pointer"] = (pc_origin[0] + p[0], pc_origin[1] + p[1], "windows")
    return scene


# How long a switch arrival waits for a crossing arrival that would replace it. Both come in over
# the LAN within a few milliseconds of each other.
SWITCH_SETTLE_S = 0.12


SWITCH_LOOP_S = 2.0
_S_START = 0.35


def preview_switch_scene(fx, t, palette, os_name="mac", reduced=False, dark=True, pace=1.0, effect_size="medium",
                         effect_size_fraction=None):
    """The Design pages' loop for what a switch plays, in preview_scene's shape: one screen, the
    pointer still near its middle, and `fx`'s switch arrival round it every SWITCH_LOOP_S."""
    t = t % SWITCH_LOOP_S
    w, h = PREVIEW_SCREEN
    at = (w * 0.46, h * 0.44)
    scene = {"screens": [(0.0, 0.0, w, h, os_name)], "notch": None, "pointer": (at[0], at[1], os_name), "pens": []}
    since = (t - _S_START) / pace
    if since >= 0.0:
        k = PREVIEW_REAL
        s = state(w * k, h * k, os_name, "switch", legible(palette, dark, fx), reduced=reduced, dark=dark,
                  effect_size=effect_size, effect_size_fraction=effect_size_fraction, point=point(at[0] * k, at[1] * k),
                  edge=nearest_edge(at[0], at[1], w, h), since=since, pace=pace)
        pen = draw(fx, "arrive", s, scale=1.0 / k)
        if pen is not None:
            scene["pens"].append(pen)
    return scene


@functools.lru_cache(maxsize=1024)
def _deepened(rgb, light_limit):
    """`rgb` darkened, hue and saturation kept, until its relative luminance is at most
    `light_limit`: light oranges, greens and pinks drawn for a desktop sit near 2:1 on the
    Light card."""
    def luminance(colour):
        return sum(w * (c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4)
                   for c, w in zip(colour, (.2126, .7152, .0722)))
    if luminance(rgb) <= light_limit:
        return rgb
    low, high = 0.0, 1.0
    for _ in range(16):
        middle = (low + high) / 2
        low, high = (middle, high) if luminance(tuple(c * middle for c in rgb)) <= light_limit else (low, middle)
    return tuple(c * low for c in rgb)


def _minimum_rectangles(path, floor):
    """Keep batched particle centres fixed when their fill would shrink below a preview pixel."""
    path = list(path)
    for i in range(len(path) - 4):
        points = path[i:i + 5]
        if tuple(point[0] for point in points) != ("M", "L", "L", "L", "Z"):
            continue
        (_, x0, y0), (_, x1, y1), (_, x2, y2), (_, x3, y3), _ = points
        if y0 != y1 or x1 != x2 or y2 != y3 or x3 != x0 or x1 <= x0 or y2 <= y0:
            continue
        dx, dy = max(0, floor - (x1 - x0)) / 2, max(0, floor - (y2 - y0)) / 2
        path[i:i + 4] = [("M", x0 - dx, y0 - dy), ("L", x1 + dx, y1 - dy),
                         ("L", x2 + dx, y2 + dy), ("L", x3 - dx, y3 + dy)]
    return path


def _stronger(pen, alpha, floor, casing_alpha=1.0, light_limit=None, width=1.0, fill_floor=0.0):
    """`pen` with every stroke `width` times as wide but none thinner than `floor`, every coloured
    op `alpha` times as opaque,
    gradient stops included, and with `light_limit` its colours _deepened. The dark casing most effects
    stroke under a mark is not strengthened but taken to `casing_alpha` of its own opacity: drawn
    for a desktop, at a tile's zoom on a light card it outlines every mark in black."""
    gradients = {}
    tone = (lambda rgb: _deepened(rgb, light_limit)) if light_limit is not None else (lambda rgb: rgb)

    def stronger_paint(paint):
        if not isinstance(paint, Gradient):
            return tone(tuple(paint[:3])) + tuple(paint[3:])
        if id(paint) not in gradients:
            gradients[id(paint)] = Gradient(paint.kind, paint.geometry)
            gradients[id(paint)].stops = [(offset, tone(tuple(rgba[:3])) + (min(1.0, rgba[3] * alpha),))
                                          for offset, rgba in paint.stops]
        return gradients[id(paint)]

    ops = []
    for op in pen.ops:
        paint = op[2]
        colours = [rgba for _offset, rgba in paint.stops] if isinstance(paint, Gradient) else [paint]
        # Effects case their marks in pure black; a near-black mark (the Ink packs) is a mark.
        casing = all(max(rgba[:3]) < 0.01 for rgba in colours)
        if casing:
            op = op[:3] + (op[3] * casing_alpha,) + op[4:]
        else:
            op = op[:2] + (stronger_paint(paint), min(1.0, op[3] * alpha)) + op[4:]
        if op[0] == "stroke":
            stroke_width = op[5] if casing else op[5] * width
            op = op[:5] + (max(stroke_width, floor),) + op[6:]
        elif op[0] == "fill" and fill_floor:
            op = (op[0], _minimum_rectangles(op[1], fill_floor)) + op[2:]
        ops.append(op)
    pen.ops = ops
    return pen


def preview_still_scene(fx, t, place, palette, reduced=False, dark=True, pace=1.0, effect_size="medium", live=False,
                        view_width=None, effect_size_fraction=None, notch_geometry=None, halves=False,
                        view_scale=None):
    """A Design tile's specimen of frame `t`: the Mac's and the PC's halves of the effect
    each clipped to its own screen and joined at the seam the pointer crosses, `seam` that line in
    scene points (None for a switch, which crosses nothing). `view_scale` keeps strokes at least
    PREVIEW_HAIRLINE points and tiny rectangle fills two points across in the actual canvas. A
    crossing keeps both screen fragments and the pointer; a switch still remains a mark specimen.
    With `halves` a crossing tile's resting picture is not frame `t` but two halves, each at
    still_halves' moment, so neither half is caught before or after its peak. A still strengthens
    the marks. Reduced motion freezes the resting frame. On the Light card both fade the casing and
    deepen the colours, so hovering never changes them."""
    if halves and place != "switch" and (reduced or not live):
        mac_t, pc_t = still_halves(fx, place)
        mac, pc = (_still_frame(fx, at, place, palette, dark, effect_size, view_width,
                                effect_size_fraction, notch_geometry, view_scale=view_scale) for at in (mac_t, pc_t))
        mac["pens"] = [pen for pen in mac["pens"] if not pen.on_pc] + [pen for pen in pc["pens"] if pen.on_pc]
        # The pointer of the later half, which has gone furthest on its way across.
        mac["pointer"] = (pc if pc_t >= mac_t else mac)["pointer"]
        return mac
    return _still_frame(fx, t, place, palette, dark, effect_size, view_width, effect_size_fraction,
                        notch_geometry, reduced, pace, live, view_scale)


def _still_frame(fx, t, place, palette, dark=True, effect_size="medium", view_width=None, effect_size_fraction=None,
                 notch_geometry=None, reduced=False, pace=1.0, live=True, view_scale=None):
    """preview_still_scene's one frame `t`, every pen marked `on_pc` for the screen it is clipped to."""
    w, h = PREVIEW_SCREEN
    if place != "switch" and reduced:
        t = still_time(fx, place, effect_size, pace, effect_size_fraction)
        live, reduced = False, False
    if not live and pace != 1.0:
        # A still is the frame its effect shows at Normal, whatever the Length: still_time stretches
        # the moment with the pace, and drawn at that pace the Instrument detents, which keep their
        # holds at any pace, and the landed pointer, which follows the hand, would not match it.
        start = _S_START if place == "switch" else _P_CROSS
        # Rounded: Rupture rests on a phase boundary, which float error from the pace would tip.
        t, pace = (start + round((t - start) / pace, 9) if t > start else t), 1.0
    if place == "switch":
        scene = preview_switch_scene(fx, t, palette, reduced=reduced, dark=dark, pace=pace, effect_size=effect_size,
                                     effect_size_fraction=effect_size_fraction)
        scene["seam"] = None
    else:
        scene = preview_scene(fx, t, place, palette, reduced=reduced, dark=dark, pace=pace, effect_size=effect_size,
                              effect_size_fraction=effect_size_fraction, notch_geometry=notch_geometry)
        if place == "notch":
            scene["seam"] = (0.0, h, w, h)
        else:
            scene["seam"] = (w, 0.0, w, h)
    if place == "switch":
        scene["screens"] = []
    floor = PREVIEW_HAIRLINE * (view_width or PREVIEW_TILE_CROPS[place][2]) / PREVIEW_TILE_POINTS
    fill_floor = floor if view_scale is not None else 0.0
    if view_scale is not None and view_scale > 0:
        floor = PREVIEW_HAIRLINE / view_scale
        # A two-point fill keeps a complete pixel at every fractional alignment at 1x.
        fill_floor = 2.0 / view_scale
        # Rule's sparse, axis-aligned cross needs a full pixel even between pixel centres.
        if _still_key(fx) == "rule" and place == "switch":
            floor = max(floor, 2.0 / view_scale)
    light_limit = None
    if not dark:
        light_limit = PREVIEW_LIGHT_GLOW if fx.id == "glow" else PREVIEW_LIGHT_MARK
    mark_width = PREVIEW_MARK_WIDTH
    if view_scale is not None and place == "notch" and _still_key(fx) in (
            "lightning_hop", "shadow_handoff", "circuit_run", "dissolve"):
        mark_width = max(mark_width, 32.0)
    if view_scale is not None and place != "notch" and _still_key(fx) in PREVIEW_THIN_STYLES:
        mark_width = max(mark_width, PREVIEW_THIN_WIDTH)
    for pen in scene["pens"]:
        _stronger(pen, PREVIEW_MARK_ALPHA, floor, PREVIEW_CASING_ALPHA, light_limit,
                  mark_width, fill_floor=fill_floor)
    if not live and place == "switch":
        scene["pointer"] = None
    return scene


def _op_boxes(scene):
    """(box, alpha) for every op in `scene`'s pens: the box round its points and its stroke, cut
    to its pen's clip, and how opaque it is at most (a masked op: on average over its Masks). Ops
    the clip leaves nothing of are skipped."""
    for pen in scene["pens"]:
        clip = pen.clip or (-math.inf, -math.inf, math.inf, math.inf)
        for op in pen.ops:
            points = [segment[i:i + 2] for segment in op[1] for i in range(1, len(segment) - 1, 2)]
            if not points:
                continue
            pad = op[5] / 2 if op[0] == "stroke" else 0.0
            x0, x1 = max(min(p[0] for p in points) - pad, clip[0]), min(max(p[0] for p in points) + pad, clip[2])
            y0, y1 = max(min(p[1] for p in points) - pad, clip[1]), min(max(p[1] for p in points) + pad, clip[3])
            if x1 <= x0 or y1 <= y0:
                continue
            paint = op[2]
            paint_alpha = max((stop[1][3] for stop in paint.stops), default=1.0) if isinstance(paint, Gradient) else paint[3]
            for mask in (op[6] if op[0] == "masked" else ()):
                paint_alpha *= sum(value * (b - a) for value, a, b in zip(mask.values, mask.edges, mask.edges[1:])) / \
                    max(1e-9, mask.edges[-1] - mask.edges[0])
            yield (x0, y0, x1, y1), op[3] * paint_alpha


def still_halves(effect, place):
    """(Mac's moment, PC's moment) at Normal, in seconds on the preview loop, that a crossing still
    shows each half at: the frame in which that half's marks cover the most, opacity weighted.
    STILL_HALVES holds the shipped effects' answers, measured_still_halves the measurement."""
    effect_id = effect.id if isinstance(effect, Effect) else effect
    known = STILL_HALVES.get(place, {}).get(effect_id)
    if known is not None and (not isinstance(effect, Effect) or _still_key(effect) == effect_id):
        return known
    return measured_still_halves(_still_key(effect), place)


# The frames measured_still_halves samples: the push to the rest, at Normal.
_HALF_SAMPLES = 57
# A frame covering at least this share of a half's most counts as that half's peak.
PEAK_SHARE = 0.98


@functools.lru_cache(maxsize=128)
def measured_still_halves(effect, place):
    fx = effect if isinstance(effect, Effect) else preview_effect(effect)
    covers = []
    for index in range(_HALF_SAMPLES):
        t = round(_P_PUSH + index * (_P_REST - _P_PUSH) / (_HALF_SAMPLES - 1), 3)
        scene = _still_frame(fx, t, place, ("#ffffff",))
        cover = [0.0, 0.0]
        for pen in scene["pens"]:
            for (x0, y0, x1, y1), alpha in _op_boxes({"pens": [pen]}):
                cover[pen.on_pc] += (x1 - x0) * (y1 - y0) * min(1.0, alpha)
        covers.append((t, cover))
    held = round(still_time(fx, place), 3)
    moments = []
    for half in (0, 1):
        peak = max(cover[half] for _t, cover in covers)
        # A mark that holds its size, Beam's line through the push, peaks at the crossing, where
        # it is brightest, not where it first reaches its full length.
        near_peak = [t for t, cover in covers if peak and cover[half] >= PEAK_SHARE * peak]
        moments.append(min(near_peak, key=lambda t: abs(t - _P_CROSS)) if near_peak else held)
    return tuple(moments)


@functools.lru_cache(maxsize=256)
def _still_view(effect, place, effect_size, pace, effect_size_fraction, resting=False):
    fx = effect if isinstance(effect, Effect) else preview_effect(effect)
    # Fitted round the halves a tile's still shows.
    scene = preview_still_scene(fx, still_time(effect, place, effect_size, pace, effect_size_fraction), place,
                                ("#ffffff",), pace=pace, effect_size=effect_size, live=place == "switch",
                                effect_size_fraction=effect_size_fraction, halves=True)
    minimum_width = 0.0 if resting and (place == "switch" or fx.id == "dissolve") else None
    return _fit(scene, place, None if resting else _journey(place),
                minimum_width=minimum_width) or PREVIEW_TILE_CROPS[place]


@functools.lru_cache(maxsize=8)
def _journey(place):
    """The box round every place a crossing's pointer goes, arrow included, which every effect's camera
    keeps in view; None for a switch, whose pointer stands still."""
    if place == "switch":
        return None
    points = [preview_still_scene(CLASSIC["glow"], t * PREVIEW_LOOP_S / 40, place, ("#ffffff",), live=True)["pointer"]
              for t in range(40)]
    xs, ys = [p[0] for p in points if p], [p[1] for p in points if p]
    return (min(xs), min(ys), max(xs) + PREVIEW_POINTER_ROOM, max(ys) + PREVIEW_POINTER_ROOM)


def _fit(scene, place, keep=None, *, minimum_width=None):
    """The 2:1 view still_view describes for `scene`, holding `keep` too, or None when it draws nothing."""
    boxes = [box for box, _alpha in _op_boxes(scene)] + ([keep] if keep is not None else [])
    if not boxes:
        return None
    left, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
    right, bottom = max(b[2] for b in boxes), max(b[3] for b in boxes)
    cx, cy = (left + right) / 2.0, (top + bottom) / 2.0
    level = scene["seam"] is not None and scene["seam"][1] == scene["seam"][3]
    if scene["seam"] is not None:
        # Centred on the seam across it, so the crossing sits in the middle of every tile.
        cx, cy = (cx, scene["seam"][1]) if level else (scene["seam"][0], cy)
    half_w, half_h = max(cx - left, right - cx), max(cy - top, bottom - cy)
    low, high = PREVIEW_TILE_VIEW[place]
    if minimum_width is not None:
        low = minimum_width
    width = 1.15 * max(2.0 * half_w, 4.0 * half_h)
    w, h = PREVIEW_SCREEN
    if scene["seam"] is not None and (right - left if level else bottom - top) >= 0.9 * (w if level else h):
        # A style that runs the length of the edge has no ends to show, and whole it is a sliver: a
        # close-up of the stretch the pointer crossed, PREVIEW_TILE_ROOM times as deep as its marks.
        width = min(high, max(low, PREVIEW_TILE_ROOM * (4.0 * half_h if level else 2.0 * half_w)))
        if scene["pointer"] is not None:
            px, py = scene["pointer"][:2]
            if level:
                cx = min(max(px, left + width / 2.0), right - width / 2.0)
            else:
                cy = min(max(py, top + width / 4.0), bottom - width / 4.0)
    width = min(high, max(low, width))
    return (cx - width / 2.0, cy - width / 4.0, width, width / 2.0)


def still_view(effect, place, effect_size="medium", pace=1.0, effect_size_fraction=None, *, resting=False):
    """The part of preview_still_scene a Design tile shows for `effect` at `place`, (x, y, w, h) in
    scene points, 2:1, fitted round the marks of its resting frame: an effect shown at its real size
    against the whole pointer journey filled a hundredth of its tile. The pointer glides in from
    outside it. By default the camera holds the whole pointer journey. Resting Lightning, Rocket Spark
    and pointer handoff tiles, plus the Rule switch, fit the marks more closely; playback keeps its original camera.
    It is fitted at Normal, as the still is drawn, so a Length step neither moves it nor builds a scene."""
    still_time(effect, place, effect_size, pace, effect_size_fraction)
    key = _still_key(effect)
    resting = bool(resting and (key in ("circuit_run", "shadow_handoff", "dissolve")
                               or (key == "rule" and place == "switch")
                               or (key in ("lightning_hop", "rocket_spark") and place != "switch")))
    # Size is a visual comparison: fitting anew to its marks would zoom out as they grow.
    view = _still_view(key, place, "medium", 1.0, None, resting)
    if resting and place == "notch" and view[2] < 840:
        centre_x, centre_y = view[0] + view[2] / 2, view[1] + view[3] / 2
        return (centre_x - 420, centre_y - 210, 840, 420)
    return view


def still_time(effect, place, effect_size="medium", pace=1.0, effect_size_fraction=None):
    """An authored frame on the effect's timeline for the chosen crossing or arrival."""
    if not isinstance(effect, Effect) and effect not in CLASSIC and effect not in EFFECT_IDS:
        raise ValueError(f"unknown preview effect: {effect}")
    if place not in PREVIEW_TILE_CROPS:
        raise ValueError(f"unknown preview place: {place}")
    effect_id = effect.id if isinstance(effect, Effect) else effect
    at = STILL_AT.get(effect_id, 0.1)
    if place == "switch":
        return _S_START + SWITCH_AT.get(effect_id, max(at, 0.1)) * pace
    return _P_CROSS + at if at < 0 else _P_CROSS + at * pace


def _still_key(effect):
    """The cache key for `effect`'s still: its id when the id names it, else the Effect itself."""
    effect_id = effect.id if isinstance(effect, Effect) else effect
    return effect_id if effect_id in CLASSIC or effect_id in EFFECT_IDS else effect


# The Design pages' Length: how long an effect takes to play through once the pointer crosses, and
# to land, as a multiple of its own timing. The push itself follows the hand, so it has no pace.
LENGTHS = (("short", N_("Short")), ("normal", N_("Normal")), ("long", N_("Long")))
SIZES = (("small", N_("Small")), ("medium", N_("Medium")), ("large", N_("Large")))
PACES = {"short": 0.5, "normal": 1.0, "long": 2.0}
_SIZE_FRACTIONS = {"small": 0.03, "medium": 0.045, "large": 0.06}
DESIGN_READOUT_WIDTH = 58
_PACE_STEPS = (0.5, 1.0, 2.0)
# The Design pages' Frame rate: each machine plays every effect at its own display's refresh, or a
# half or a quarter of it.
FRAME_RATES = (("display", N_("Display rate"), 1), ("half", N_("Half rate"), 2), ("quarter", N_("Quarter rate"), 4))
_PACE_PRESETS = ("short", "normal", "long")
_SIZE_STOPS = (0.03, 0.045, 0.06)
_SIZE_PRESETS = ("small", "medium", "large")
MIN_EFFECT_PACE = 0.25
MAX_EFFECT_PACE = 2.5
MIN_EFFECT_SIZE_FRACTION = 0.02
MAX_EFFECT_SIZE_FRACTION = 0.25
_MIN_EDGE_DEPTH = 24.0
_EFFECT_REFERENCE_DEPTH = 36.0


def _number(value, low, high):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and low <= value <= high


def frame_divisor(frame_rate):
    return next((divisor for value, _name, divisor in FRAME_RATES if value == frame_rate), 1)


def valid_effect_pace(value):
    return _number(value, MIN_EFFECT_PACE, MAX_EFFECT_PACE)


def valid_effect_size_fraction(value):
    return _number(value, MIN_EFFECT_SIZE_FRACTION, MAX_EFFECT_SIZE_FRACTION)


def length_preset(value):
    return _PACE_PRESETS[min(range(len(_PACE_STEPS)), key=lambda i: abs(_PACE_STEPS[i] - value))]


def size_preset(value):
    return _SIZE_PRESETS[min(range(len(_SIZE_STOPS)), key=lambda i: abs(_SIZE_STOPS[i] - value))]


def design_values(effect_pace=None, effect_size_fraction=None, length=None, size=None):
    """Resolve optional slider values and their nearest legacy presets for storage and the wire.
    A slider value wins only while its preset still agrees with it: a preset that disagrees was set
    later by something that knows only presets (a 1.5.0 to 1.5.2 peer, or 1.5.2 run on this file
    after 1.5.3), and the stale slider value would otherwise undo that change. None means not given."""
    if length not in PACES:
        length = None
    if size not in _SIZE_FRACTIONS:
        size = None
    if valid_effect_pace(effect_pace) and length in (None, length_preset(float(effect_pace))):
        pace_value = float(effect_pace)
    else:
        pace_value = PACES[length or "normal"]
    if valid_effect_size_fraction(effect_size_fraction) and size in (None, size_preset(float(effect_size_fraction))):
        fraction = float(effect_size_fraction)
    else:
        fraction = _SIZE_FRACTIONS[size or "medium"]
    return pace_value, fraction, length_preset(pace_value), size_preset(fraction)


def snap_detent(value, low, high, stops, track_fraction=0.02):
    """Snap a pointer-drag value to a legacy stop within a fraction of the slider track."""
    radius = (high - low) * track_fraction
    stop = min(stops, key=lambda item: abs(item - value))
    return stop if abs(stop - value) <= radius else value


def edge_depth(screen_w, screen_h, size="medium", size_fraction=None):
    """The edge band's depth in screen units, scaled to the shorter side of its display."""
    fraction = (float(size_fraction) if valid_effect_size_fraction(size_fraction)
                else _SIZE_FRACTIONS.get(size, _SIZE_FRACTIONS["medium"]))
    return max(_MIN_EDGE_DEPTH, min(float(screen_w), float(screen_h)) * fraction)


def effect_depth_scale(s):
    """Scale authored distances from their 1200 by 800 reference canvas to this screen and Size."""
    return edge_depth(s.screen.w, s.screen.h, getattr(s, "effect_size", "medium"),
                      getattr(s, "effect_size_fraction", None)) / _EFFECT_REFERENCE_DEPTH


def pace(length):
    return PACES.get(length, 1.0)


def format_pace(value):
    return f"{value:.2f}".rstrip("0").rstrip(".")


def play_through_seconds(style, effect_pace=1.0):
    """The selected crossing style's playback time, before the hand-driven push, in seconds."""
    fx = LOCATOR if style == "locator" else preview_effect(style) or preview_effect("glow")
    return (fx.depart_seconds or fx.arrive_seconds) * effect_pace


def design_slider_readouts(style, effect_pace, size_fraction, screen_width, screen_height):
    return (f"{play_through_seconds(style, effect_pace):.1f} s",
            f"{edge_depth(screen_width, screen_height, size_fraction=size_fraction):.0f} pt")


class Player:
    """The timeline of one machine's effects, fed the same events the glow is fed today.

    `push` while pressure builds against a boundary, `cross` when it gives, `arrive` when the
    pointer lands on this machine by a crossing, `switched` when input arrives any other way, then
    `frames(now)` returns the Pens to draw, or an empty list once everything has played out. Both a
    departure (finishing after a cross) and an arrival can be in flight at once. Coordinates are
    points relative to the desktop's top-left corner.

    Every event may name its `display`, (x, y, w, h) in the same coordinates: the effect then plays
    on that display alone, as the designs were drawn for one screen, and its Pen is clipped to it.
    Without one it plays on the whole `screen` given to `frames`."""

    def __init__(self, pace=1.0):
        self.depart = None
        self.arrival = None
        self.crossed_at = None
        # How long everything after the push takes, as a multiple of each effect's own timing.
        self.pace = pace
        self.effect_size = "medium"
        self.effect_size_fraction = None
        self.cursor_snapshot = None

    def push(self, now, method, region, at, pressure, tick_index=None, display=None):
        """`region` is dict(kind, edge, corner?, x, y, w, h); `at` is (x, y) of the pinned pointer.
        `tick_index` is the quarter just passed (1 to 3), if one was."""
        d = self.depart
        if d is None or d["crossed_at"] is not None:
            d = self.depart = {"method": method, "tick": None, "crossed_at": None, "display": None}
        # A push that goes on without naming its display, as a drain between events does, stays
        # on the one it started on.
        d.update(region=dict(region), at=at, pressure=clamp(pressure), method=method,
                 display=d["display"] if display is None else display)
        if tick_index:
            d["tick"] = (int(tick_index), now)

    def cross(self, now):
        if self.depart is not None:
            self.depart.update(crossed_at=now, pressure=0.0)

    def release(self):
        """The push stopped short: pressure is already draining through `push` calls, so this
        only forgets a departure that has drained to nothing."""
        if self.depart is not None and self.depart["crossed_at"] is None and self.depart["pressure"] <= 0.0:
            self.depart = None

    def arrive(self, now, method, at, edge, display=None, portal_view=None):
        """A crossing landed the pointer here. It replaces a switch arrival still waiting to start."""
        self.arrival = {"method": method, "at": at, "edge": edge, "started": now, "switch": False,
                        "display": display, "portal_view": portal_view}
        self.crossed_at = now

    def crossed_in(self, now):
        """A crossing landed the pointer here and something else draws it, as Glow and Beam do: a
        switch arrival gives way to it all the same."""
        if self.arrival is not None and self.arrival["switch"]:
            self.arrival = None
        self.crossed_at = now

    def switched(self, now, at, edge, fx=None, display=None):
        """Input came here by the shortcut, a menu or a switch rather than a crossing. It starts
        SWITCH_SETTLE_S later and gives way to a crossing in that time: one machine's crossing can
        send this machine's own input home over one link while its pointer lands here over the
        other, and only the crossing should show. `fx` is what it plays when that is not the
        effect `frames` is given, which the Design pages let differ from the crossing's."""
        if self.crossed_at is not None and now - self.crossed_at < SWITCH_SETTLE_S:
            return
        self.arrival = {"method": "switch", "at": at, "edge": edge, "started": now + SWITCH_SETTLE_S, "switch": True,
                        "fx": fx, "display": display}

    def frames(self, now, fx, screen, palette, reduced, dark, notch=None, portal_view=None, due=None):
        """Pens for this frame. `screen` is (w, h, os name); `notch` the Mac's dict(x, y, w, h, r)."""
        pens = []
        w, h, os_name = screen
        d = self.depart
        if d is not None:
            since = None if d["crossed_at"] is None else (now - d["crossed_at"]) / self.pace
            if since is not None and since > fx.depart_seconds + 0.05:
                self.depart = None
            elif _keeps(d, now, due):
                pens.append(d["pen"])
            elif since is not None or d["pressure"] > 0.0:
                if since is None:
                    # Pressure rises a step per pointer event and drains between them, so read
                    # raw it jumps forward and slips back out of time with the frames. Effects
                    # that move with it can follow this instead, eased on the frame clock; it
                    # holds its value from the crossing on.
                    eased, at = d.get("eased"), d.get("eased_at")
                    d["eased"] = d["pressure"] if eased is None else eased + (d["pressure"] - eased) * (
                        1.0 - math.exp(-max(0.0, now - at) / PRESSURE_EASE_S))
                    d["eased_at"] = now
                frame, local_notch = _frame(d.get("display"), w, h, notch)
                ox, oy, fw, fh = frame
                region = _region_on(d["region"], frame)
                x, y = d["at"][0] - ox, d["at"][1] - oy
                along = clamp(y / fh if region["edge"] in ("left", "right") else x / fw)
                # A tick is the push's: the designs' own departures play with none, and one carried
                # past the crossing flashed a quarter mark into Rule's shutter.
                tick = None
                if d["tick"] is not None and since is None:
                    tick = SimpleNamespace(index=d["tick"][0], age=now - d["tick"][1])
                s = state(fw, fh, os_name, d["method"], legible(palette, dark, fx), reduced=reduced, dark=dark,
                          notch=local_notch, effect_size=self.effect_size,
                          effect_size_fraction=self.effect_size_fraction,
                          region=SimpleNamespace(**region), point=point(x, y), along=along,
                          pressure=d["pressure"], pressure_eased=d.get("eased", 1.0), tick=tick,
                          since=since, pace=self.pace,
                          cursor_snapshot=self.cursor_snapshot,
                          portal_frame=(portal_view[0] if portal_view is not None and now < portal_view[2]
                              and portal_view[1]['edge'] == region['edge']
                              and max(abs(a-b) for a,b in zip(portal_view[1]['screen'], frame)) <= 2
                              and max(abs(a-b) for a,b in zip(portal_view[1]['point'], d['at'])) <= 24 else None))
                pen = _clipped(draw(fx, "depart", s, (ox, oy)), frame)
                d["pen"], d["drawn_at"] = pen, now
                if pen is not None:
                    pens.append(pen)
        a = self.arrival
        if a is not None:
            arrival_view = a.get("portal_view")
            if arrival_view is not None and now >= arrival_view[1]:
                a["portal_view"] = arrival_view = None
            since = (now - a["started"]) / self.pace
            arrival_fx = a.get("fx") or fx
            if since > arrival_fx.arrive_seconds + 0.05:
                self.arrival = None
            elif _keeps(a, now, due):
                pens.append(a["pen"])
            elif since >= 0.0:
                frame, local_notch = _frame(a.get("display"), w, h, notch)
                ox, oy, fw, fh = frame
                # A switch lands wherever the pointer was, often below the notch but nowhere near it,
                # and effects that see a notch above the pointer draw round the notch.
                s = state(fw, fh, os_name, a["method"], legible(palette, dark, arrival_fx), reduced=reduced,
                          dark=dark, notch=None if a["switch"] else local_notch, effect_size=self.effect_size,
                          effect_size_fraction=self.effect_size_fraction,
                          point=point(a["at"][0] - ox, a["at"][1] - oy), edge=a["edge"], since=since,
                          pace=self.pace, cursor_snapshot=self.cursor_snapshot,
                          portal_frame=arrival_view[0] if arrival_view is not None else None)
                pen = _clipped(draw(arrival_fx, "arrive", s, (ox, oy)), frame)
                a["pen"], a["drawn_at"] = pen, now
                if pen is not None:
                    pens.append(pen)
        return pens

    @property
    def busy(self):
        return self.depart is not None or self.arrival is not None


def _keeps(event, now, due):
    return (due is not None and event.get("pen") is not None
            and not due(event.get("display"), now - event["drawn_at"]))


def _frame(display, w, h, notch):
    """The (x, y, w, h) an effect plays in, and the notch in that frame's own coordinates, or None
    when the notch is not on it."""
    if display is None:
        return (0.0, 0.0, float(w), float(h)), notch
    x, y, dw, dh = (float(v) for v in display)
    if notch is not None and x <= notch["x"] and notch["x"] + notch["w"] <= x + dw and y <= notch["y"] < y + dh:
        notch = dict(notch, x=notch["x"] - x, y=notch["y"] - y)
    else:
        notch = None
    return (x, y, dw, dh), notch


def _region_on(region, frame):
    """`region` in `frame`'s coordinates and cut to it: an edge strip measured along the whole
    desktop runs past a shorter display, and an effect drawing along its strip would draw there."""
    x, y, w, h = frame
    left, top = max(region["x"] - x, 0.0), max(region["y"] - y, 0.0)
    right, bottom = min(region["x"] - x + region["w"], w), min(region["y"] - y + region["h"], h)
    return dict(region, x=left, y=top, w=max(right - left, 1.0), h=max(bottom - top, 1.0))


def _clipped(pen, frame):
    """`pen` clipped to `frame`, its bounds cut to match, or None when nothing is left inside."""
    if pen is None or pen.bounds is None:
        return pen
    x, y, w, h = frame
    b = pen.bounds
    box = (max(b[0], x), max(b[1], y), min(b[2], x + w), min(b[3], y + h))
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    pen.bounds = box
    pen.clip = (x, y, x + w, y + h)
    return pen
