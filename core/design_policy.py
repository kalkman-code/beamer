"""Resource ceilings shared by desktop renderers; no imported value can raise them."""

import math
import weakref

LIVE_RATE = 60
PREVIEW_RATE = 30
MIN_RATE = 15
SURFACE_BYTES = 32 * 1024 * 1024
WORK_SECONDS = 0.008
SAMPLE_FRAMES = 120
MAX_OPS = 16384
MAX_SEGMENTS = 100000
MAX_PATH = 2048
MAX_STOPS = 32
MAX_MASK_CELLS = 2048
MAX_MASKS = 2
_SEGMENT_LENGTHS = {"M": 3, "L": 3, "Q": 5, "C": 7, "Z": 1}

# Static ceilings include headroom above the edge/corner/notch fixtures; changes to a
# built-in must pass those fixtures rather than increasing a limit from an imported file.
BUILTIN_LIMITS = {
    "locator": (16, 256), "aperture": (32, 1024),
    "dissolve": (1024, 8192),
    "home_fold": (32, 512), "key_imprint": (32, 512),
    "skin": (32, 2048), "film": (64, 4096), "rupture": (128, 4096),
    "flint": (128, 1024), "filings": (256, 2048), "discharge": (256, 2048),
    "rule": (64, 2048), "gauge": (64, 4096), "rangefinder": (128, 4096),
    "crease": (64, 1024), "pleat": (64, 1024), "concertina": (64, 2048),
    "thread": (32, 1024), "weave": (64, 2048), "jacquard": (64, 2048),
    "glow": (8192, 49152), "beam": (12288, 73728),
}


class RenderLimit(ValueError):
    """Artwork is omitted when a recording or backing surface exceeds policy."""


def finite(values):
    for value in values:
        # A NaN or an infinity fails the range; floats skip isinstance, being nearly every value.
        if (value.__class__ is not float and not isinstance(value, (int, float))
                or not -10_000_000 <= value <= 10_000_000):
            raise RenderLimit("non-finite drawing value")


def finite_bulk(values):
    """`finite` for a long list: the sum goes non-finite on a NaN or an infinity and the extremes
    catch the rest, three passes in C where `finite` makes one in Python."""
    try:
        total = sum(values)
        ok = not values or (-10_000_000 <= min(values) and max(values) <= 10_000_000 and total - total == 0)
    except TypeError:
        ok = False
    if not ok:
        raise RenderLimit("non-finite drawing value")


def surface_bytes(width, height, scale=1.0, copies=1):
    finite((width, height, scale, copies))
    if width < 0 or height < 0 or scale <= 0 or copies < 1:
        raise RenderLimit("invalid surface dimensions")
    return math.ceil(width * scale) * math.ceil(height * scale) * 4 * copies


def backing_groups(boxes):
    """(box, indexes) per backing: boxes that overlap share one, so two fans on opposite edges of a
    display get a small backing each, not one across the display. Indexes keep their draw order."""
    groups = []
    for index, box in enumerate(boxes):
        box, members = tuple(box), [index]
        merged = True
        while merged:
            merged = False
            for held in groups:
                other = held[0]
                if other[0] < box[2] and box[0] < other[2] and other[1] < box[3] and box[1] < other[3]:
                    groups.remove(held)
                    box = (min(box[0], other[0]), min(box[1], other[1]), max(box[2], other[2]), max(box[3], other[3]))
                    members += held[1]
                    merged = True
                    break
        groups.append((box, sorted(members)))
    return groups


def check_surfaces(surfaces):
    if sum(surface_bytes(*surface) for surface in surfaces) > SURFACE_BYTES:
        raise RenderLimit("drawing surface budget exceeded")


class SurfacePool:
    """Account retained preview caches and live backings together, per process."""

    def __init__(self):
        self.reservations = weakref.WeakKeyDictionary()

    @property
    def used(self):
        return sum(self.reservations.values())

    def reserve(self, owner, surfaces):
        required = sum(surface_bytes(*surface) for surface in surfaces)
        if self.used - self.reservations.get(owner, 0) + required > SURFACE_BYTES:
            raise RenderLimit("total drawing surface budget exceeded")
        self.reservations[owner] = required

    def release(self, owner):
        self.reservations.pop(owner, None)


