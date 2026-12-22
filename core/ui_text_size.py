"""Local text size preference: how many pixels a logical type size is drawn at.

Like `core.ui_font` and `core.ui_zoom`, the choice stays on each computer and is never synced.
Window size (`core.ui_zoom`) scales words, controls and spacing together; this scales the words
alone, so more of a page stays in view.
"""

from __future__ import annotations

from core import feature_flags

SETTING = "ui_text_size"
DEFAULT = "standard"
SCALES = {"standard": 1.0, "large": 1.15, "larger": 1.3}
CHOICES = tuple(SCALES)

# The most a size may grow, in pixels. Small text gains the full share; a page title or pairing
# code is already easy to read and would otherwise outgrow its row.
GROWTH_LIMIT = 6

_LARGEST = 512


def normalise(value) -> str:
    """Return a valid text size key, falling back to 'standard' on unknown or invalid input."""
    if not isinstance(value, str):
        return DEFAULT
    cleaned = value.strip().lower()
    return cleaned if cleaned in SCALES else DEFAULT


def active(value) -> str:
    """The size to draw at: the saved choice, or 'standard' while the feature is off."""
    return normalise(value) if feature_flags.UI_TEXT_SIZE_ENABLED else DEFAULT


def pixels(size, choice=DEFAULT) -> int:
    """The whole pixels a logical `size` takes at `choice`.

    Each whole size has a pixel size of its own at every choice, so `logical()` can undo it."""
    base = max(1, round(size))
    growth = int(base * (SCALES[normalise(choice)] - 1) + 0.5)
    return base + min(GROWTH_LIMIT, growth)


_LOGICAL = {choice: {pixels(size, choice): size for size in range(1, _LARGEST)} for choice in CHOICES}


def logical(drawn: int, choice=DEFAULT) -> int:
    """The logical size drawn as `drawn` pixels at `choice`: the inverse of `pixels()`.

    A pixel size no logical size takes answers with the nearest smaller one."""
    sizes = _LOGICAL[normalise(choice)]
    for candidate in range(int(drawn), 0, -1):
        if candidate in sizes:
            return sizes[candidate]
    return max(1, int(drawn))
