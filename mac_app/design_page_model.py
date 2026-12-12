"""Design studio decisions shared by the native controls and pure acceptance tests."""

from dataclasses import dataclass
import math
from core.settings_sync import valid_shortcut_colour
from core.colour_catalogue import colour_role
from core.i18n import N_


TRIGGERS = (
    ("crossing", "Crossing", N_("Cross an edge."), "arrow.left.arrow.right"),
    ("switch", "Shortcut", N_("Use a key or menu."), "keyboard"),
    ("shake", "Shake", N_("Shake to return."), "waveform.path"),
)


def style_entries(groups):
    return tuple(entry for _family, entries in groups for entry in entries)


def sheet_geometry(width, count, caption_heights=(), minimum=100, balanced=False, preview_height=62,
                   balance_rows=False, columns=None, minimum_height=104):
    columns = max(1, int(columns)) if columns is not None else max(
        1, int((width + 8) // (minimum + 8)))
    if balanced and count:
        columns = next(n for n in range(min(columns, count), 0, -1) if count % n == 0)
    cell = (width - 8 * (columns - 1)) / columns
    result, top = [], 0
    row_count = math.ceil(count / columns) if count else 0
    base, extra = divmod(count, row_count) if row_count else (0, 0)
    start = 0
    for row in range(row_count):
        size = base + (row < extra) if balance_rows else min(columns, count - start)
        height = max(minimum_height, max(caption_heights[start:start + size], default=30) + 12 + preview_height)
        offset = (columns - size) * (cell + 8) / 2 if balance_rows else 0
        for column in range(size):
            x = offset + column * (cell + 8)
            result.append((x, top, min(cell, width - x), height))
        top += height + 8
        start += size
    return tuple(result)


def studio_geometry(width):
    """Body width, after sidebar and page margins; no nested scrolling region."""
    if width < 376:
        return ((0, 0, width), (0, 1, width))
    inspector = min(300, max(200, width * .46))
    return ((0, 0, width - inspector - 16), (width - inspector, 0, inspector))


def shortcut_colour(crossing):
    value = crossing.get("shortcut_colour", "match")
    return crossing.get("glow_colour", "signal") if value == "match" else value




@dataclass
class DesignSelection:
    crossing_colour: str = "signal"
    shortcut_colour: str = "match"
    trigger: str = "crossing"

    def select_trigger(self, trigger):
        if trigger not in {key for key, *_rest in TRIGGERS}:
            raise ValueError("Unknown Design trigger")
        self.trigger = trigger

    def save(self, crossing):
        return {**crossing, "glow_colour": self.crossing_colour,
                "shortcut_colour": self.shortcut_colour}


DESIGN_ROWS = (
    "Trigger", "Applies to", "Custom design for this crossing", "Reset", "Style sheet",
    "Selected animation", "Replay preview", "Show at", "Colour role", "Shortcut colour source",
    "Preset colours", "Custom solid or gradient", "Colour stops", "Colour stop 1", "Colour stop 2",
    "Colour stop 3", "Colour stop 4", "Colour stop 5", "Colour stop 6", "Colour stop 7", "Colour stop 8",
    "Gradient angle", "Undo colour changes", "Length", "Effect depth", "Frame rate",
    "Shuffle styles", "Animate on this screen", "Landing marker", "Notch style", "Notch afterglow",
    "Saved designs", "Match design with", "Trackpad feedback", "Ticks at", "Try it", "Window appearance",
    "Shake animation",
    "Stop following", "Saved design choice", "Save current / Import / Rename",
    "Apply / Undo / Export / Remove / Close",
)


def design_row_inventory():
    repeated = {"Preset colours", "Custom solid or gradient", "Colour stops", "Gradient angle",
                "Undo colour changes", *(f"Colour stop {number}" for number in range(1, 9)), "Style sheet"}
    return tuple(f"{owner} · {row}" if row in repeated else row for row in DESIGN_ROWS
                 for owner in (("Crossing", "Shortcut") if row in repeated else ("",)))
