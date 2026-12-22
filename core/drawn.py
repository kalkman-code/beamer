"""A crossing drawn by hand on one display: a stretch of its edge that may wrap round corners.

The overlay turns the pointer into a distance round the display's edge, clockwise from the top-left
corner, and the line follows that distance from the first click to the second, any length and
either way round. What is kept is the path as each edge's piece of it, so the zones compiled from it
are the edge zones both engines already hit-test (a display, a side and a contact span):

    {"display": "0", "path": [{"side": "right", "span": [0.2, 1.0]}, {"side": "top", "span": [0.8, 1.0]}]}

A span is a fraction along its edge in the edge's own direction, top to bottom or left to right, as
return_edge.edge_offset measures it. `display` is the app's key for the display, None for a machine
that keys none. It lives on the peer's entry in this machine's settings and no message carries it.
"""

import math

from core import return_edge

EDGES = return_edge.EDGES
# Clockwise from the top-left corner: the order the edges come in, and the way each one runs.
CLOCKWISE = ("top", "right", "bottom", "left")
# A second click this close to the first is a slip, not a crossing: drawing carries on.
MIN_TRAVEL_PX = 24.0
MAX_PIECES = 8
SPAN_PLACES = 4
# Neither painter accepts a stroke this short (edge_tools, zone_painter). A cut leaves nothing
# narrower: a sliver beside a corner trim or a rounded third still crossed at the edge's end pixel.
MIN_SPAN = .002


def perimeter(width, height):
    return 2.0 * (width + height)


def project(width, height, x, y):
    """The distance round the edge, clockwise from the top-left corner, of the edge point nearest
    (x, y). How far the pointer is from the edge does not matter, only which edge it is nearest."""
    x = min(max(float(x), 0.0), float(width))
    y = min(max(float(y), 0.0), float(height))
    nearest = min((y, "top"), (width - x, "right"), (height - y, "bottom"), (x, "left"))[1]
    if nearest == "top":
        return x
    if nearest == "right":
        return width + y
    if nearest == "bottom":
        return width + height + (width - x)
    return 2 * width + height + (height - y)


def point_at(width, height, distance):
    """The edge point `distance` clockwise from the top-left corner, wrapping round."""
    total = perimeter(width, height)
    t = distance % total if total > 0 else 0.0
    if t <= width:
        return t, 0.0
    if t <= width + height:
        return float(width), t - width
    if t <= 2 * width + height:
        return width - (t - width - height), float(height)
    return 0.0, height - (t - 2 * width - height)


def step(width, height, held, now):
    """The signed travel from distance `held` to `now` the short way round, so a line that follows
    the pointer keeps going past the top-left corner instead of jumping back round the screen."""
    total = perimeter(width, height)
    delta = (now - held) % total
    return delta - total if delta > total / 2 else delta


def path(width, height, start, travel):
    """Each edge's piece of the line from `start` going `travel` round (negative is anticlockwise),
    in the order drawn. A whole loop or more is every edge whole."""
    total = perimeter(width, height)
    if total <= 0 or abs(travel) < 1e-9:
        return []
    if abs(travel) >= total:
        return [{"side": side, "span": [0.0, 1.0]} for side in CLOCKWISE]
    low, high = (start, start + travel) if travel > 0 else (start + travel, start)
    bounds = []
    origin = 0.0
    for side in CLOCKWISE:
        length = width if side in ("top", "bottom") else height
        bounds.append((side, origin, origin + length))
        origin += length
    pieces = []
    for lap in (-1, 0, 1):
        for side, begin, end in bounds:
            begin, end = begin + lap * total, end + lap * total
            a, b = max(low, begin), min(high, end)
            if b - a <= 1e-9:
                continue
            length = end - begin
            # Clockwise runs left to right on top and top to bottom on the right, but right to left
            # on the bottom and bottom to top on the left: those two are turned round.
            near, far = (a - begin) / length, (b - begin) / length
            if side in ("bottom", "left"):
                near, far = 1.0 - far, 1.0 - near
            near, far = round(near, SPAN_PLACES), round(far, SPAN_PLACES)
            if near < far:
                pieces.append((a, {"side": side, "span": [near, far]}))
    pieces.sort(key=lambda item: item[0], reverse=travel < 0)
    return [piece for _at, piece in pieces]


