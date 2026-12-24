"""Bounded OS measurements, explicit map sizing and logical-units-per-mm matching."""

import copy
import math
from dataclasses import dataclass

from core.return_edge import Rect

CAPABILITY = "physical_display_v1"
DEFAULT_DENSITY = 96 / 25.4


def millimetres(width, height):
    if any(type(value) not in (int, float) or not math.isfinite(value) or not 50 <= value <= 5000
           for value in (width, height)):
        return None
    return round(width), round(height)


@dataclass(frozen=True)
class MeasuredRect(Rect):
    mm_width: int = 0
    mm_height: int = 0
    pixel_width: int = 0
    pixel_height: int = 0
    stable_id: str = ""


def valid_stable_id(value):
    return isinstance(value, str) and value.isascii() and 1 <= len(value) <= 128


def measured_map(rectangles, sizes, pixels=None, stable_ids=None):
    from core.screen_sizes import valid_pixels

    result = dict(rectangles)
    for key, rect in rectangles.items():
        size = sizes.get(key)
        pair = millimetres(*size) if isinstance(size, (tuple, list)) and len(size) == 2 else None
        resolution = (pixels or {}).get(key)
        resolution = resolution if valid_pixels(resolution) else None
        stable = (stable_ids or {}).get(key)
        stable = stable if valid_stable_id(stable) else ""
        if pair is not None or resolution is not None or stable:
            result[key] = MeasuredRect(rect.x, rect.y, rect.width, rect.height,
                                       *(pair or (0, 0)), *(resolution or (0, 0)), stable)
    return result


def density(screen):
    if not isinstance(screen, dict):
        return None
    size = millimetres(screen.get("mm_w"), screen.get("mm_h"))
    if size is None or any(type(screen.get(key)) is not int or screen[key] <= 0 for key in ("w", "h")):
        return None
    return screen["w"] / size[0], screen["h"] / size[1]


def display_at(screens, point):
    x, y = point
    return next((key for key, rect in screens.items()
                 if (rect.x if isinstance(rect, Rect) else rect["x"]) <= x
                 < (rect.x + rect.width if isinstance(rect, Rect) else rect["x"] + rect["w"])
                 and (rect.y if isinstance(rect, Rect) else rect["y"]) <= y
                 < (rect.y + rect.height if isinstance(rect, Rect) else rect["y"] + rect["h"])), None)


def valid_picture(picture, screens=None):
    return (isinstance(picture, dict) and 1 <= len(picture) <= 16
            and (screens is None or isinstance(screens, dict) and set(picture) == set(screens))
            and all(isinstance(key, str) and key.isascii() and 1 <= len(key) <= 64
                    and isinstance(rect, dict) and set(rect) == {"x", "y", "w", "h"}
                    and all(type(rect.get(axis)) is int and abs(rect[axis]) <= 160000 for axis in ("x", "y"))
                    and all(type(rect.get(axis)) is int and 1 <= rect[axis] <= 5000 for axis in ("w", "h"))
                    for key, rect in picture.items()))


def _physical_picture(screens):
    """Keep OS edge alignments while giving each display its own measured dimensions."""
    ordered = sorted(screens, key=lambda key: (screens[key]["y"], screens[key]["x"], key))
    result = {}

    def distance(first, second):
        dx = max(first["x"]-second["x"]-second["w"], second["x"]-first["x"]-first["w"], 0)
        dy = max(first["y"]-second["y"]-second["h"], second["y"]-first["y"]-first["h"], 0)
        return dx*dx + dy*dy

    def aligned(source, target, placed, axis, length, size):
        if target[axis] == source[axis]:
            return placed[axis]
        if target[axis]+target[length] == source[axis]+source[length]:
            return placed[axis]+placed[length]-size
        if 2*target[axis]+target[length] == 2*source[axis]+source[length]:
            return placed[axis]+(placed[length]-size)/2
        return placed[axis]+(target[axis]-source[axis])*placed[length]/source[length]

    for key in ordered:
        target = screens[key]
        width, height = target["mm_w"], target["mm_h"]
        if not result:
            result[key] = dict(x=0, y=0, w=width, h=height)
            continue
        previous = min(result, key=lambda peer: (distance(screens[peer], target), ordered.index(peer)))
        source, placed = screens[previous], result[previous]
        x = aligned(source, target, placed, "x", "w", width)
        y = aligned(source, target, placed, "y", "h", height)
        if target["x"] >= source["x"]+source["w"]:
            x = placed["x"]+placed["w"]+(target["x"]-source["x"]-source["w"])*placed["w"]/source["w"]
        elif target["x"]+target["w"] <= source["x"]:
            x = placed["x"]-width-(source["x"]-target["x"]-target["w"])*placed["w"]/source["w"]
        elif target["y"] >= source["y"]+source["h"]:
            y = placed["y"]+placed["h"]+(target["y"]-source["y"]-source["h"])*placed["h"]/source["h"]
        elif target["y"]+target["h"] <= source["y"]:
            y = placed["y"]-height-(source["y"]-target["y"]-target["h"])*placed["h"]/source["h"]
        result[key] = dict(x=round(x), y=round(y), w=width, h=height)
    return result


