import math
import statistics
import sys
import time
import unittest
from types import SimpleNamespace

from core import effects


W, H = 1200.0, 800.0
PALETTE = effects.pack("elastic")[1]


def state(method="edge", kind="depart", *, pressure=0.7, since=None, reduced=False, dark=True,
          edge="right", corner="top_right"):
    if method == "corner":
        x = 0 if corner.endswith("left") else W - 1
        y = 0 if corner.startswith("top") else H - 1
        region = SimpleNamespace(kind="corner", edge=edge, corner=corner, x=x, y=y, w=8, h=8)
    elif method == "notch":
        region = SimpleNamespace(kind="notch", edge="top", x=500, y=0, w=200, h=1)
        x, y, edge = 600, 0, "top"
    else:
        if edge in ("left", "right"):
            x, y = (0 if edge == "left" else W - 1), H * 0.5
        else:
            x, y = W * 0.5, (0 if edge == "top" else H - 1)
        region = SimpleNamespace(kind="edge", edge=edge, x=x, y=y, w=1, h=1)
    fields = dict(region=region, point=effects.point(x, y), along=0.5, pressure=pressure, since=since)
    if kind == "arrive":
        fields = dict(point=effects.point(x, y), edge=edge, since=0.15 if since is None else since)
    return effects.state(W, H, "mac", method, PALETTE, reduced=reduced, dark=dark, notch={"x": 500, "y": 0, "w": 200, "h": 32, "r": 10}, **fields)


class SlingshotTests(unittest.TestCase):
    def test_registered_as_a_selectable_effect_and_pack(self):
        self.assertIn("slingshot", effects.EFFECT_IDS)
        self.assertIsNotNone(effects.effect("slingshot"))
        self.assertIn("elastic", effects.PACK_IDS)

    def test_departure_and_arrival_cover_edge_corner_and_notch(self):
        fx = effects.effect("slingshot")
        for method in ("edge", "corner", "notch"):
            for kind in ("depart", "arrive"):
                with self.subTest(method=method, kind=kind):
                    pen = effects.draw(fx, kind, state(method, kind))
                    self.assertIsNotNone(pen)
                    self.assertGreater(len(pen.ops), 0)
                    self.assertTrue(all(math.isfinite(v) for v in pen.bounds))

    def test_push_fades_to_nothing_and_no_shape_survives_its_duration(self):
        fx = effects.effect("slingshot")
        self.assertIsNone(effects.draw(fx, "depart", state(pressure=0)))
        self.assertIsNone(effects.draw(fx, "depart", state(since=fx.depart_seconds + 0.06)))
        self.assertIsNone(effects.draw(fx, "arrive", state("edge", "arrive", since=fx.arrive_seconds + 0.06)))

    def test_reduced_motion_geometry_is_fixed_across_pressure_and_arrival_time(self):
        fx = effects.effect("slingshot")
        for method in ("edge", "corner", "notch"):
            pushes = [effects.draw(fx, "depart", state(method, pressure=p, reduced=True)).ops for p in (0.25, 0.85)]
            releases = [effects.draw(fx, "depart", state(method, since=t, reduced=True)).ops for t in (0.03, 0.30)]
            arrivals = [effects.draw(fx, "arrive", state(method, "arrive", since=t, reduced=True)).ops for t in (0.1, 0.3)]
            for poses in (pushes, releases, arrivals):
                self.assertEqual([op[:3] + op[4:] for op in poses[0]],
                                 [op[:3] + op[4:] for op in poses[1]])

    def test_corner_mode_landing_at_an_ordinary_edge_keeps_the_edge_frame(self):
        fx = effects.effect("slingshot")
        for edge in ("top", "right", "bottom", "left"):
            s = state("edge", "arrive", edge=edge, since=0.12)
            expected = effects.draw(fx, "arrive", s).ops
            s.method = "corner"
            self.assertEqual(expected, effects.draw(fx, "arrive", s).ops)

    def test_phase_grid_is_contained_on_all_edges_in_both_wallpapers_and_motion_modes(self):
        fx = effects.effect("slingshot")
        for method in ("edge", "corner", "notch"):
            for edge in ("top", "right", "bottom", "left"):
                for dark in (False, True):
                    for reduced in (False, True):
                        for kind, times in (("depart", (None, 0.01, 0.08, 0.2, 0.40)),
                                            ("arrive", (0.01, 0.08, 0.2, 0.40))):
                            for t in times:
                                s = state(method, kind, edge=edge, dark=dark, reduced=reduced, since=t)
                                pen = effects.draw(fx, kind, s)
                                with self.subTest(method=method, edge=edge, dark=dark, reduced=reduced, kind=kind, t=t):
                                    self.assertIsNotNone(pen)
                                    self.assertLessEqual(len(pen.ops), 32)
                                    self.assertGreaterEqual(pen.bounds[0], -0.01)
                                    self.assertGreaterEqual(pen.bounds[1], -0.01)
                                    self.assertLessEqual(pen.bounds[2], W + 0.01)
                                    self.assertLessEqual(pen.bounds[3], H + 0.01)

    def test_true_corners_face_inward_and_stay_inside_the_display(self):
        fx = effects.effect("slingshot")
        for name, x, y, edge in (("top_left", 0, 0, "left"), ("top_right", W, 0, "right"),
                                 ("bottom_left", 0, H, "left"), ("bottom_right", W, H, "right")):
            for kind in ("depart", "arrive"):
                s = state("corner", kind, since=0.12)
                s.point = effects.point(x, y)
                if kind == "depart":
                    s.region.corner, s.region.edge = name, edge
                else:
                    s.edge = edge
                with self.subTest(corner=name, kind=kind):
                    pen = effects.draw(fx, kind, s)
                    self.assertGreaterEqual(pen.bounds[0], -0.01)
                    self.assertGreaterEqual(pen.bounds[1], -0.01)
                    self.assertLessEqual(pen.bounds[2], W + 0.01)
                    self.assertLessEqual(pen.bounds[3], H + 0.01)

    def test_arrival_stays_compact_and_draw_time_stays_under_six_ms(self):
        fx = effects.effect("slingshot")
        timings = []
        # Windows process CPU time is quantised to scheduler ticks, larger than this budget.
        clock = time.perf_counter_ns if sys.platform == "win32" else time.process_time_ns
        for _ in range(250):
            s = state("edge", "arrive", since=0.12)
            start = clock()
            pen = effects.draw(fx, "arrive", s)
            timings.append((clock() - start) / 1_000_000)
            self.assertIsNotNone(pen)
            self.assertLess(pen.bounds[2] - pen.bounds[0], 260)
            self.assertLess(pen.bounds[3] - pen.bounds[1], 260)
        worst = max(timings)
        self.assertLess(worst, 6.0)
        print(f"Slingshot worst {'wall' if sys.platform == 'win32' else 'CPU'} draw: {worst:.4f} ms; p95 {statistics.quantiles(timings, n=20)[18]:.4f} ms")


if __name__ == "__main__":
    unittest.main()
