"""Bounded serialisation and colour maths for custom Design colours."""

import colorsys
import math
import re


_VALUE = re.compile(r"custom:(0|[1-9][0-9]{0,2}):((?:#[0-9a-fA-F]{6})(?:,#[0-9a-fA-F]{6}){0,7})\Z")
_HEX = re.compile(r"#?([0-9a-fA-F]{6})\Z")
_MAX_STOPS = 8


class Palette(list):
    """List-compatible custom stops carrying their gradient angle through the core render path."""

    def __init__(self, stops, angle):
        super().__init__(stops)
        self.angle = angle


def _colour(value):
    if not isinstance(value, str):
        raise ValueError("colour stops must be hexadecimal strings")
    match = _HEX.fullmatch(value)
    if not match:
        raise ValueError("colour stops must be six-digit hexadecimal colours")
    return "#" + match.group(1).lower()


def make(stops, angle=0):
    """Return a canonical `custom:<angle>:<stops>` value."""
    if isinstance(angle, bool) or not isinstance(angle, int) or not 0 <= angle <= 359:
        raise ValueError("angle must be an integer from 0 to 359")
    if isinstance(stops, (str, bytes)):
        raise ValueError("stops must be a sequence of one to eight colours")
    try:
        values = [_colour(stop) for stop in stops]
    except TypeError as error:
        raise ValueError("stops must be a sequence of one to eight colours") from error
    if not 1 <= len(values) <= _MAX_STOPS:
        raise ValueError("custom colours support one to eight stops")
    return f"custom:{angle}:" + ",".join(values)


def input_colour(value):
    """Accept editor RGB bytes or hex without widening the saved/wire grammar."""
    value = str(value).strip()
    if "," not in value:
        return _colour(value)
    parts = value.split(",")
    if len(parts) != 3 or any(not re.fullmatch(r"[0-9]{1,3}", part.strip()) for part in parts):
        raise ValueError("RGB needs three whole bytes")
    channels = tuple(int(part) for part in parts)
    if any(channel > 255 for channel in channels):
        raise ValueError("RGB channels must be from 0 to 255")
    return "#%02x%02x%02x" % channels


def parse(value):
    """Return normalised stops and angle for a valid custom value, otherwise None."""
    if not isinstance(value, str):
        return None
    match = _VALUE.fullmatch(value)
    if not match:
        return None
    angle = int(match.group(1))
    if angle > 359:
        return None
    return {"stops": [colour.lower() for colour in match.group(2).split(",")], "angle": angle}


def valid(value):
    return parse(value) is not None


def palette(value):
    parsed = parse(value)
    return Palette(parsed["stops"], parsed["angle"]) if parsed is not None else None


def endpoints(width, height, angle):
    """Return a centred linear-gradient line; angles use screen coordinates."""
    if (isinstance(angle, bool) or not isinstance(angle, int) or not 0 <= angle <= 359
            or isinstance(width, bool) or isinstance(height, bool)
            or not isinstance(width, (int, float)) or not isinstance(height, (int, float))
            or not math.isfinite(width) or not math.isfinite(height) or width <= 0 or height <= 0):
        raise ValueError("gradient bounds must be positive and angle an integer from 0 to 359")
    radians = math.radians(angle)
    dx, dy = math.cos(radians), math.sin(radians)
    if abs(dx) < 1e-12:
        dx = 0.0
    if abs(dy) < 1e-12:
        dy = 0.0
    half_length = (width * abs(dx) + height * abs(dy)) / 2
    cx, cy = width / 2, height / 2
    return (cx - dx * half_length, cy - dy * half_length,
            cx + dx * half_length, cy + dy * half_length)


def _rgb(colour):
    value = _colour(colour)
    return tuple(int(value[index:index + 2], 16) / 255 for index in (1, 3, 5))


def _luminance(rgb):
    linear = [channel / 12.92 if channel <= .04045 else ((channel + .055) / 1.055) ** 2.4
              for channel in rgb]
    return sum(channel * weight for channel, weight in zip(linear, (.2126, .7152, .0722)))


def _contrast(first, second):
    low, high = sorted((_luminance(first), _luminance(second)))
    return (high + .05) / (low + .05)


def foreground(colour):
    """Choose black or white text with at least 4.5:1 contrast."""
    rgb = _rgb(colour)
    return "#000000" if _contrast(rgb, (0, 0, 0)) >= _contrast(rgb, (1, 1, 1)) else "#ffffff"


def accent(colour, dark):
    """Keep the chosen hue while meeting 3:1 against the Design well background."""
    rgb = _rgb(colour)
    background = _rgb("#1f201c" if dark else "#e5e4dc")
    h, lightness, saturation = colorsys.rgb_to_hls(*rgb)

    def encoded(level):
        converted = colorsys.hls_to_rgb(h, level, saturation)
        return "#%02x%02x%02x" % tuple(round(channel * 255) for channel in converted)

    candidates = [encoded(step / 1024) for step in range(1025)]
    passing = [candidate for candidate in candidates
               if _contrast(_rgb(candidate), background) >= 3.0]
    if _contrast(rgb, background) >= 3.0:
        return _colour(colour)
    return min(passing, key=lambda candidate: abs(colorsys.rgb_to_hls(*_rgb(candidate))[1] - lightness))
