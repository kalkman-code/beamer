"""Preview marks remain legible when the contact sheet shrinks its canvas."""

import unittest

from core import effects


class PreviewDetailScaleTests(unittest.TestCase):
    def test_rule_switch_strokes_keep_a_full_pixel_at_any_subpixel_position(self):
        fx = effects.preview_effect("rule")
        crop = effects.still_view(fx, "switch", resting=True)
        for dark in (False, True):
            for width, height in ((95.5, 62), (180, 62), (200, 100)):
                scale = min(width / crop[2], height / crop[3])
                scene = effects.preview_still_scene(
                    fx, effects.still_time(fx, "switch"), "switch", ("#49b59c",),
                    dark=dark, view_width=crop[2], view_scale=scale)
                widths = [op[5] * scale for pen in scene["pens"] for op in pen.ops
                          if op[0] == "stroke"]
                with self.subTest(dark=dark, size=(width, height)):
                    self.assertTrue(widths)
                    self.assertGreaterEqual(min(widths), 2.0 - 1e-9)

    def test_hairlines_keep_their_point_width_in_small_and_height_limited_tiles(self):
        for style in ("aperture", "skin", "rule", "thread", "weave", "jacquard", "gauge"):
            for place in ("edge", "switch"):
                fx = effects.preview_effect(style)
                crop = effects.still_view(fx, place, resting=True)
                for width, height in ((96, 62), (180, 62), (200, 100)):
                    scale = min(width / crop[2], height / crop[3])
                    with self.subTest(style=style, place=place, size=(width, height)):
                        scene = effects.preview_still_scene(
                            fx, effects.still_time(fx, place), place, ("#49b59c",),
                            view_width=crop[2], view_scale=scale, halves=place != "switch")
                        widths = [op[5] * scale for pen in scene["pens"] for op in pen.ops
                                  if op[0] == "stroke"]
                        self.assertTrue(widths)
                        self.assertGreaterEqual(min(widths), 1.25 - 1e-9)

    def test_particle_rectangles_keep_their_centres_and_alpha_when_enlarged(self):
        pen = effects.Pen()
        pen.fillStyle = "#49b59c"
        pen.globalAlpha = .7
        for x, y in ((10, 20), (40, 50)):
            pen.rect(x - .55, y - .55, 1.1, 1.1)
        pen.fill()
        effects._stronger(pen, 1, 0, fill_floor=2.5)
        op = pen.ops[0]
        self.assertEqual(op[3], .7)
        rectangles = [op[1][i:i+5] for i, point in enumerate(op[1])
                      if point[0] == "M" and i + 4 < len(op[1]) and op[1][i+4][0] == "Z"]
        self.assertEqual(len(rectangles), 2)
        for rect, centre in zip(rectangles, ((10, 20), (40, 50))):
            self.assertAlmostEqual((rect[0][1] + rect[2][1]) / 2, centre[0])
            self.assertAlmostEqual((rect[0][2] + rect[2][2]) / 2, centre[1])
            self.assertAlmostEqual(rect[2][1] - rect[0][1], 2.5)
            self.assertAlmostEqual(rect[2][2] - rect[0][2], 2.5)

    def test_detail_floor_is_preview_only_and_does_not_change_the_live_scene(self):
        fx = effects.preview_effect("dissolve")
        at = effects.still_time(fx, "edge")
        before = effects.preview_scene(fx, at, "edge", ("#49b59c",))
        effects.preview_still_scene(fx, at, "edge", ("#49b59c",), view_scale=.5, halves=True)
        after = effects.preview_scene(fx, at, "edge", ("#49b59c",))
        self.assertEqual([pen.ops for pen in before["pens"]], [pen.ops for pen in after["pens"]])

    def test_dissolve_preview_enlarges_each_filled_fleck_at_the_actual_scale(self):
        fx = effects.preview_effect("dissolve")
        for place in ("edge", "corner", "notch", "switch"):
            crop = effects.still_view(fx, place, resting=True)
            for width, height in ((96, 62), (133, 62), (200, 100)):
                scale = min(width / crop[2], height / crop[3])
                scene = effects.preview_still_scene(
                    fx, effects.still_time(fx, place), place, ("#49b59c",),
                    view_scale=scale, halves=place != "switch")
                squares = [op[1][i - 4:i] for pen in scene["pens"] for op in pen.ops if op[0] == "fill"
                           for i, point in enumerate(op[1]) if point == ("Z",)]
                with self.subTest(place=place, size=(width, height)):
                    self.assertTrue(squares)
                    for square in squares:
                        xs, ys = [point[1] for point in square], [point[2] for point in square]
                        self.assertGreaterEqual((max(xs) - min(xs)) * scale, 2.0 - 1e-9)
                        self.assertGreaterEqual((max(ys) - min(ys)) * scale, 2.0 - 1e-9)
