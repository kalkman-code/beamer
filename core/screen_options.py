"""Local pointer landing choices for individual destination screens."""

from core import return_edge
from core.i18n import N_

LANDING = "screen_landing"
LANDING_CHOICES = (
    ("", N_("Use default")),
    ("off", N_("At the edge")),
    ("always", N_("Always centre")),
)


def normalise_landing(value):
    if not isinstance(value, dict):
        return {}
    return {display: mode for display, mode in list(value.items())[:16]
            if isinstance(display, str) and display.isascii() and 1 <= len(display) <= 64
            and mode in ("off", "always")}


def display_at(display_map, point):
    x, y = point
    return next((key for key, rect in display_map.items()
                 if rect.x <= x < rect.x + rect.width and rect.y <= y < rect.y + rect.height), None)


def landing_mode(overrides, display, default):
    if display is not None and isinstance(overrides, dict):
        choice = overrides.get(display)
        if choice in ("off", "always"):
            return choice
    return return_edge.normalise_cursor_centering(default)
