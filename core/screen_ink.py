"""Strict Pocket screen-ink decoding, PNG rendering and local saving."""

from datetime import datetime
import os
from pathlib import Path
import re
import struct
import threading
import zlib

CAPABILITY = "screen-ink-v1"
MESSAGE = "screen_ink"
SCALE = 10_000
COLOUR = "#FFD60A"
LINE_WIDTH = 60
MAX_STROKES = 200
MAX_POINTS = 8_000
MAX_DIMENSION = 16_384
MAX_MESSAGE_BYTES = 128 * 1024
_FIELDS = frozenset(("version", "request", "width", "height", "colour", "line_width", "strokes"))
_REQUEST = re.compile(r"[0-9a-f]{32}\Z")
_RGBA = bytes((255, 214, 10, 255))
# Scanlines the rasteriser may visit for one drawing. Real ink is short segments well inside this;
# a crafted corner-to-corner zigzag of 8000 points would otherwise cost minutes of CPU.
MAX_RENDER_ROWS = 2_000_000
_SAVING = threading.Lock()


def read(message):
    """Return the validated drawing or None for any malformed wire value."""
    if (not isinstance(message, dict) or set(message) != {"type", "data"}
            or message["type"] != MESSAGE or not isinstance(message["data"], dict)):
        return None
    data = message["data"]
    if (set(data) != _FIELDS or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["request"], str) or _REQUEST.fullmatch(data["request"]) is None
            or type(data["width"]) is not int or type(data["height"]) is not int
            or not (1 <= data["width"] <= MAX_DIMENSION)
            or not (1 <= data["height"] <= MAX_DIMENSION)
            or data["colour"] != COLOUR
            or type(data["line_width"]) is not int or data["line_width"] != LINE_WIDTH):
        return None
    raw_strokes = data["strokes"]
    if (not isinstance(raw_strokes, list) or not 1 <= len(raw_strokes) <= MAX_STROKES
            or any(not isinstance(stroke, list) or not stroke for stroke in raw_strokes)):
        return None
    count = sum(len(stroke) for stroke in raw_strokes)
    if count > MAX_POINTS:
        return None
    strokes = []
    for stroke in raw_strokes:
        points = []
        for point in stroke:
            if (not isinstance(point, list) or len(point) != 2
                    or type(point[0]) is not int or type(point[1]) is not int
                    or not (0 <= point[0] <= SCALE and 0 <= point[1] <= SCALE)):
                return None
            points.append((point[0], point[1]))
        strokes.append(tuple(points))
    return {"request": data["request"], "width": data["width"], "height": data["height"],
            "strokes": tuple(strokes)}


def stroke_width(width, height):
    """Ink width in pixels at the requested output dimensions."""
    return min(width, height) * LINE_WIDTH / SCALE


def _chunk(kind, data):
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xffffffff)


def _fill_span(pixels, width, y, left, right):
    first = max(0, int(left))
    end = min(width, int(right) + 1)
    if end > first:
        start = (y * width + first) * 4
        pixels[start:(y * width + end) * 4] = _RGBA * (end - first)


def _disc(pixels, width, height, cx, cy, radius):
    radius_sq = radius * radius
    first_y = max(0, int(cy - radius - 0.5))
    last_y = min(height - 1, int(cy + radius - 0.5))
    for y in range(first_y, last_y + 1):
        dy = y + 0.5 - cy
        remaining = radius_sq - dy * dy
        if remaining < 0:
            continue
        half = remaining ** 0.5
        _fill_span(pixels, width, y, cx - half - 0.5, cx + half - 0.5)


def _segment_normal(first, second, radius):
    dx, dy = second[0] - first[0], second[1] - first[1]
    length = (dx * dx + dy * dy) ** 0.5
    return -dy * radius / length, dx * radius / length


