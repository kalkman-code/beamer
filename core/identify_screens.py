"""Physical screen labels shared by the Crossing map and temporary overlays."""

from core import ways

OVERLAY_SECONDS = 3.0


def display_numbers(tile):
    """Number a machine's displays in the map's top-to-bottom, left-to-right order."""
    if not tile or not tile.get("displays"):
        return {"0": 1}
    return {frame["display"]: index + 1
            for index, frame in enumerate(ways._display_frames(tile))}


def badge_numbers(tile, *, identifying=False):
    """Map badge numbers: hidden on 1-screen computers unless Identify screens is active."""
    numbers = display_numbers(tile)
    if not identifying and len(numbers) <= 1:
        return {}
    return numbers
