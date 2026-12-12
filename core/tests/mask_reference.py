"""A masked recording spelled out as the plain fills it stands for: each masked rect op becomes one
fill per mask cell (per pair of cells for two masks), at the op's alpha times the cells'. The native
replay tests draw both and compare pixels."""

import copy

from core import custom_colours, effects


def _cells(mask, lo, hi, level):
    """(start, end, value) along the mask's axis, from `lo` to `hi`, end cells extended."""
    x0, y0, x1, y1 = mask.geometry
    a, b = (x0, x1) if level else (y0, y1)
    points = [a + edge * (b - a) for edge in mask.edges]
    values = list(mask.values)
    if b < a:
        points.reverse()
        values.reverse()
    points[0], points[-1] = min(points[0], lo), max(points[-1], hi)
    out = []
    for k, value in enumerate(values):
        start, end = max(points[k], lo), min(points[k + 1], hi)
        if end > start:
            out.append((start, end, value))
    return out


def lighter(pens):
    """`pens` with every op added ("lighter"): abutting antialiased fills then sum exactly, so a
    pixel test can compare them with a mask without source-over's seams between them."""
    out = []
    for pen in pens:
        added = copy.copy(pen)
        added.ops = [op[:4] + ("lighter",) + op[5:] for op in pen.ops]
        out.append(added)
    return out


def expand(pens):
    out = []
    for pen in pens:
        plain = copy.copy(pen)
        plain.ops = []
        for op in pen.ops:
            if op[0] != "masked":
                plain.ops.append(op)
                continue
            xs = [segment[1] for segment in op[1] if segment[0] in "ML"]
            ys = [segment[2] for segment in op[1] if segment[0] in "ML"]
            left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
            pieces = [(left, top, right, bottom, op[3])]
            for mask in op[6]:
                x0, y0, x1, y1 = mask.geometry
                level = y0 == y1
                cut = []
                for l, t, r, b, alpha in pieces:
                    for start, end, value in _cells(mask, l if level else t, r if level else b, level):
                        cut.append((start, t, end, b, alpha * value) if level else (l, start, r, end, alpha * value))
                pieces = cut
            for l, t, r, b, alpha in pieces:
                if alpha > 0.0:
                    path = [("M", l, t), ("L", r, t), ("L", r, b), ("L", l, b), ("Z",), ("M", l, t)]
                    plain.ops.append(("fill", path, op[2], alpha, op[4], op[5]))
        out.append(plain)
    return out


def classic_scenes():
    """Recordings that use every masked shape: lit and stepped, level and upright, both appearances."""
    custom = custom_colours.Palette(["#58c8f0", "#e8d24a", "#f05e8a"], 45)
    scenes = []
    for style in ("glow", "beam"):
        for where in ("edge", "corner"):
            for dark in (True, False):
                for palette in (custom, ["#58c8f0", "#a673ec", "#f05e8a"]):
                    scene = effects.preview_scene(effects.preview_effect(style), 1.2, where, palette, dark=dark)
                    if any(op[0] == "masked" for pen in scene["pens"] for op in pen.ops):
                        scenes.append(((style, where, dark, palette is custom), scene["pens"]))
    return scenes
