"""Display identities shared by the Crossing map and temporary screen badges."""

DURATION_MS = 3000


def label(display):
    key = str(display)
    return str(int(key) + 1) if key.isascii() and key.isdecimal() else key


def screens(display_map):
    return [(key, label(key), rect) for key, rect in display_map.items()]


def badge(rect):
    size = min(160, rect.width, rect.height)
    return (round(rect.x + (rect.width - size) / 2),
            round(rect.y + (rect.height - size) / 2), size, size)