SURFACES = SurfacePool()


class SurfaceLease:
    def __init__(self, surfaces):
        SURFACES.reserve(self, surfaces)


class FrameGate:
    """Phase-locked callback gate, allowing normal display-link scheduling jitter."""

    def __init__(self, rate):
        self.interval = 1.0 / rate
        self.deadline = None

    def ready(self, now):
        if self.deadline is None:
            self.deadline = now + self.interval
            return True
        if now + min(0.001, self.interval * 0.05) < self.deadline:
            return False
        self.deadline += self.interval
        if self.deadline <= now:
            self.deadline = now + self.interval
        return True


class BoundedPath(list):
    def append(self, segment):
        if len(self) >= MAX_PATH:
            raise RenderLimit("drawing path budget exceeded")
        for value in segment[1:]:
            if value.__class__ is not float or not -10_000_000 <= value <= 10_000_000:
                finite((value,))
        super().append(segment)


def validate_mask(mask):
    """A Mask's line is finite, has length and lies level or upright; its cells are bounded,
    rising and between 0 and 1."""
    geometry, edges, values = (getattr(mask, name, None) for name in ("geometry", "edges", "values"))
    if (not isinstance(geometry, tuple) or len(geometry) != 4 or not isinstance(edges, tuple)
            or not isinstance(values, tuple) or not 1 <= len(values) <= MAX_MASK_CELLS
            or len(edges) != len(values) + 1):
        raise RenderLimit("invalid mask")
    finite(geometry + edges + values)
    x0, y0, x1, y1 = geometry
    if (x0 != x1) == (y0 != y1):
        raise RenderLimit("mask must lie level or upright")
    if any(not 0.0 <= edge <= 1.0 for edge in edges) or any(b < a for a, b in zip(edges, edges[1:])):
        raise RenderLimit("invalid mask cells")
    if any(not 0.0 <= value <= 1.0 for value in values):
        raise RenderLimit("invalid mask opacity")


def validate_pens(pens):
    """Check again at native replay, including recordings modified after generation."""
    operations = segments = 0
    previous_path = None
    # Ops of one wall share their Masks; each is checked once, held so its id stays its own.
    masks = {}
    paints = {}
    if len(pens) > 8:
        raise RenderLimit("drawing layer budget exceeded")
    for pen in pens:
        if getattr(pen, "bounds", None) is not None:
            finite(pen.bounds)
        if getattr(pen, "clip", None) is not None:
            finite(pen.clip)
        op_limit, segment_limit = getattr(pen, "limits", (MAX_OPS, MAX_SEGMENTS))
        if len(pen.ops) > op_limit or sum(len(op[1]) for op in pen.ops) > segment_limit:
            raise RenderLimit("built-in recording budget exceeded")
        for op in pen.ops:
            if not isinstance(op, (tuple, list)) or len(op) not in (6, 7, 8):
                raise RenderLimit("invalid drawing operation")
            operations += 1
            segments += len(op[1])
            if operations > MAX_OPS or segments > MAX_SEGMENTS or len(op[1]) > MAX_PATH:
                raise RenderLimit("drawing recording budget exceeded")
            finite((op[3],))
            if op[0] not in ("fill", "masked", "stroke", "image"):
                raise RenderLimit("unknown drawing operation")
            if op[4] not in ("source-over", "lighter", "screen", "multiply"):
                raise RenderLimit("unknown drawing composition")
            if op[0] == 'image':
                from core.portal_peek import Frame
                from core.portal_wire import frame_dimensions
                frame = op[2]
                if (len(op) != 6 or not isinstance(frame, Frame)
                        or frame_dimensions(frame.data, frame.codec) != (frame.width, frame.height)
                        or len(op[5]) != 6):
                    raise RenderLimit('invalid portal image')
                finite(op[5])
            elif op[0] == "stroke":
                finite((op[5],))
                if len(op) != 8 or op[5] < 0 or op[6] not in ("butt", "round", "square") or op[7] not in ("miter", "round", "bevel"):
                    raise RenderLimit("invalid stroke")
            elif len(op) != (7 if op[0] == "masked" else 6) or op[5] not in ("nonzero", "evenodd"):
                raise RenderLimit("invalid fill")
            elif op[0] == "masked":
                if not isinstance(op[6], tuple) or not 1 <= len(op[6]) <= MAX_MASKS:
                    raise RenderLimit("invalid mask")
                for mask in op[6]:
                    if id(mask) not in masks:
                        validate_mask(mask)
                        masks[id(mask)] = mask
            if op[1] != previous_path:
                numbers = []
                for segment in op[1]:
                    if not segment or len(segment) != _SEGMENT_LENGTHS.get(segment[0]):
                        raise RenderLimit("unknown path segment")
                    numbers += segment[1:]
                finite_bulk(numbers)
                previous_path = op[1]
            paint = op[2]
            if op[0] == 'image' or id(paint) in paints:
                continue
            paints[id(paint)] = paint
            if hasattr(paint, "stops"):
                if len(paint.geometry) != {"linear": 4, "radial": 6, "conic": 3}.get(paint.kind):
                    raise RenderLimit("invalid gradient")
                finite(paint.geometry)
                if len(paint.stops) > MAX_STOPS:
                    raise RenderLimit("gradient stop budget exceeded")
                for offset, rgba in paint.stops:
                    # The range test rejects a NaN or an infinite offset, so only the colour is left.
                    if not 0 <= offset <= 1 or len(rgba) != 4:
                        raise RenderLimit("invalid gradient stop")
                    finite(rgba)
            else:
                if len(paint) != 4:
                    raise RenderLimit("invalid colour")
                finite(paint)


