"""Resolution and map geometry for one screen, independent of native pointer coordinates."""

import copy

MAP_FRAMES = "display_map_frames"
MAX_PIXELS = 32768


def valid_pixels(pixels):
    return (isinstance(pixels, (list, tuple)) and len(pixels) == 2
            and all(type(value) is int and 1 <= value <= MAX_PIXELS for value in pixels))


def detected(tile, display):
    screen = tile.get("displays", {}).get(display, {})
    for pair in ((screen.get("pixel_w"), screen.get("pixel_h")), (screen.get("w"), screen.get("h"))):
        if valid_pixels(pair):
            return pair
    return None


def saved_resolution(tile, display):
    entry = tile.get(MAP_FRAMES, {}).get(display or "0", {})
    return tuple(entry["pixels"]) if entry and not entry["auto"] else None


def valid_frames(picture, displays=None):
    if not isinstance(picture, dict) or len(picture) > 16:
        return False
    if displays is not None and not set(picture) <= (set(displays) or {"0"}):
        return False
    for key, rect in picture.items():
        if (not isinstance(key, str) or not key.isascii() or not 1 <= len(key) <= 64
                or not isinstance(rect, dict) or set(rect) != {"x", "y", "w", "h", "scale", "auto", "pixels"}
                or type(rect.get("auto")) is not bool
                or not valid_pixels(rect.get("pixels"))
                or any(type(rect.get(axis)) not in (float, int) or not -4000 <= rect[axis] <= 4000
                       for axis in ("x", "y", "w", "h", "scale"))
                or min(rect["w"], rect["h"], rect["scale"]) <= 0):
            return False
    return True


def pixel_scale(tile, frames):
    for frame in frames:
        held = tile.get(MAP_FRAMES, {}).get(frame["display"] or "0")
        if held is not None:
            return held["scale"] * tile["w"]
        pixels = detected(tile, frame["display"])
        if pixels is not None:
            return min(frame["w"] / pixels[0], frame["h"] / pixels[1])
    return None


def resized(tile, frame, display, pixels, anchored, *, auto, desk_scale=None):

    """Size the selected frame around its touching edges. The other frames keep their positions."""
    key = display or "0"
    edited = copy.deepcopy(tile)
    picture = edited.setdefault(MAP_FRAMES, {})
    reference = picture.get(key)
    if reference is not None:
        scale = reference["scale"] * tile["w"]
    elif desk_scale is not None:
        scale = desk_scale
    else:
        old_width, old_height = detected(tile, display) or (1600, 1000)
        scale = min(frame["w"] / old_width, frame["h"] / old_height)
    width, height = (max(1, value * scale) for value in pixels)
    x = frame["x"] + frame["w"] - width if "right" in anchored else frame["x"]
    y = frame["y"] + frame["h"] - height if "bottom" in anchored else frame["y"]
    if len(tile.get("displays", {})) <= 1:
        edited.update(x=round(x), y=round(y), w=round(width), h=round(height))
        view = dict(x=0, y=0, w=1, h=1)
    else:
        offset = tile.get("display_offsets", {}).get(key, {})
        view = dict(x=(x - tile["x"] - offset.get("x", 0)) / tile["w"],
                    y=(y - tile["y"] - offset.get("y", 0)) / tile["h"],
                    w=width / tile["w"], h=height / tile["h"])
    picture[key] = dict(view, pixels=list(pixels), auto=auto, scale=scale / edited["w"])
    return edited


def overlaps_increased(before, after, other):
    def extent(a, b, axis, length):
        return max(0, min(a[axis] + a[length], b[axis] + b[length]) - max(a[axis], b[axis]))

    # Measure both directions to also reject an overlap changing from a thin vertical strip to
    # a thin horizontal strip of the same area.
    old_x, old_y = (extent(before, other, axis, length) for axis, length in (("x", "w"), ("y", "h")))
    new_x, new_y = (extent(after, other, axis, length) for axis, length in (("x", "w"), ("y", "h")))
    return (new_x > 1e-6 and new_y > 1e-6
            and (new_x > old_x + 1e-6 or new_y > old_y + 1e-6))
