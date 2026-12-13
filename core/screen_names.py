"""Per-screen custom monitor names keyed by stable display ID and synced via profile registers."""

from core import identify_screens
from core.i18n import tr

MAX_NAME_LENGTH = 48
MAX_KEY_LENGTH = 128


def valid_key(value):
    return isinstance(value, str) and value.isascii() and len(value) <= MAX_KEY_LENGTH


def normalise_name(value):
    """Return a clean single-line screen name ('' means default 'Screen N'), or None if invalid."""
    if value is None:
        return ""
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.replace("\r", " ").replace("\n", " ").split())
    if len(cleaned) > MAX_NAME_LENGTH:
        return None
    return cleaned


def hardware_id(tile, display):
    """Capture an identified screen for a pending edit. An index can be reassigned."""
    key = "" if display is None else str(display)
    displays = tile.get("displays") if isinstance(tile, dict) else None
    if isinstance(displays, dict):
        info = displays.get(key)
        if isinstance(info, dict):
            sid = info.get("stable_id")
            if isinstance(sid, str) and sid.isascii() and 1 <= len(sid) <= MAX_KEY_LENGTH:
                return sid
    return None


def stable_display_id(tile, display):
    """Return the hardware/OS stable ID for `(tile, display)`, falling back to the display key."""
    key = "" if display is None else str(display)
    sid = hardware_id(tile, display)
    if sid is not None:
        return sid
    return key if valid_key(key) else ""


def _profile_for(settings, profile_id=None):
    if not isinstance(settings, dict):
        return {}
    desk = settings.get("crossing_desk")
    if not isinstance(desk, dict):
        return {}
    pid = profile_id or (desk.get("active") or {}).get("value")
    profile = (desk.get("profiles") or {}).get(pid)
    return profile if isinstance(profile, dict) else {}


def _tile_for(settings, computer, tile=None):
    if isinstance(tile, dict):
        return tile
    if not isinstance(settings, dict):
        return {}
    layout = settings.get("layout")
    found = layout.get(computer) if isinstance(layout, dict) else None
    return found if isinstance(found, dict) else {}


def screen_name(settings, computer, display, profile_id=None, *, tile=None):
    """Return the saved custom name for `(computer, display)` in a profile, or '' if unnamed."""
    if not isinstance(computer, str) or not computer:
        return ""
    profile = _profile_for(settings, profile_id)
    registers = profile.get("screen_name_registers")
    if not isinstance(registers, dict):
        return ""
    computer_regs = registers.get(computer)
    if not isinstance(computer_regs, dict):
        return ""
    resolved_tile = _tile_for(settings, computer, tile)
    sid = stable_display_id(resolved_tile, display)
    raw_key = "" if display is None else str(display)
    candidates = [sid] if sid == raw_key else [sid, raw_key]
    for key in candidates:
        held = computer_regs.get(key)
        if isinstance(held, dict):
            value = normalise_name(held.get("value"))
            if value is not None:
                return value
    return ""


def screen_label(settings, computer, display, *, tile=None, number=None, profile_id=None):
    """Return the display's custom name if set, else 'Screen N'."""
    custom = screen_name(settings, computer, display, profile_id=profile_id, tile=tile)
    if custom:
        return custom
    if number is None:
        resolved_tile = _tile_for(settings, computer, tile)
        key = "0" if display is None else str(display)
        number = identify_screens.display_numbers(resolved_tile).get(key, 1)
    return tr("Screen {number}").format(number=number)


def display_name_map(settings, tiles=None, profile_id=None):
    """Map `(computer, display)` -> custom name for every named screen in `tiles` (or settings layout)."""
    if not isinstance(settings, dict):
        return {}
    source_tiles = tiles if isinstance(tiles, dict) else (settings.get("layout") or {})
    if not isinstance(source_tiles, dict):
        return {}
    result = {}
    for computer, tile in source_tiles.items():
        if not isinstance(tile, dict):
            continue
        displays = tile.get("displays") or {"0": {}}
        for display in displays:
            name = screen_name(settings, computer, str(display), profile_id=profile_id, tile=tile)
            if name:
                result[(computer, str(display))] = name
    return result