class FrameBudget:
    """Previews step 30 -> 15 and never go dark. Live crossings use the frame budget at every refresh:
    two consecutive 24-frame windows whose p95 exceeds WORK_SECONDS step the rate from the
    display's refresh to 60, then 30, then omit the artwork (rate 0, `omitted`) until bind() is
    given another crossing, style or display. From 360 Hz a first step halves the refresh once
    its own interval is exceeded.

    Callers supply fine-resolution elapsed generation plus native replay time, excluding
    the scheduling gap between them. GetThreadTimes' coarse CPU ticks can misclassify
    sub-budget work. GPU execution still needs native acceptance measurements.
    """

    def __init__(self, preview=False):
        self.preview = preview
        self._initial_rate = PREVIEW_RATE if preview else LIVE_RATE
        self.reset()

    def reset(self):
        self.rate = self._initial_rate
        self.samples = []
        self.overruns = 0
        self.omitted = False
        self._context = None
        self._refresh = 0

    def bind(self, refresh, context):
        """Discard overload history when the crossing, style or display changes."""
        finite((refresh,))
        refresh = refresh if refresh >= MIN_RATE else LIVE_RATE
        key = (refresh, context)
        if key == self._context:
            return False
        self.reset()
        self._context = key
        self._refresh = self.rate = refresh
        return True

    @property
    def limit(self):
        return self.rate if not self.preview and 0 < self.rate < (self._refresh or self._initial_rate) else None

    def observe(self, seconds):
        """Take one frame's work; True when the rate changed."""
        finite((seconds,))
        if not self.rate:
            return False
        refresh = self._refresh or self._initial_rate
        fast = not self.preview and round(refresh) >= 360 and self.rate == refresh
        window = SAMPLE_FRAMES if self.preview else 24
        threshold = 1.0 / refresh if fast else WORK_SECONDS
        self.samples.append(max(0.0, seconds))
        if len(self.samples) < window:
            return False
        over = sorted(self.samples)[math.ceil(window * 0.95) - 1] > threshold
        self.samples.clear()
        self.overruns = self.overruns + 1 if over else 0
        if self.overruns < 2:
            return False
        if self.preview:
            rate = max(MIN_RATE, self.rate // 2)
        elif fast:
            rate = refresh / 2
        else:
            rate = next((step for step in (LIVE_RATE, LIVE_RATE // 2) if step < self.rate), 0)
        self.overruns = 0
        if rate >= self.rate:
            return False
        self.rate = rate
        self.omitted = rate == 0
        return True
