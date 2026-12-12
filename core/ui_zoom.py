"""Settings-window zoom, independent of the display's device-pixel ratio."""

import math

SETTING = "ui_zoom"
LEVELS = (.75, .8, .9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)


def normalise(value):
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        return 1.0
    return min(LEVELS[-1], max(LEVELS[0], value))


def step(value, direction):
    value = normalise(value)
    if direction > 0:
        return next((level for level in LEVELS if level > value), LEVELS[-1])
    return next((level for level in reversed(LEVELS) if level < value), LEVELS[0])


def content_size(width, height, zoom):
    zoom = normalise(zoom)
    return width / zoom, height / zoom


def window_size(width, height, zoom, minimum, screen):
    """The content size that keeps at least `minimum` logical points at this zoom, capped by the
    screen, so a large zoom makes the window bigger instead of squeezing the page out of it."""
    zoom = normalise(zoom)
    return (max(width, min(minimum[0] * zoom, screen[0])),
            max(height, min(minimum[1] * zoom, screen[1])))
