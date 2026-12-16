"""Names and defaults shared by the desktop Settings pages."""

from dataclasses import dataclass
import re
import unicodedata

from core import crossing_gate
from core.i18n import N_
from core.return_edge import (
    CENTRE_POINTER_ON_LEAVE_DEFAULT,
    CURSOR_CENTERING_DEFAULT,
    CURSOR_CENTERING_MODES,
    normalise_centre_pointer_on_leave,
    normalise_cursor_centering,
    valid_centre_pointer_on_leave,
    valid_cursor_centering,
)


@dataclass(frozen=True)
class SearchEntry:
    page: str
    key: str
    title: str
    summary: str
    labels: tuple[str, ...]


def _search_text(value):
    value = unicodedata.normalize('NFKC', value).casefold()
    for symbol, name in (('⌘', ' cmd '), ('⌃', ' ctrl '), ('⌥', ' alt '), ('⇧', ' shift ')):
        value = value.replace(symbol, name)
    value = re.sub(r'\b(control|option|command)\b',
                   lambda match: {'control': 'ctrl', 'option': 'alt', 'command': 'cmd'}[match[0]], value)
    return ' '.join(re.findall(r'\w+', value))


def search_settings(entries, query):
    """Search translated UI labels and shortcut chords without reading editable values."""
    words = _search_text(query).split()
    if not words:
        return []
    matches = []
    for entry in entries:
        haystack = _search_text(' '.join((entry.title, entry.summary, *entry.labels)))
        if all(word in haystack for word in words):
            matches.append(entry)
    phrase = ' '.join(words)
    # Titles first, then an entry holding the whole phrase (a disclosure named by the query) ahead of
    # one that only holds each word somewhere.
    return sorted(matches, key=lambda entry: (
        not all(word in _search_text(entry.title) for word in words),
        not any(phrase in _search_text(text) for text in (entry.title, entry.summary, *entry.labels))))


PAGE_TITLES = {
    "overview": N_("Overview"),
    "crossing": N_("Crossing"),
    "features": N_("Keys & mouse"),
    "design": N_("Design"),
    "mobile": N_("Mobile"),
    "transfers": N_("Transfers"),
    "audio": N_("Audio"),
    "readiness": N_("Readiness"),
    "app": N_("App"),
}
PAGE_KEYS = tuple(PAGE_TITLES)

# Keep the page registry (and its shortcut bindings) independent of display order.
TASK_GROUPS = (
    (N_("Set up"), ("computers", "mobile", "readiness", "overview")),
    (N_("Move between computers"), ("crossing", "features")),
    (N_("Share"), ("transfers", "audio", "app-beam")),
    (N_("Look and feel"), ("design", "app")),
)
TASK_LABEL = N_("Group sidebar pages by task")
TASK_HELP = N_("Show related pages together on this computer. Keyboard shortcuts stay the same.")


def sidebar_groups(keys, by_task):
    """Return non-empty sections for the pages enabled in this build."""
    if not by_task:
        return ((None, tuple(keys)),)
    remaining = dict.fromkeys(keys)
    groups = []
    for heading, members in TASK_GROUPS:
        visible = tuple(key for key in members if key in remaining)
        if visible:
            groups.append((heading, visible))
            for key in visible:
                del remaining[key]
    if remaining:
        groups.append((None, tuple(remaining)))
    return tuple(groups)


CONTROL_DEFAULTS = {
    "sidebar_by_task": False,
    "resistance_px": 120,
    "hold_full_screen": False,
    "crossing_excluded_apps": crossing_gate.DEFAULT_EXCLUDED_APPS,
    "cursor_centering": CURSOR_CENTERING_DEFAULT,
    "centre_pointer_on_leave": CENTRE_POINTER_ON_LEAVE_DEFAULT,
    "effect_length": "normal",
    "effect_size": "medium",
    "effect_pace": 1.0,
    "effect_size_fraction": 0.045,
    "tray_response_time": False,
}

# Platform-specific placement and wording are intentional: macOS exposes this in App settings,
# while Windows exposes it in the system tray menu. Both controls persist locally and are never
# part of Same on all machines.
CONTROL_INVENTORY = {
    "tray_response_time": {
        "page": {"mac": "app", "windows": "app"},
        "name": {
            "mac": N_("Show response time in menu bar"),
            "windows": N_("Show response time in tray"),
        },
        "default": CONTROL_DEFAULTS["tray_response_time"],
        "persistence": {"mac": "tray_response_time", "windows": "tray_response_time"},
        "same_group": None,
        "supported_difference": "Native status area: macOS menu bar; Windows system tray.",
    },
}


def merged_crossing_controls(resistance, local_resistance, hold, local_hold):
    """Carry the former local-display controls into the shared crossing settings."""
    if (type(resistance) is int and type(local_resistance) is int
            and resistance == CONTROL_DEFAULTS["resistance_px"]
            and local_resistance != CONTROL_DEFAULTS["resistance_px"]):
        resistance = local_resistance
    if type(hold) is bool and type(local_hold) is bool:
        hold = hold or local_hold
    return resistance, hold
