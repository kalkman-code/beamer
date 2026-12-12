"""Shared coordinate mapping for the Resistance strip's pointer-delta scale."""

from .protocol import DEFAULT_RESISTANCE_PX, MAX_RESISTANCE_PX

MAX_RESISTANCE = MAX_RESISTANCE_PX
TRACK_INSET = 18.0


def resistance_x(width: float, value: float, maximum: int = MAX_RESISTANCE,
                 inset: float = TRACK_INSET) -> float:
    """Map a raw resistance or pressure value onto the strip's shared track."""
    start = min(max(0.0, float(inset)), max(0.0, float(width)) / 2)
    end = max(start, float(width) - start)
    fraction = min(1.0, max(0.0, float(value) / maximum)) if maximum > 0 else 0.0
    return start + (end - start) * fraction


def slider_fraction(value):
    """Put the default in the middle while keeping the whole saved range available."""
    value = max(0, min(MAX_RESISTANCE, value))
    if value <= DEFAULT_RESISTANCE_PX:
        return value / (2 * DEFAULT_RESISTANCE_PX)
    return 0.5 + (value - DEFAULT_RESISTANCE_PX) / (2 * (MAX_RESISTANCE - DEFAULT_RESISTANCE_PX))


def slider_value(fraction):
    fraction = max(0.0, min(1.0, fraction))
    if fraction <= 0.5:
        return round(2 * fraction * DEFAULT_RESISTANCE_PX)
    return round(DEFAULT_RESISTANCE_PX + (2 * fraction - 1) * (MAX_RESISTANCE - DEFAULT_RESISTANCE_PX))
