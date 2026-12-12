"""Glow and Beam's walls as masked fills compose, point for point, to the layered slices they
replaced: ten (Glow) or three (Beam) layers of shrinking depth, a custom palette's lit along the
wall in one-point slices. Pure recording maths; the native replays have their own pixel tests."""

import math
import unittest

from core import custom_colours, design_policy, effects

GLOW = tuple(((k + 1) / 10, 0.1) for k in range(10))
BEAM = ((0.05, 0.75), (0.16, 0.3), (0.45, 0.12))


def along(gradient, x, y):
    """The colour stop alpha of a linear Gradient at (x, y), extended past its ends."""
    x0, y0, x1, y1 = gradient.geometry
    dx, dy = x1 - x0, y1 - y0
    t = ((x - x0) * dx + (y - y0) * dy) / (dx * dx + dy * dy)
    stops = sorted(gradient.stops, key=lambda stop: stop[0])
    if t <= stops[0][0]:
        return stops[0][1][3]
    for (o0, c0), (o1, c1) in zip(stops, stops[1:]):
        if t <= o1:
            return c0[3] + (c1[3] - c0[3]) * (0.0 if o1 <= o0 else (t - o0) / (o1 - o0))
    return stops[-1][1][3]


def mask_at(mask, x, y):
    x0, y0, x1, y1 = mask.geometry
    dx, dy = x1 - x0, y1 - y0
    t = ((x - x0) * dx + (y - y0) * dy) / (dx * dx + dy * dy)
    for k, value in enumerate(mask.values):
        if t < mask.edges[k + 1] or k == len(mask.values) - 1:
            return value
    return mask.values[-1]


def inside(path, x, y):
    xs = [segment[1] for segment in path if segment[0] in "ML"]
    ys = [segment[2] for segment in path if segment[0] in "ML"]
    return min(xs) <= x <= max(xs) and min(ys) <= y <= max(ys)


def compose(alphas, lighter):
    if lighter:
        return sum(alphas)
    remaining = 1.0
    for alpha in alphas:
        remaining *= 1.0 - alpha
    return 1.0 - remaining


def recorded(pen, x, y):
    alphas = []
    for op in pen.ops:
        if not inside(op[1], x, y):
            continue
        paint = op[2]
        alpha = op[3] * (along(paint, x, y) if isinstance(paint, effects.Gradient) else paint[3])
        for mask in (op[6] if op[0] == "masked" else ()):
            alpha *= mask_at(mask, x, y)
        alphas.append(alpha)
    return compose(alphas, pen.globalCompositeOperation == "lighter")


class ClassicMaskTests(unittest.TestCase):
    def wall(self, beam, custom, lighter, alpha_at, strength=0.8):
        palette = custom_colours.Palette(["#58c8f0", "#f05e8a"], 45) if custom else ["#58c8f0", "#f05e8a"]
        state = effects.state(400, 300, "mac", "edge", palette)
        pen = effects.Pen()
        pen.globalCompositeOperation = "lighter" if lighter else "source-over"
        effects._classic_wall(pen, state, beam, 0.0, 0.0, 200.0, 1, True, strength, 40.0, alpha_at)
        design_policy.validate_pens([pen])
        return pen

    def expected(self, beam, custom, lighter, alpha_at, strength, x, y):
        """The old recording's opacity at (x, y): per layer covering the point, its alpha."""
        alphas = []
        for reach, layer_alpha in (BEAM if beam else GLOW):
            if y > 40.0 * reach:
                continue
            if custom:
                cell = min(199, int(x))
                lit = [alpha_at((index + 0.5) / 200) for index in range(200)]
                amount = lit[0] if min(lit) == max(lit) else lit[cell]
                alphas.append(min(1.0, strength * layer_alpha * amount))
            else:
                # The along gradient's 25 stops carry strength * alpha_at, linearly between.
                u = x / 200.0
                index = min(23, int(u * 24))
                a = strength * alpha_at(index / 24)
                b = strength * alpha_at((index + 1) / 24)
                alphas.append(layer_alpha * (a + (b - a) * (u * 24 - index)))
        return compose(alphas, lighter)

    def test_every_point_composes_as_the_layers_and_slices_did(self):
        comet = lambda u: effects._comet(u, 0.4, 0.3)  # noqa: E731
        fade = lambda u: max(0.0, 1.0 - (1.0 - u)) ** 1.4  # noqa: E731
        even = lambda u: 1.0  # noqa: E731
        for beam in (False, True):
            for custom in (False, True):
                for lighter in (False, True):
                    for name, alpha_at in (("comet", comet), ("fade", fade), ("even", even)):
                        pen = self.wall(beam, custom, lighter, alpha_at)
                        for x in (0.3, 17.5, 63.2, 99.9, 150.5, 199.6):
                            for y in (0.4, 2.1, 3.9, 6.3, 11.0, 17.9, 25.0, 39.5):
                                with self.subTest(beam=beam, custom=custom, lighter=lighter, lit=name, x=x, y=y):
                                    self.assertAlmostEqual(recorded(pen, x, y),
                                                           self.expected(beam, custom, lighter, alpha_at, 0.8, x, y),
                                                           places=9)

    def test_merges_only_where_the_sum_is_exact(self):
        comet = lambda u: effects._comet(u, 0.4, 0.3)  # noqa: E731
        even = lambda u: 1.0  # noqa: E731
        self.assertEqual(len(self.wall(False, True, True, comet).ops), 1)
        self.assertEqual(len(self.wall(False, True, False, even).ops), 1)
        self.assertEqual(len(self.wall(False, False, False, even).ops), 1)
        # Unevenly lit layers stacked source-over do not factor into one fill.
        self.assertEqual(len(self.wall(False, True, False, comet).ops), 10)
        self.assertEqual(len(self.wall(False, False, False, comet).ops), 10)
        # Beam's layers add up past one, so they stay apart.
        self.assertEqual(len(self.wall(True, True, True, comet).ops), 3)

    def test_custom_walls_record_a_handful_of_ops(self):
        # The recording that made 1200 to 4000 fills a frame now uses a few masked fills.
        palette = custom_colours.Palette(["#58c8f0"] * 8, 45)
        for style in ("glow", "beam"):
            for where in ("edge", "corner"):
                for dark in (True, False):
                    for t in (0.6, 1.2, 2.3, 2.5):
                        with self.subTest(style=style, where=where, dark=dark, t=t):
                            scene = effects.preview_scene(effects.preview_effect(style), t, where, palette, dark=dark)
                            design_policy.validate_pens(scene["pens"])
                            self.assertLessEqual(sum(len(pen.ops) for pen in scene["pens"]), 20)


