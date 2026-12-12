import unittest
from types import SimpleNamespace

from core import effects
from core import fx_two_portals as module


def state(method="edge", reduced=False, since=0.08, pressure=0.8, dark=True, palette=None):
    points = {"edge": (1199, 400), "corner": (1199, 0), "notch": (600, 0)}
    edge = "top" if method == "notch" else "right"
    return effects.state(1200, 800, "mac", method, palette or ["#ff00ff", "#00ff00"],
                         point=effects.point(*points[method]), edge=edge, since=since,
                         region=SimpleNamespace(kind=method, edge=edge, corner="top_right"),
                         notch={"x": 500, "y": 0, "w": 200, "h": 32, "r": 10},
                         reduced=reduced, dark=dark, pressure=pressure, along=0.5)


class TwoPortalsTests(unittest.TestCase):
    def test_aperture_is_dark_with_a_hot_rim_on_both_wallpapers(self):
        for kind in ("depart", "arrive"):
            for dark in (True, False):
                pen = effects.draw(module.EFFECTS[0], kind, state(dark=dark))
                fills = [op for op in pen.ops if op[0] == "fill"]
                self.assertTrue(any(max(op[2][:3]) < 0.2 and op[3] >= 0.8 for op in fills))
                self.assertTrue(any(op[0] == "stroke" and min(op[2][:3]) > 0.65
                                    and op[5] <= 2.5 for op in pen.ops))

    def test_rim_energy_moves_without_moving_the_aperture_centre(self):
        for kind in ("depart", "arrive"):
            early = effects.draw(module.EFFECTS[0], kind, state(since=0.12))
            late = effects.draw(module.EFFECTS[0], kind, state(since=0.18))
            early_rim = [op[1] for op in early.ops if op[0] == "stroke" and op[5] < 2]
            late_rim = [op[1] for op in late.ops if op[0] == "stroke" and op[5] < 2]
            self.assertGreaterEqual(len(early_rim), 6)
            self.assertNotEqual(early_rim, late_rim)

    def test_both_signature_lines_have_three_to_one_wallpaper_contrast(self):
        def luminance(colour):
            linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
                      for v in effects.parse_colour(colour)[:3]]
            return sum(v * weight for v, weight in zip(linear, (0.2126, 0.7152, 0.0722)))
        for colour in (module.BLUE, module.ORANGE):
            for wallpaper in ("#ffffff", "#171a20"):
                foreground, background = luminance(colour), luminance(wallpaper)
                contrast = (max(foreground, background) + 0.05) / (min(foreground, background) + 0.05)
                self.assertGreaterEqual(contrast, 3)

    def test_registered_and_side_colours_are_fixed_for_every_variant(self):
        self.assertIsNotNone(effects.effect("two_portals"))
        for kind, signature in (("depart", module.BLUE), ("arrive", module.ORANGE)):
            expected = effects.parse_colour(signature)
            for method in ("edge", "corner", "notch"):
                for dark in (True, False):
                    for reduced in (True, False):
                        with self.subTest(kind=kind, method=method, dark=dark, reduced=reduced):
                            first = effects.draw(module.EFFECTS[0], kind, state(method, reduced, dark=dark))
                            second = effects.draw(module.EFFECTS[0], kind, state(method, reduced, dark=dark, palette=["#ff0000"]))
                            self.assertEqual(first.ops, second.ops)
                            self.assertTrue(any(op[2] == expected for op in first.ops))
                            self.assertFalse(any(op[2] == effects.parse_colour(module.ORANGE if kind == "depart" else module.BLUE) for op in first.ops))
                            self.assertLess(len(first.ops), 20)

    def test_rest_and_expiry_are_empty(self):
        self.assertIsNone(effects.draw(module.EFFECTS[0], "depart", state(since=None, pressure=0)))
        for kind in ("depart", "arrive"):
            self.assertIsNone(effects.draw(module.EFFECTS[0], kind, state(since=0.8)))

    def test_reduced_motion_geometry_is_fixed(self):
        for kind in ("depart", "arrive"):
            early = effects.draw(module.EFFECTS[0], kind, state(reduced=True, since=0.06))
            late = effects.draw(module.EFFECTS[0], kind, state(reduced=True, since=0.3))
            self.assertEqual([op[1] for op in early.ops], [op[1] for op in late.ops])

    def test_notch_opening_sits_below_hardware(self):
        pen = effects.draw(module.EFFECTS[0], "depart", state("notch", since=None))
        self.assertGreaterEqual(pen.bounds[1], 32)

    def test_full_rim_is_contained_on_every_edge_and_below_the_notch(self):
        for edge, point in (("top", (600, 0)), ("right", (1199, 400)),
                            ("bottom", (600, 799)), ("left", (0, 400))):
            for method in ("edge", "notch") if edge == "top" else ("edge",):
                for reduced in (False, True):
                    for since in (None, 0.001, 0.06, 0.12, 0.18, 0.3, 0.45, 0.6):
                        for kind in ("depart", "arrive"):
                            if since is None and kind == "arrive":
                                continue
                            s = state(method, reduced=reduced, since=since)
                            s.point, s.edge, s.region.edge = effects.point(*point), edge, edge
                            pen = effects.draw(module.EFFECTS[0], kind, s)
                            if pen is None:
                                continue
                            with self.subTest(edge=edge, method=method, reduced=reduced,
                                              since=since, kind=kind):
                                self.assertGreaterEqual(pen.bounds[0], 0)
                                self.assertGreaterEqual(pen.bounds[1], 32 if method == "notch" else 0)
                                self.assertLessEqual(pen.bounds[2], 1200)
                                self.assertLessEqual(pen.bounds[3], 800)

    def test_complete_corner_rim_fits_inside_all_four_corners(self):
        for right in (False, True):
            for bottom in (False, True):
                for reduced in (False, True):
                    for since in (0.01, 0.06, 0.12, 0.24, 0.3, 0.45):
                        s = state("corner", reduced=reduced, since=since)
                        s.point = effects.point(1199 if right else 1, 799 if bottom else 1)
                        s.region.corner = ("bottom" if bottom else "top") + ("_right" if right else "_left")
                        for kind in ("depart", "arrive"):
                            with self.subTest(right=right, bottom=bottom, reduced=reduced,
                                              since=since, kind=kind):
                                pen = effects.draw(module.EFFECTS[0], kind, s)
                                self.assertGreaterEqual(pen.bounds[0], 0)
                                self.assertGreaterEqual(pen.bounds[1], 0)
                                self.assertLessEqual(pen.bounds[2], 1200)
                                self.assertLessEqual(pen.bounds[3], 800)

    def test_anticipation_and_follow_through_have_distinct_geometry(self):
        low = effects.draw(module.EFFECTS[0], "depart", state(since=None, pressure=0.2))
        high = effects.draw(module.EFFECTS[0], "depart", state(since=None, pressure=1))
        self.assertNotEqual([op[1] for op in low.ops], [op[1] for op in high.ops])
        early = effects.draw(module.EFFECTS[0], "arrive", state(since=0.12))
        late = effects.draw(module.EFFECTS[0], "arrive", state(since=0.45))
        self.assertNotEqual([op[1] for op in early.ops], [op[1] for op in late.ops])