def rounded_point(width, height, distance, inset=0.0, radius=0.0):
    """Where the overlay draws `distance` round the edge: on the edge brought in by `inset`, with
    each corner turned on a quarter circle of `radius`, so the line rounds a corner instead of
    folding. The radius is taken from the length either side of the corner, which keeps the
    distances the line follows those the pointer gives."""
    w, h = max(width - 2 * inset, 0.0), max(height - 2 * inset, 0.0)
    radius = max(0.0, min(radius, w / 2, h / 2))
    total = perimeter(w, h)
    if total <= 0 or perimeter(width, height) <= 0:
        return float(inset), float(inset)
    # Level with the same point of the edge on the inset outline, which is shorter: the distance
    # itself would put the point further round than the pointer is.
    t = distance % perimeter(width, height)
    x, y = point_at(width, height, t)
    along_x, along_y = min(max(x - inset, 0.0), w), min(max(y - inset, 0.0), h)
    if t < width:
        t = along_x
    elif t < width + height:
        t = w + along_y
    elif t < 2 * width + height:
        t = w + h + (w - along_x)
    else:
        t = 2 * w + h + (h - along_y)
    # Each corner clockwise: where it is round the edge, where it is, and the way in and the way out.
    corners = ((0.0, (0.0, 0.0), (0, -1), (1, 0)), (w, (w, 0.0), (1, 0), (0, 1)),
               (w + h, (w, h), (0, 1), (-1, 0)), (2 * w + h, (0.0, h), (-1, 0), (0, -1)),
               (total, (0.0, 0.0), (0, -1), (1, 0)))
    for at, (cx, cy), way_in, way_out in corners:
        offset = t - at
        if radius > 0 and -radius <= offset <= radius:
            # The arc's centre sits `radius` in from both edges that meet here.
            centre_x = cx - way_in[0] * radius + way_out[0] * radius
            centre_y = cy - way_in[1] * radius + way_out[1] * radius
            angle = (offset + radius) / (2 * radius) * math.pi / 2
            x = centre_x - way_out[0] * radius * math.cos(angle) + way_in[0] * radius * math.sin(angle)
            y = centre_y - way_out[1] * radius * math.cos(angle) + way_in[1] * radius * math.sin(angle)
            return x + inset, y + inset
    x, y = point_at(w, h, t)
    return x + inset, y + inset


def line_points(width, height, start, travel, inset=0.0, radius=0.0, spacing=4.0):
    """The overlay's line from `start` going `travel` round, as points `spacing` apart."""
    count = max(1, int(abs(travel) / spacing))
    return [rounded_point(width, height, start + travel * index / count, inset, radius) for index in range(count + 1)]


class Stroke:
    """The overlay's one gesture on a display `width` by `height`: a click starts the line where the
    pointer meets the edge, moving follows it round, and a second click ends it. `finish` gives the
    path, or None for a click too close to the first, when drawing carries on."""

    def __init__(self, width, height):
        self.width, self.height = float(width), float(height)
        self.start = None
        self.travel = 0.0
        self._held = None

    @property
    def drawing(self):
        return self.start is not None

    def hover(self, x, y):
        """The edge point a click here would start from, or the line's end while drawing."""
        if self.drawing:
            self.move(x, y)
            return point_at(self.width, self.height, self.start + self.travel)
        return point_at(self.width, self.height, project(self.width, self.height, x, y))

    def begin(self, x, y):
        self.start = self._held = project(self.width, self.height, x, y)
        self.travel = 0.0

    def move(self, x, y):
        if not self.drawing:
            return
        now = project(self.width, self.height, x, y)
        total = perimeter(self.width, self.height)
        self.travel = max(-total, min(total, self.travel + step(self.width, self.height, self._held, now)))
        self._held = now

    def finish(self, x, y):
        self.move(x, y)
        if abs(self.travel) < MIN_TRAVEL_PX:
            return None
        return path(self.width, self.height, self.start, self.travel)


def read(value):
    """A stored drawing as {"display", "path"}, or None when it is not one; never raises."""
    if not isinstance(value, dict):
        return None
    display = value.get("display")
    if display is not None and not (isinstance(display, str) and display.isascii() and 1 <= len(display) <= 64):
        return None
    pieces = value.get("path")
    if not isinstance(pieces, list) or not 1 <= len(pieces) <= MAX_PIECES:
        return None
    read_pieces = []
    for piece in pieces:
        if not isinstance(piece, dict) or piece.get("side") not in EDGES:
            return None
        span = piece.get("span")
        if (not isinstance(span, list) or len(span) != 2
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in span)):
            return None
        low, high = float(span[0]), float(span[1])
        if not 0.0 <= low < high <= 1.0:
            return None
        if high - low > MIN_SPAN:
            read_pieces.append({"side": piece["side"], "span": [low, high]})
    return {"display": display, "path": read_pieces} if read_pieces else None


def overlaps(one, two):
    """Whether two spans along one edge share more than a point."""
    return min(one[1], two[1]) - max(one[0], two[0]) > 1e-9


def cut(span, gaps):
    """What is left of `span` once every one of `gaps` is taken out of it, as spans in order."""
    pieces = [list(span)]
    for low, high in sorted(gaps):
        kept = []
        for a, b in pieces:
            if b <= low or a >= high:
                kept.append([a, b])
                continue
            if low - a > MIN_SPAN:
                kept.append([a, round(low, SPAN_PLACES)])
            if b - high > MIN_SPAN:
                kept.append([round(high, SPAN_PLACES), b])
        pieces = kept
    # Rounding a short remainder can collapse or reverse it, especially beside a third.
    return [piece for piece in pieces if piece[1] - piece[0] > MIN_SPAN]


def third_span(part):
    index = return_edge.PARTS.index(part)
    return [index / 3.0, (index + 1) / 3.0]


def thirds_touched(span):
    """The thirds of an edge a span lies across, for keeping other ways out of them."""
    return [part for part in return_edge.PARTS if overlaps(span, third_span(part))]
