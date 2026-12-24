"""Local push-distance overrides keyed by the two displays at a crossing."""

import json

from core import protocol, ways
from core.i18n import tr

KEY = "crossing_resistance"
LIMIT = 256


def pair(source, peer, target):
    # Treat both directions across an own-screen seam as one crossing.
    return json.dumps(sorted(((str(source or "0"), ""), (str(target or "0"), peer or "")),
                             key=lambda endpoint: (endpoint[1], endpoint[0])),
                      separators=(",", ":"))


def _valid_distance(value):
    return type(value) is int and 0 <= value <= protocol.MAX_RESISTANCE_PX


def normalise(value):
    value = value if isinstance(value, dict) else {}
    distances = value.get("distances")
    distances = distances if isinstance(distances, dict) else {}
    return {"same": value.get("same") is not False,
            "distances": {key: distance for key, distance in list(distances.items())[:LIMIT]
                          if isinstance(key, str) and len(key) <= 1024 and _valid_distance(distance)}}


def distance(value, source, peer, target, default):
    if not value or value.get("same") is not False:
        return default
    return value.get("distances", {}).get(pair(source, peer, target), default)


OWN_SCREENS = "own_screens_resistance"


def own_screens_enabled(settings):
    if isinstance(settings, dict):
        return settings.get(OWN_SCREENS) is True
    return getattr(settings, OWN_SCREENS, False) is True


def own_screen_distance(value, source, target, default, *, enabled):
    if not enabled:
        return 0
    return distance(value, source, "", target, default)


def editable(key, settings):
    return own_screens_enabled(settings) or any(peer for _display, peer in json.loads(key))


def map_selection(selection, segments, settings):
    visible = {key for key, _start, _end in segments}
    available = {key for key in visible if editable(key, settings)}
    selected = selection & available
    if selected:
        return selected, tr("Selected crossings") if len(selected) > 1 else tr("Selected crossing")
    if visible and (not available or selection & visible):
        return selected, tr("Local resistance is off. Open {page} to change it.").format(page=tr("Advanced edges"))
    return selected, tr("Click a crossing. Shift-click to select more.")


def seams(layout, own, excluded=()):
    """Yield each visible local crossing once, with its source side and span."""
    if own not in layout or own in excluded:
        return
    sources = ways._display_frames(layout[own])
    for peer, tile in layout.items():
        if peer in excluded:
            continue
        for index, source in enumerate(sources):
            targets = sources[index + 1:] if peer == own else ways._display_frames(tile)
            for target in targets:
                contact = ways._rect_contact(source, target, ways.DISPLAY_CONTACT_TOLERANCE)
                if contact is not None and contact[0] in ways.EDGES:
                    yield pair(source["display"], "" if peer == own else peer, target["display"]), source, contact


def monitor_id(display_map, rect, fallback):
    for key, candidate in display_map.items():
        if (candidate.x, candidate.y, candidate.width, candidate.height) == (
                rect.x, rect.y, rect.width, rect.height):
            return key
    return fallback


def segments(layout, own, excluded=()):
    for key, screen, (side, start, end) in seams(layout, own, excluded):
        x, y, w, h = (screen[axis] for axis in ("x", "y", "w", "h"))
        if side in ("left", "right"):
            yield key, (x if side == "left" else x + w, start), (x if side == "left" else x + w, end)
        else:
            yield key, (start, y if side == "top" else y + h), (end, y if side == "top" else y + h)


def hit(segments, point, tolerance=8):
    x, y = point
    candidates = []
    for key, (x1, y1), (x2, y2) in segments:
        if x1 - tolerance <= x <= x2 + tolerance and y1 - tolerance <= y <= y2 + tolerance:
            candidates.append((abs(x - x1) if x1 == x2 else abs(y - y1), key))
    return min(candidates)[1] if candidates else None
