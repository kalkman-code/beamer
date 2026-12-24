"""View-only transform for the Crossing arrangement map."""

import math

ROOM_X, ROOM_Y = 0.10, 0.12
NARROW, SHORT = 480, 260
LOCK_SIZE, LOCK_GAP, LOCK_MARGIN, LOCK_MIN_WIDTH = 30, 4, 6, 50
MIN_HEIGHT, MAX_HEIGHT, HEIGHT_SHARE = 288, 520, 0.62


def map_height(view_height):
    return max(MIN_HEIGHT, min(MAX_HEIGHT, round(view_height * HEIGHT_SHARE)))


def room(width, height, margin_x=12, margin_y=27):
    return (max(margin_x, min(width * ROOM_X, margin_x + (width - NARROW) * 0.2)),
            max(margin_y, min(height * ROOM_Y, margin_y + (height - SHORT) * 0.2)))


def names_top(width, height, names, badge, lock):
    block = names + LOCK_GAP + LOCK_SIZE
    if not lock or width < LOCK_MIN_WIDTH or height < block + 2 * LOCK_MARGIN:
        return max(2.0, (height - badge - names) / 2), False
    return max(LOCK_MARGIN, (height - block) / 2), True


def lock_box(screen, below, foot=LOCK_MARGIN, taken=()):
    x, y, width, height = screen
    left, top = round(x + width / 2 - LOCK_SIZE / 2), math.ceil(below + LOCK_GAP)
    if width < LOCK_MIN_WIDTH or top + LOCK_SIZE > y + height - foot + 1:
        return None
    if any(left < ox + ow and ox < left + LOCK_SIZE and top < oy + oh and oy < top + LOCK_SIZE
           for ox, oy, ow, oh in taken):
        return None
    return left, top, LOCK_SIZE, LOCK_SIZE


class MapViewport:
    def __init__(self):
        self.geometry = None
        self.zoom = 1.0
        self.pan = (0.0, 0.0)

    def reset(self):
        self.zoom = 1.0
        self.pan = (0.0, 0.0)

    def fit(self, frames, width, height, margin_x=12, margin_y=27):
        # Track individual screen geometry so rearrangements with unchanged outer
        # bounds also return to fit. Selection and status updates preserve zoom.
        geometry = (tuple(frames), width, height)
        if geometry != self.geometry:
            self.geometry = geometry
            self.reset()
        left = min(x for x, y, w, h in frames)
        top = min(y for x, y, w, h in frames)
        right = max(x + w for x, y, w, h in frames)
        bottom = max(y + h for x, y, w, h in frames)
        scale = min(max(1, width - 2 * margin_x) / max(1, right - left),
                    max(1, height - 2 * margin_y) / max(1, bottom - top))
        return ((left + right) / 2, (top + bottom) / 2, right - left, bottom - top,
                scale * self.zoom, width / 2 + self.pan[0], height / 2 + self.pan[1])

    def zoom_at(self, x, y, width, height, steps):
        previous = self.zoom
        self.zoom = min(32.0, max(0.5, previous * math.exp(max(-5, min(5, steps)))))
        ratio = self.zoom / previous
        cx, cy = width / 2, height / 2
        self.pan = (x - cx + (self.pan[0] + cx - x) * ratio,
                    y - cy + (self.pan[1] + cy - y) * ratio)
