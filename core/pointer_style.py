"""Validation and runtime state for phone pointer-style overlays and the laser shortcut."""

from __future__ import annotations

import math
import time

from core.i18n import N_


CAPABILITY = "pointer_style"
LASER_SHORTCUT_KEY = "l"
LASER_MODIFIER_KEYS = frozenset(("shift", "ctrl", "alt", "cmd"))
LASER_UNAVAILABLE_STATUS = N_("Laser pointer is unavailable on this display session")

STYLES = ("dot", "ring", "spotlight", "crosshair")
SIZES = ("small", "medium", "large")
COLOURS = {
    "red": (0.95, 0.25, 0.22),
    "amber": (0.98, 0.72, 0.16),
    "mint": (0.18, 0.84, 0.56),
    "white": (0.98, 0.98, 0.99),
}
VISIBILITIES = ("held", "always", "fade")
SIZE_RADII = {
    "small": 10.0,
    "medium": 16.0,
    "large": 26.0,
}
SPOTLIGHT_RADII = {
    "small": 56.0,
    "medium": 84.0,
    "large": 124.0,
}
MAX_FADE_SECONDS = 10.0

DEFAULT_LASER_SPEC: dict[str, object] = {
    "style": "dot",
    "size": "medium",
    "colour": "red",
    "visibility": "always",
    "fade_seconds": 0.0,
    "on": True,
}


def is_laser_shortcut(key: object, held_keys: set[str] | frozenset[str] = frozenset()) -> bool:
    """Return True when an unmodified presenter laser key ('l') is pressed."""
    return key == LASER_SHORTCUT_KEY and not any(mod in held_keys for mod in LASER_MODIFIER_KEYS)


def parse_data(data: object) -> dict[str, object] | None:
    """Return a canonical pointer-style payload dict, or None if invalid."""
    if not isinstance(data, dict):
        return None
    style = data.get("style")
    size = data.get("size")
    colour = data.get("colour")
    visibility = data.get("visibility")
    fade = data.get("fade_seconds", 0.0)
    active = data.get("on", False)
    if style not in STYLES or size not in SIZES or colour not in COLOURS or visibility not in VISIBILITIES:
        return None
    if not isinstance(active, bool):
        return None
    if isinstance(fade, bool) or not isinstance(fade, (int, float)) or not math.isfinite(float(fade)):
        return None
    fade_seconds = max(0.0, min(MAX_FADE_SECONDS, float(fade)))
    return {
        "style": style,
        "size": size,
        "colour": colour,
        "visibility": visibility,
        "fade_seconds": fade_seconds,
        "on": active,
    }


def parse_message(message: object) -> dict[str, object] | None:
    """Validate a decoded wire message of type `pointer_style`."""
    if not isinstance(message, dict) or message.get("type") != "pointer_style":
        return None
    return parse_data(message.get("data"))


def shown(state: dict[str, object] | None, now: float | None = None) -> bool:
    """Return True when the pointer-style overlay should be drawn at `now`."""
    if not isinstance(state, dict):
        return False
    visibility = state.get("visibility")
    if visibility == "always":
        return True
    if visibility == "held":
        return bool(state.get("on"))
    if visibility == "fade":
        if state.get("on"):
            return True
        until = state.get("visible_until", 0.0)
        current = time.monotonic() if now is None else float(now)
        return isinstance(until, (int, float)) and current < float(until)
    return False


class PointerStyleState:
    """Tracks the active pointer-style state for the current owning peer."""

    def __init__(self) -> None:
        self._spec: dict[str, object] | None = None
        self._visible_until = 0.0

    def clear(self) -> None:
        self._spec = None
        self._visible_until = 0.0

    def apply(self, data: object, now: float | None = None) -> dict[str, object] | None:
        parsed = parse_data(data)
        if parsed is None:
            return None
        current = time.monotonic() if now is None else float(now)
        previous_on = bool(self._spec and self._spec.get("on"))
        self._spec = parsed
        if parsed["visibility"] == "fade":
            if parsed["on"]:
                self._visible_until = current + float(parsed["fade_seconds"])
            elif previous_on:
                self._visible_until = current + float(parsed["fade_seconds"])
        else:
            self._visible_until = 0.0
        return self.snapshot(current)

    def toggle_laser(self, now: float | None = None) -> dict[str, object] | None:
        current = time.monotonic() if now is None else float(now)
        if (
            self._spec is not None
            and self._spec.get("visibility") == "always"
            and shown(self.snapshot(current), current)
        ):
            self.clear()
            return None
        spec = dict(self._spec) if self._spec is not None else dict(DEFAULT_LASER_SPEC)
        spec["visibility"] = "always"
        spec["fade_seconds"] = 0.0
        spec["on"] = True
        return self.apply(spec, now=current)

    def snapshot(self, now: float | None = None) -> dict[str, object] | None:
        if self._spec is None:
            return None
        current = time.monotonic() if now is None else float(now)
        state = dict(self._spec)
        state["rgb"] = COLOURS[str(state["colour"])]
        state["radius"] = SIZE_RADII[str(state["size"])]
        state["spotlight_radius"] = SPOTLIGHT_RADII[str(state["size"])]
        state["visible_until"] = self._visible_until
        state["visible"] = shown(state, current)
        return state
