"""Presentation geometry for the edge editor; native hit tests use these same rectangles."""

import math


def _size(metadata):
    # Saved w/h are logical display rectangles; width_px/height_px are a native pair.
    for keys in (('width_px', 'height_px'), ('w', 'h')):
        pair = tuple(metadata.get(key) for key in keys)
        if all(type(value) in (int, float) and math.isfinite(value) and value > 0
               for value in pair):
            return pair
    return None


def layout(tiles, local, width, *, compact=False, minimum_caption_width=0):
    screens = []
    for computer, tile in sorted(tiles.items(), key=lambda item: (item[0] != local, item[0])):
        displays = tile.get('displays') or {'0': {}}
        numbers = tile.get('display_numbers') or {}
        order = sorted(displays, key=lambda key: (displays[key].get('y', 0), displays[key].get('x', 0), key))
        if set(numbers) == set(displays):
            order = sorted(displays, key=numbers.get)
        for display in order:
            metadata = displays[display]
            screens.append((computer, str(display), _size(metadata)))
    if not screens:
        return []
    # Unknown peers have no relative size. Use the first reported screen in stable Identify
    # order, rather than imposing 1920px on a layout whose reported units may be much smaller.
    fallback = next((size for _, _, size in screens if size is not None), (1920, 1080))
    screens = [(computer, display, *(size or fallback)) for computer, display, size in screens]
    available = max(1, width - 32)
    widest = max(row[2] for row in screens)
    if compact:
        # Captions can use their whole cell when the shared display scale leaves a narrow tile.
        stride = max(150, minimum_caption_width + 24)
    else:
        stride = 180
    count = len(screens)
    columns = min(count, max(1, int((available + 24) // stride)))
    if compact:
        # Use the available columns without leaving a full-height single-display stack.
        columns = math.ceil(count / math.ceil(count / columns))
    else:
        while columns > 1 and count % columns:
            columns -= 1
    cell = (available - 24 * (columns - 1)) / columns
    max_height = max(row[3] for row in screens)
    scale = min(cell / widest, 176 / max_height)
    tallest = max_height * scale
    frames = []
    for index, (computer, display, w, h) in enumerate(screens):
        row, column = divmod(index, columns)
        w, h = w * scale, h * scale
        row_size = min(columns, count - row * columns)
        offset = (columns - row_size) * (cell + 24) / 2
        frames.append((computer, display,
                       (16 + offset + column * (cell + 24) + (cell - w) / 2,
                        16 + row * (tallest + 64) + (tallest - h) / 2, w, h)))
    return frames
