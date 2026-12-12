import math
import unittest
from types import SimpleNamespace

from core import effects
from core import fx_trapdoor


class TrapdoorTests(unittest.TestCase):
    def setUp(self):
        self.fx = fx_trapdoor.EFFECTS[0]
        self.palette = fx_trapdoor.PACKS["trapdoor_sunday_print"][1]

    def departure(self, *, edge="right", kind="edge", corner="bottom_right", pressure=0.8, since=None, reduced=False, dark=True):
        w, h = 1200.0, 800.0
        x = w - 1.0 if edge == "right" else 2.0
        y = h - 2.0 if kind == "corner" and corner.startswith("bottom") else 2.0 if kind == "corner" else h / 2
        x = w - 2.0 if kind == "corner" and corner.endswith("right") else 2.0 if kind == "corner" else x
        region = {"kind": kind, "edge": edge, "corner": corner, "x": x, "y": y, "w": 8, "h": 8}
        return effects.state(w, h, "mac", "corner" if kind == "corner" else "edge", self.palette,
                             reduced=reduced, dark=dark,
                             region=SimpleNamespace(**region), point=effects.point(x, y), along=0.5,
                             pressure=pressure, tick=None, since=since)

    def arrival(self, *, x=2.0, y=400.0, edge="left", method="edge", notch=None, since=0.12, reduced=False, dark=True):
        return effects.state(1200.0, 800.0, "windows", method, self.palette, notch=notch,
                             reduced=reduced, dark=dark, point=effects.point(x, y), edge=edge, since=since)

    def test_registered_with_three_print_packs(self):
        self.assertIn("trapdoor", effects.EFFECT_IDS)
        self.assertIs(effects.effect("trapdoor"), self.fx)
        self.assertEqual(len(fx_trapdoor.PACKS), 3)

    def test_pressure_departure_and_breakthrough_draw(self):
        for s in (self.departure(pressure=0.5), self.departure(since=0.12)):
            with self.subTest(since=s.since):
                self.assertTrue(effects.draw(self.fx, "depart", s).ops)

    def test_edges_corners_and_arrivals_draw_for_light_and_dark(self):
        cases = [self.departure(edge=edge, dark=dark) for edge in ("left", "right", "top", "bottom")
                 for dark in (False, True)]
        cases += [self.departure(kind="corner", corner=corner, dark=dark)
                  for corner in ("top_left", "top_right", "bottom_left", "bottom_right")
                  for dark in (False, True)]
        cases += [self.arrival(edge=edge, dark=dark) for edge in ("left", "right", "top", "bottom")
                  for dark in (False, True)]
        for index, s in enumerate(cases):
            kind = "arrive" if hasattr(s, "edge") and not hasattr(s, "region") else "depart"
            with self.subTest(index=index, kind=kind):
                pen = effects.draw(self.fx, kind, s)
                self.assertIsNotNone(pen)
                self.assertLessEqual(len(pen.ops), 40)
                self.assertTrue(all(abs(value) < 3000 for op in pen.ops for segment in op[1]
                                    for value in segment[1:]))

    def test_corner_anchors_point_inward_on_departure_and_arrival(self):
        expected = {
            "top_left": -math.pi / 4,
            "top_right": math.pi / 4,
            "bottom_left": -3 * math.pi / 4,
            "bottom_right": 3 * math.pi / 4,
        }
        for corner, angle in expected.items():
            with self.subTest(corner=corner):
                departing = self.departure(kind="corner", corner=corner)
                self.assertAlmostEqual(fx_trapdoor._anchor(departing, True)[2], angle)
                x = 1198.0 if corner.endswith("right") else 2.0
                y = 798.0 if corner.startswith("bottom") else 2.0
                arriving = self.arrival(x=x, y=y)
                self.assertAlmostEqual(fx_trapdoor._anchor(arriving, False)[2], angle)

    def test_notch_anchor_uses_notch_centre(self):
        x, y, w, h = 600.0, 20.0, 1200.0, 800.0
        notch = {"x": 480.0, "h": 26.0, "w": 240.0}
        state = effects.state(w, h, "mac", "notch", self.palette, notch=notch,
                              region=SimpleNamespace(kind="notch", edge="top"),
                              point=effects.point(x, y), along=0.5, pressure=0.8, tick=None, since=None)
        anchor_x, anchor_y, angle, is_notch, _ = fx_trapdoor._anchor(state, True)
        self.assertEqual((anchor_x, anchor_y), (600.0, 46.0))
        self.assertEqual(angle, 0.0)
        self.assertTrue(is_notch)
        arriving = self.arrival(x=500, y=2, edge="top", method="notch", notch=notch)
        self.assertEqual(fx_trapdoor._anchor(arriving, False)[:2], (600.0, 46.0))

    def test_all_edges_and_notch_stay_contained_at_largest_size(self):
        for edge in ("left", "right", "top", "bottom", "notch"):
            for kind in ("depart", "arrive"):
                for dark in (False, True):
                    for reduced in (False, True):
                        for since in (None, 0.03, 0.06, 0.12, 0.16, 0.30, 0.44):
                            if kind == "arrive" and since is None:
                                continue
                            notch = {"x": 480, "w": 240, "h": 26} if edge == "notch" else None
                            actual = "top" if notch else edge
                            x, y = {"left": (1, 1), "right": (1199, 799), "top": (1, 1),
                                    "bottom": (1199, 799), "notch": (600, 1)}[edge]
                            fields = dict(point=effects.point(x, y), since=since)
                            if kind == "depart":
                                fields.update(region=SimpleNamespace(kind="notch" if notch else "edge", edge=actual),
                                              along=0.5, pressure=0.8, tick=None)
                            else:
                                fields["edge"] = actual
                            s = effects.state(1200, 800, "mac", "notch" if notch else "edge", self.palette,
                                              notch=notch, dark=dark, reduced=reduced, **fields)
                            s.effect_size = "large"
                            pen = effects.draw(self.fx, kind, s)
                            if pen is None:
                                continue
                            with self.subTest(edge=edge, kind=kind, since=since, dark=dark, reduced=reduced):
                                x0, y0, x1, y1 = pen.bounds
                                self.assertGreaterEqual(x0, 0)
                                self.assertGreaterEqual(y0, notch["h"] if notch else 0)
                                self.assertLessEqual(x1, s.screen.w)
                                self.assertLessEqual(y1, s.screen.h)

    def test_full_hinge_edge_stays_fixed_as_lid_folds(self):
        def lid(since):
            state = self.departure(edge="top", since=since)
            return next(op[1] for op in effects.draw(self.fx, "depart", state).ops
                        if op[0] == "fill" and op[2] == effects.parse_colour(fx_trapdoor.SIGNATURE))
        closed, opened = lid(0.0), lid(0.16)
        def extent(path):
            ys = [v for seg in path for v in seg[2::2]]
            return max(ys) - min(ys)
        self.assertEqual(closed[0][2], opened[0][2])
        self.assertEqual(closed[1][2], opened[1][2])
        self.assertLess(extent(opened), extent(closed) * 0.3)

    def test_all_corner_poses_stay_inside_screen_without_clipping(self):
        for corner in ("top_left", "top_right", "bottom_left", "bottom_right"):
            for kind in ("depart", "arrive"):
                for reduced in (False, True):
                    for dark in (False, True):
                        for size in ("small", "medium", "large"):
                            for since in (None, 0.03, 0.12, 0.16, 0.30, 0.44):
                                if kind == "arrive" and since is None:
                                    continue
                                s = self.departure(kind="corner", corner=corner, since=since,
                                                   reduced=reduced, dark=dark) if kind == "depart" else self.arrival(
                                    x=1198 if corner.endswith("right") else 2,
                                    y=798 if corner.startswith("bottom") else 2, since=since,
                                    reduced=reduced, dark=dark)
                                s.effect_size = size
                                pen = effects.draw(self.fx, kind, s)
                                if pen is None:
                                    continue
                                with self.subTest(corner=corner, kind=kind, reduced=reduced, dark=dark,
                                                  size=size, since=since):
                                    x0, y0, x1, y1 = pen.bounds
                                    self.assertGreaterEqual(min(x0, y0), 0)
                                    self.assertLessEqual(x1, s.screen.w)
                                    self.assertLessEqual(y1, s.screen.h)

    def test_reduced_motion_does_not_move_hatch_between_frames(self):
        a = effects.draw(self.fx, "depart", self.departure(since=0.08, reduced=True))
        b = effects.draw(self.fx, "depart", self.departure(since=0.32, reduced=True))
        self.assertEqual([[seg for seg in op[1]] for op in a.ops], [[seg for seg in op[1]] for op in b.ops])

    def test_reduced_motion_departure_opacity_tracks_pressure(self):
        faint = effects.draw(self.fx, "depart", self.departure(pressure=0.25, reduced=True))
        strong = effects.draw(self.fx, "depart", self.departure(pressure=0.75, reduced=True))
        self.assertAlmostEqual(faint.ops[0][3], 0.46 + 0.54 * 0.25)
        self.assertAlmostEqual(strong.ops[0][3], 0.46 + 0.54 * 0.75)
        self.assertLess(faint.ops[0][3], strong.ops[0][3])

    def test_zero_pressure_and_expired_frames_are_silent(self):
        self.assertIsNone(effects.draw(self.fx, "depart", self.departure(pressure=0.0)))
        self.assertIsNone(effects.draw(self.fx, "depart", self.departure(since=self.fx.depart_seconds + 0.1)))
        self.assertIsNone(effects.draw(self.fx, "arrive", self.arrival(since=self.fx.arrive_seconds + 0.1)))


if __name__ == "__main__":
    unittest.main()