class MaskCoverageTests(unittest.TestCase):
    def test_pixels_average_the_cells_over_them_and_the_ends_extend(self):
        mask = effects.Mask((0.0, 0.0, 4.0, 0.0), (0.0, 0.25, 0.5, 1.0), (1.0, 0.5, 0.0))
        # Device line from 10 to 14: cells [10, 11) 1.0, [11, 12) 0.5, [12, 14) 0.0.
        self.assertEqual(effects.mask_coverage(mask, 10.0, 14.0, 8, 8), [1.0, 1.0, 1.0, 0.5, 0.0, 0.0, 0.0, 0.0])
        # Half a pixel along, each pixel straddles two cells.
        self.assertEqual(effects.mask_coverage(mask, 10.5, 14.5, 10, 4), [1.0, 0.75, 0.25, 0.0])

    def test_a_reversed_line_reverses_the_cells(self):
        mask = effects.Mask((0.0, 0.0, 0.0, 3.0), (0.0, 1 / 3, 2 / 3, 1.0), (0.2, 0.4, 0.6))
        values = effects.mask_coverage(mask, 3.0, 0.0, 0, 3)
        for got, want in zip(values, (0.6, 0.4, 0.2)):
            self.assertAlmostEqual(got, want)


class MaskPolicyTests(unittest.TestCase):
    def test_masks_must_be_bounded_level_or_upright_and_rising(self):
        good = effects.Mask((0.0, 0.0, 10.0, 0.0), (0.0, 1.0), (0.5,))
        self.assertEqual(good, effects.Mask((0.0, 0.0, 10.0, 0.0), (0.0, 1.0), (0.5,)))
        for geometry, edges, values in (
                ((0.0, 0.0, 10.0, 10.0), (0.0, 1.0), (0.5,)),
                ((0.0, 0.0, 0.0, 0.0), (0.0, 1.0), (0.5,)),
                ((0.0, 0.0, 10.0, 0.0), (0.0, 0.6, 0.4, 1.0), (0.5, 0.5, 0.5)),
                ((0.0, 0.0, 10.0, 0.0), (0.0, 1.0), (1.5,)),
                ((0.0, 0.0, 10.0, 0.0), (0.0, 1.0), (math.nan,)),
                ((0.0, 0.0, 10.0, 0.0), (0.0, 0.5, 1.0), (0.5,)),
                ((0.0, 0.0, 10.0, 0.0), tuple(i / 2049 for i in range(2050)), (0.5,) * 2049)):
            with self.subTest(geometry=geometry, cells=len(values)):
                with self.assertRaises(design_policy.RenderLimit):
                    effects.Mask(geometry, edges, values)

    def test_replay_rechecks_masked_ops(self):
        pen = effects.Pen()
        pen.fillStyle = "#58c8f0"
        mask = pen.createMask(0, 0, 10, 0, (0.0, 1.0), (0.5,))
        pen.fillRectMasked(0, 0, 10, 10, (mask,))
        design_policy.validate_pens([pen])
        mask.values = (2.0,)
        with self.assertRaises(design_policy.RenderLimit):
            design_policy.validate_pens([pen])
        pen.ops[0] = pen.ops[0][:6] + ((),)
        with self.assertRaises(design_policy.RenderLimit):
            design_policy.validate_pens([pen])
        # A plain fill cannot carry masks, nor a masked op go without them.
        pen.ops[0] = ("fill",) + pen.ops[0][1:6] + ((mask,),)
        with self.assertRaises(design_policy.RenderLimit):
            design_policy.validate_pens([pen])
        pen.ops[0] = ("masked",) + pen.ops[0][1:6]
        with self.assertRaises(design_policy.RenderLimit):
            design_policy.validate_pens([pen])


if __name__ == "__main__":
    unittest.main()
