"""Popup height in the toolkit's logical pixels or points, never physical pixels."""

import math


def popup_height(item_heights, available_height, chrome_height):
    """Use the full list height until the current screen's work area is exhausted."""
    return min(math.ceil(sum(item_heights) + chrome_height),
               max(0, math.floor(available_height)))
