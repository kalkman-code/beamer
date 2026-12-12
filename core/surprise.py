"""Runtime choices for crossings with Surprise me enabled."""

import random

from . import effects

ALL_STYLES = tuple(dict.fromkeys((*effects.CLASSIC, *effects.EFFECT_IDS)))
MIN_SIZE, MAX_SIZE = 0.035, 0.055
MIN_PACE, MAX_PACE = 0.7, 1.5


def roll(settings, palette, *, rng=None, previous_style=None):
    """Pick the enabled crossing properties, leaving every other setting to its normal value.

    `palette` is the colour sequence already resolved for the active design. Size and pace stay
    inside the authored range, away from the ends of their sliders where effects can overwhelm or
    disappear. The caller supplies the previous style so each desktop keeps its own run history.
    """
    chooser = random if rng is None else rng
    result = {}
    if settings.get("surprise_style"):
        if settings.get("surprise_style_pool", "all") == "selected":
            selected = settings.get("surprise_styles", ())
            pool = tuple(style for style in ALL_STYLES if style in selected)
        else:
            pool = ALL_STYLES
        if previous_style in pool and len(pool) > 1:
            pool = tuple(style for style in pool if style != previous_style)
        if pool:
            result["glow_style"] = chooser.choice(pool)
    if settings.get("surprise_colour"):
        colours = tuple(colour for colour in palette if isinstance(colour, str) and colour.startswith("#"))
        if colours:
            result["palette"] = (chooser.choice(colours),)
    if settings.get("surprise_size"):
        fraction = chooser.uniform(MIN_SIZE, MAX_SIZE)
        result.update(effect_size_fraction=fraction, effect_size=effects.size_preset(fraction))
    if settings.get("surprise_length"):
        pace = chooser.uniform(MIN_PACE, MAX_PACE)
        result.update(effect_pace=pace, effect_length=effects.length_preset(pace))
    return result
