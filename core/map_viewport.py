"""View-only transform for the Crossing arrangement map."""

import math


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