def _segment(pixels, width, height, first, second, radius):
    ax, ay = first
    bx, by = second
    if ax == bx and ay == by:
        _disc(pixels, width, height, ax, ay, radius)
        return

    nx, ny = _segment_normal(first, second, radius)
    quad = ((ax + nx, ay + ny), (bx + nx, by + ny),
            (bx - nx, by - ny), (ax - nx, ay - ny))
    first_y = max(0, int(min(ay, by) - radius - 0.5))
    last_y = min(height - 1, int(max(ay, by) + radius - 0.5))
    for y in range(first_y, last_y + 1):
        scan = y + 0.5
        crossings = []
        for index, (x1, y1) in enumerate(quad):
            x2, y2 = quad[(index + 1) % 4]
            if y1 == y2:
                if scan == y1:
                    crossings.extend((x1, x2))
            elif min(y1, y2) <= scan <= max(y1, y2):
                crossings.append(x1 + (scan - y1) * (x2 - x1) / (y2 - y1))
        if crossings:
            _fill_span(pixels, width, y, min(crossings) - 0.5, max(crossings) - 0.5)
    _disc(pixels, width, height, ax, ay, radius)
    _disc(pixels, width, height, bx, by, radius)


def render_png(strokes, width, height):
    """Render frame-relative strokes as an opaque-yellow RGBA PNG."""
    if type(width) is not int or type(height) is not int or width < 1 or height < 1:
        raise ValueError("invalid image dimensions")
    radius = stroke_width(width, height) / 2
    if render_rows(strokes, width, height) > MAX_RENDER_ROWS:
        raise ValueError("drawing too complex to render")
    pixels = bytearray(width * height * 4)
    for stroke in strokes:
        points = []
        for x, y in stroke:
            point = (x * width / SCALE, y * height / SCALE)
            if points and point == points[-1]:
                continue
            if len(points) >= 2:
                ax, ay = points[-2]
                bx, by = points[-1]
                cx, cy = point
                if ((ay == by == cy and (bx - ax) * (cx - bx) >= 0)
                        or (ax == bx == cx and (by - ay) * (cy - by) >= 0)):
                    normal = _segment_normal(points[-2], points[-1], radius)
                    # Equal geometry can round differently at tangent pixels; retain those vertices.
                    if (max(abs(normal[0]), abs(normal[1])) >= radius
                            and normal == _segment_normal(points[-1], point, radius)
                            and normal == _segment_normal(points[-2], point, radius)):
                        points[-1] = point
                        continue
            points.append(point)
        if len(points) == 1:
            _disc(pixels, width, height, *points[0], radius)
        else:
            for first, second in zip(points, points[1:]):
                _segment(pixels, width, height, first, second, radius)
    scanlines = bytearray((width * 4 + 1) * height)
    stride = width * 4
    for row in range(height):
        target = row * (stride + 1)
        scanlines[target + 1:target + 1 + stride] = pixels[row * stride:(row + 1) * stride]
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(scanlines)) + _chunk(b"IEND", b""))


def render_rows(strokes, width, height):
    """Scanlines render_png would visit: each dot and segment spans its height plus the pen."""
    pen = stroke_width(width, height) + 2
    rows = 0
    for stroke in strokes:
        ys = [y * height / SCALE for _x, y in stroke]
        if len(ys) == 1:
            rows += pen
            continue
        # Each segment scans its own span and then fills a disc at both of its ends.
        rows += sum(abs(b - a) + 3 * pen for a, b in zip(ys, ys[1:]))
    return rows


def save_drawing_in_background(strokes, width, height, logger, peer):
    """Render and save on one worker thread; a drawing that arrives mid-save is not saved."""
    if not _SAVING.acquire(blocking=False):
        logger.info("Pocket drawing from %s not saved: the previous one is still saving", peer)
        return None

    def run():
        try:
            path = save_png(render_png(strokes, width, height))
            logger.info("Pocket drawing from %s saved to %s (%dx%d)", peer, path, width, height)
        except Exception as exc:
            logger.warning("Pocket drawing from %s not saved: %s", peer, exc)
        finally:
            _SAVING.release()

    try:
        worker = threading.Thread(target=run, name="Beamer-screen-ink", daemon=True)
        worker.start()
    except BaseException:
        _SAVING.release()
        raise
    return worker


def save_png(data, folder=None, now=None):
    """Save a drawing without replacing an existing file and return its path."""
    target = Path(folder).expanduser() if folder is not None else Path.home() / "Pictures" / "Beamer"
    target.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%d-%m-%Y %H.%M.%S")
    base = f"Pocket drawing {stamp}"
    index = 1
    while True:
        suffix = "" if index == 1 else f" {index}"
        path = target / f"{base}{suffix}.png"
        try:
            with path.open("xb") as output:
                output.write(data)
            return str(path)
        except FileExistsError:
            index += 1
