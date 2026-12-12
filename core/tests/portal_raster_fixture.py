"""Labelled aperture-image layers and independent screen-space expectations for native tests."""
from types import SimpleNamespace

from core import effects, fx_two_portals


WIDTH, HEIGHT = 160, 96
LABELS = (
    ('red top left', (230, 30, 25), -1, -1),
    ('green top right', (30, 210, 40), 1, -1),
    ('blue bottom left', (25, 40, 225), -1, 1),
    ('yellow bottom right', (230, 210, 25), 1, 1),
)
POSITIONS = {
    'top': (500, 0), 'right': (999, 300), 'bottom': (500, 599), 'left': (0, 300),
    'top_left': (0, 0), 'top_right': (999, 0),
    'bottom_left': (0, 599), 'bottom_right': (999, 599),
}


def glyph_rectangles():
    glyphs = {'T': ('111', '010', '010', '010', '010'),
              'L': ('100', '100', '100', '100', '111'),
              'R': ('110', '101', '110', '101', '101'),
              'B': ('110', '101', '110', '101', '110')}
    for text, x, y in (('TL', 4, 4), ('TR', WIDTH-18, 4),
                       ('BL', 4, HEIGHT-14), ('BR', WIDTH-18, HEIGHT-14)):
        yield x-2, y-2, 18, 14, (0, 0, 0)
        for index, letter in enumerate(text):
            for row, bits in enumerate(glyphs[letter]):
                for column, bit in enumerate(bits):
                    if bit == '1':
                        yield x+index*8+column*2, y+row*2, 2, 2, (255, 255, 255)


def portal_pen(frame, position, departing, platform):
    corner = '_' in position
    edge = position.split('_')[-1] if corner else position
    state = effects.state(1000, 600, platform, 'edge', [fx_two_portals.BLUE],
        point=effects.point(*POSITIONS[position]), edge=edge,
        region=SimpleNamespace(kind='corner' if corner else 'edge', edge=edge),
        since=.15, pressure=.65, portal_frame=frame)
    pen = effects.Pen()
    fx_two_portals._portal(pen, state, departing)
    # The 7px blue rim blended a yellow corner sample to (135, 169, 109) after the image was painted.
    # Keep the real clipped image and cavity, and test their orientation before decorative strokes.
    pen.ops = [op for op in pen.ops if op[0] != 'stroke']
    return pen


def mask_landmarks(pen):
    image, = (op for op in pen.ops if op[0] == 'image')
    xs = [value for segment in image[1] for value in segment[1::2]]
    ys = [value for segment in image[1] for value in segment[2::2]]
    cx, cy = (min(xs)+max(xs))/2, (min(ys)+max(ys))/2
    delta = max(2.5, min(max(xs)-min(xs), max(ys)-min(ys))*.07)
    # The mask is symmetric in screen space. Reading the image basis here would hide its rotation bug.
    return [(name, expected, round(cx+dx*delta), round(cy+dy*delta))
            for name, expected, dx, dy in LABELS]


def nearest_label(rgb):
    return min(LABELS, key=lambda label: sum((a-b)**2 for a,b in zip(rgb, label[1])))[0]
