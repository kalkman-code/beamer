"""Resolution and map geometry for one screen, independent of native pointer coordinates."""

import copy

MAP_FRAMES = "display_map_frames"
MAX_PIXELS = 32768
MIN_CUSTOM_PIXELS = 320
MAX_CUSTOM_PIXELS = 16384
MAX_DETECTED_RATIO = 4


def valid_pixels(pixels):
    return (isinstance(pixels, (list, tuple)) and len(pixels) == 2
            and all(type(value) is int and 1 <= value <= MAX_PIXELS for value in pixels))


def custom_limits(detected_pixels=None):
    """Allowed (min_w, max_w, min_h, max_h) for a manually entered resolution."""
    if valid_pixels(detected_pixels):
        max_w = min(MAX_CUSTOM_PIXELS, max(MIN_CUSTOM_PIXELS, detected_pixels[0] * MAX_DETECTED_RATIO))
        max_h = min(MAX_CUSTOM_PIXELS, max(MIN_CUSTOM_PIXELS, detected_pixels[1] * MAX_DETECTED_RATIO))
    else:
        max_w = MAX_CUSTOM_PIXELS
        max_h = MAX_CUSTOM_PIXELS
    return MIN_CUSTOM_PIXELS, max_w, MIN_CUSTOM_PIXELS, max_h


def validate_custom_pixels(pixels, detected_pixels=None):
    """Return '' when a typed custom resolution is in range, else a reason key."""
    if not (isinstance(pixels, (list, tuple)) and len(pixels) == 2
            and all(type(value) is int and value > 0 for value in pixels)):
        return "invalid_resolution"
    if valid_pixels(detected_pixels) and tuple(pixels) == tuple(detected_pixels):
        return ""
    width, height = pixels
    if not (MIN_CUSTOM_PIXELS <= width <= MAX_CUSTOM_PIXELS
            and MIN_CUSTOM_PIXELS <= height <= MAX_CUSTOM_PIXELS):
        return "resolution_range"
    if valid_pixels(detected_pixels):
        if (width > detected_pixels[0] * MAX_DETECTED_RATIO
                or height > detected_pixels[1] * MAX_DETECTED_RATIO):
            return "resolution_too_large"
    return ""


def feedback_message(reason, detected_pixels=None):
    """Plain inline guidance for a refused resolution change."""
    from core.i18n import tr

    if reason == "invalid_resolution":
        return tr("Enter a width and height in pixels.")
    if reason == "resolution_range":
        return tr("Enter a width and height between {minimum} and {maximum} px.").format(
            minimum=MIN_CUSTOM_PIXELS, maximum=MAX_CUSTOM_PIXELS)
    if reason == "resolution_too_large":
        if valid_pixels(detected_pixels):
            _min_w, max_w, _min_h, max_h = custom_limits(detected_pixels)
            return tr("That size is too large for this screen. Use up to {width} × {height} px, or click Auto.").format(
                width=max_w, height=max_h)
        return tr("Enter a width and height between {minimum} and {maximum} px.").format(
            minimum=MIN_CUSTOM_PIXELS, maximum=MAX_CUSTOM_PIXELS)
    return tr("That size cannot fit between the neighbouring screens. Move a screen aside on the map first.")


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


def scaled_dimensions(tile, frame, display, pixels, *, desk_scale=None):
    """Map-unit (width, height, scale) for `pixels` on `display`."""
    key = display or "0"
    reference = tile.get(MAP_FRAMES, {}).get(key)
    if reference is not None:
        scale = reference["scale"] * tile["w"]
    elif desk_scale is not None:
        scale = desk_scale
    else:
        old_width, old_height = detected(tile, display) or (1600, 1000)
        scale = min(frame["w"] / old_width, frame["h"] / old_height)
    width, height = (max(1, value * scale) for value in pixels)
    return width, height, scale


def candidate_positions(frame, width, height, anchored, others, linked, *, single_display):
    """Candidate (x, y) map positions for a resized screen, starting with the anchored default."""
    x0 = frame["x"] + frame["w"] - width if "right" in anchored else frame["x"]
    y0 = frame["y"] + frame["h"] - height if "bottom" in anchored else frame["y"]
    if single_display:
        w, h = round(width), round(height)
        norm = lambda cx, cy: (round(cx), round(cy))
    else:
        w, h = width, height
        norm = lambda cx, cy: (round(cx, 4), round(cy, 4))

    default = (x0, y0)
    seen = {norm(x0, y0)}
    extra = []

    def add(cx, cy):
        key = norm(cx, cy)
        if key not in seen:
            seen.add(key)
            extra.append((cx, cy))

    def along_positions(other, along, length, size):
        values = [
            frame[along],
            frame[along] + frame[length] - size,
            frame[along] + (frame[length] - size) / 2,
            other[along],
            other[along] + other[length] - size,
            other[along] + (other[length] - size) / 2,
        ]
        for index in range(3):
            low = other[along] + index * other[length] / 3
            high = other[along] + (index + 1) * other[length] / 3
            values.extend((low, high - size, (low + high - size) / 2))
        for blocker in others:
            for gap in (0, 2):
                values.append(blocker[along] - size - gap)
                values.append(blocker[along] + blocker[length] + gap)
        return values

    touching = [(other, relation) for other, relation in zip(others, linked) if relation]
    for other, relation in touching:
        if relation[0] == "corner":
            vertical, horizontal = relation[1].split("_")
            cx = other["x"] + other["w"] if horizontal == "left" else other["x"] - w
            cy = other["y"] + other["h"] if vertical == "top" else other["y"] - h
            add(cx, cy)
            continue
        side = relation[0]
        if side in ("left", "right"):
            cx = other["x"] + other["w"] if side == "left" else other["x"] - w
            for cy in along_positions(other, "y", "h", h):
                add(cx, cy)
        else:
            cy = other["y"] + other["h"] if side == "top" else other["y"] - h
            for cx in along_positions(other, "x", "w", w):
                add(cx, cy)

    if not touching:
        for blocker in others:
            for gap in (0, 2):
                add(blocker["x"] - w - gap, y0)
                add(blocker["x"] + blocker["w"] + gap, y0)
                add(x0, blocker["y"] - h - gap)
                add(x0, blocker["y"] + blocker["h"] + gap)

    extra.sort(key=lambda pos: (abs(pos[0] - x0) + abs(pos[1] - y0), abs(pos[0] - x0), abs(pos[1] - y0)))
    return [default, *extra]


def resized(tile, frame, display, pixels, anchored, *, auto, desk_scale=None, position=None):
    """Size the selected frame around its touching edges, or at an explicit (x, y) map position."""
    key = display or "0"
    edited = copy.deepcopy(tile)
    picture = edited.setdefault(MAP_FRAMES, {})
    width, height, scale = scaled_dimensions(tile, frame, display, pixels, desk_scale=desk_scale)
    if position is not None:
        x, y = position
    else:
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