def _by_resolution(layout):
    from core.screen_sizes import valid_pixels

    known = {machine: [density(screen)[0] for screen in tile.get("displays", {}).values() if density(screen)]
             for machine, tile in layout.items()}
    everywhere = sorted(value for found in known.values() for value in found)
    filled = {}
    for machine, tile in layout.items():
        local = sorted(known[machine]) or everywhere
        units = local[len(local) // 2] if local else DEFAULT_DENSITY
        filled[machine] = {}
        for key, screen in tile.get("displays", {}).items():
            if density(screen) is None and all(type(screen.get(axis)) is int and screen[axis] > 0 for axis in "wh"):
                pixels = screen.get("pixel_w"), screen.get("pixel_h")
                shape = pixels if valid_pixels(pixels) else (screen["w"], screen["h"])
                width = max(50, screen["w"] / units, 50 * shape[0] / shape[1])
                width = min(5000, width, 5000 * shape[0] / shape[1])
                screen = {**screen, "mm_w": round(width), "mm_h": round(width * shape[1] / shape[0])}
            filled[machine][key] = screen
    return filled


def size_report(layout, *, by_resolution=True):
    guessed = [[machine, key] for machine, tile in layout.items()
               for key, screen in tile.get("displays", {}).items() if density(screen) is None]
    left = () if by_resolution else {machine for machine, _key in guessed}
    return {"by_resolution": guessed if by_resolution else [],
            "not_sized": [[machine, ""] for machine, tile in layout.items()
                          if not tile.get("displays") or machine in left]}


def match_message(outcome, label):
    from core.i18n import tr, trc

    if not outcome["accepted"]:
        return tr("Matching sizes would change the arrangement. Resize screens by hand.")
    said = [tr("Screen sizes matched.") if outcome.get("changed", True) else tr("Screen sizes already match.")]
    for key, text in (("by_resolution", tr("{screens}: size worked out from the resolution.")),
                      ("not_sized", tr("No screen size from {screens}. Resize by hand."))):
        named = [label(machine, display) for machine, display in outcome.get("sizes", {}).get(key, ())]
        if named:
            said.append(text.format(screens=trc("list", "; ").join(named)))
    return " ".join(said)


def match_real_sizes(layout, anchor=None, *, by_resolution=True):
    from core import screen_sizes, ways

    result, bounds, unknown = copy.deepcopy(layout), {}, []
    filled = (_by_resolution(layout) if by_resolution
              else {machine: tile.get("displays", {}) for machine, tile in layout.items()})
    for machine in layout:
        screens = filled[machine]
        if not screens or any(density(rect) is None for rect in screens.values()):
            unknown.append(machine)
            continue
        picture = _physical_picture(screens)
        if not valid_picture(picture, screens):
            unknown.append(machine)
            continue
        result[machine]["display_picture"] = picture
        result[machine].pop(screen_sizes.MAP_FRAMES, None)
        left = min(rect["x"] for rect in picture.values())
        top = min(rect["y"] for rect in picture.values())
        right = max(rect["x"]+rect["w"] for rect in picture.values())
        bottom = max(rect["y"]+rect["h"] for rect in picture.values())
        bounds[machine] = (right - left, bottom - top)
    if not bounds:
        return result, unknown
    factor = min(1 / 3, ways.RESIZE_MAX / max(max(size) for size in bounds.values()))
    for machine, (width, height) in bounds.items():
        tile = result[machine]
        new_width, new_height = max(1, round(width * factor)), max(1, round(height * factor))
        tile["w"], tile["h"] = new_width, new_height
    return result, unknown
