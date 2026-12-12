import unittest

from core import effects


class InkSplatTests(unittest.TestCase):
    def test_print_inks_are_registered_for_the_selectable_style(self):
        self.assertEqual(effects.pack("ink_splat_sunday_print")[1], ["#10c6cf", "#ed168c", "#ffe149"])

    def test_registered_effect_draws_departure_and_arrival(self):
        fx = effects.effect("ink-splat")
        self.assertIsNotNone(fx)

        departed = effects.state(
            1728, 1117, "mac", "edge", ["#e8412c", "#f6c31c", "#2b6cb0"],
            region=effects.SimpleNamespace(kind="edge", edge="right"),
            point=effects.point(1727, 469), along=469 / 1117,
            pressure=0.8, since=None,
        )
        arrived = effects.state(
            1920, 1080, "windows", "edge", ["#e8412c", "#f6c31c", "#2b6cb0"],
            point=effects.point(2, 454), edge="left", since=0.14,
        )

        self.assertTrue(effects.draw(fx, "depart", departed).ops)
        self.assertTrue(effects.draw(fx, "arrive", arrived).ops)

    def test_edge_corner_and_notch_draw_on_light_and_dark_wallpapers(self):
        fx = effects.effect("ink-splat")
        notch = {"x": 771, "y": 0, "w": 185, "h": 32, "r": 10}
        cases = (
            ("edge", "right", (1727, 469), None),
            ("corner", "right", (1727, 0), None),
            ("notch", "top", (880, 0), notch),
        )
        for dark in (True, False):
            for method, edge, xy, geometry in cases:
                with self.subTest(dark=dark, method=method):
                    kwargs = {"notch": notch} if geometry else {}
                    departed = effects.state(
                        1728, 1117, "mac", method, ["#e8412c", "#f6c31c", "#2b6cb0"],
                        reduced=False, dark=dark, region=effects.SimpleNamespace(
                            kind=method, edge=edge, corner="top_right" if method == "corner" else None,
                        ), point=effects.point(*xy), along=0.5, pressure=0.8, since=0.12, **kwargs,
                    )
                    arrived = effects.state(
                        1920, 1080, "windows", method, ["#e8412c", "#f6c31c", "#2b6cb0"],
                        reduced=False, dark=dark, point=effects.point(2, 4) if method == "corner" else effects.point(2, 454),
                        edge="left", since=0.12,
                    )
                    self.assertTrue(effects.draw(fx, "depart", departed).ops)
                    self.assertTrue(effects.draw(fx, "arrive", arrived).ops)

    def test_reduced_motion_arrival_keeps_its_geometry_fixed(self):
        fx = effects.effect("ink-splat")
        paths = []
        for since in (0.05, 0.3):
            state = effects.state(
                1920, 1080, "windows", "corner", ["#df247f", "#13a9c4"],
                reduced=True, point=effects.point(2, 4), edge="left", since=since,
            )
            paths.append([op[1] for op in effects.draw(fx, "arrive", state).ops])

        self.assertEqual(paths[0], paths[1])

    def test_reduced_departure_keeps_geometry_fixed_as_pressure_drains(self):
        fx = effects.effect("ink-splat")
        paths = []
        for pressure in (0.2, 0.9):
            state = effects.state(
                1728, 1117, "mac", "edge", ["#ff0000"], reduced=True,
                region=effects.SimpleNamespace(kind="edge", edge="right"),
                point=effects.point(1727, 469), along=0.5, pressure=pressure, since=None,
            )
            paths.append([op[1] for op in effects.draw(fx, "depart", state).ops])
        self.assertEqual(*paths)

    def test_idle_and_declared_end_times_leave_no_paint(self):
        fx = effects.effect("ink-splat")
        for reduced in (False, True):
            for phase, since, pressure in (("depart", None, 0), ("depart", 0.43, 1),
                                           ("arrive", 0.76, 1)):
                state = effects.state(
                    1728, 1117, "mac", "edge", ["#ff0000"], reduced=reduced,
                    region=effects.SimpleNamespace(kind="edge", edge="right"), edge="right",
                    point=effects.point(1727, 469), along=0.5, pressure=pressure, since=since,
                )
                self.assertIsNone(effects.draw(fx, phase, state))

    def test_dense_frames_stay_inside_a_260_point_local_box(self):
        fx = effects.effect("ink-splat")
        cases = [("edge", edge, None, xy) for edge, xy in
                 (("left", (0, 540)), ("right", (1727, 540)),
                  ("top", (864, 0)), ("bottom", (864, 1116)))]
        cases += [("corner", "right" if "right" in corner else "left", corner, xy)
                  for corner, xy in (("top_left", (0, 0)), ("top_right", (1727, 0)),
                                     ("bottom_left", (0, 1116)), ("bottom_right", (1727, 1116)))]
        cases += [("notch", "top", None, (x, 0)) for x in (771, 880, 956)]
        for method, edge, corner, xy in cases:
            for reduced in (False, True):
                for phase in ("depart", "arrive"):
                    for step in range(40):
                        t = step / 50
                        s = effects.state(
                            1728, 1117, "mac", method, ["#ff0000"], reduced=reduced,
                            notch={"x": 771, "y": 0, "w": 185, "h": 32, "r": 10},
                            region=effects.SimpleNamespace(kind=method, edge=edge, corner=corner),
                            point=effects.point(*xy), edge=edge, pressure=0.7, along=0.5, since=t,
                        )
                        pen = effects.draw(fx, phase, s)
                        if not pen:
                            continue
                        xs, ys = [], []
                        for op in pen.ops:
                            pad = op[5] / 2 if op[0] == "stroke" else 0
                            for segment in op[1]:
                                for x, y in zip(segment[1::2], segment[2::2]):
                                    xs.extend((x-pad, x+pad))
                                    ys.extend((y-pad, y+pad))
                        with self.subTest(method=method, edge=edge, corner=corner, phase=phase, t=t):
                            self.assertLessEqual(max(xs)-min(xs), 260)
                            self.assertLessEqual(max(ys)-min(ys), 260)


if __name__ == "__main__":
    unittest.main()
