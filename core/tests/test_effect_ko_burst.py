import math
import unittest
from types import SimpleNamespace

from core import effects


class KnockOutBurstTests(unittest.TestCase):
    def test_registered_with_bounded_departure_and_arrival_frames(self):
        fx = effects.effect("ko_burst")
        self.assertIsNotNone(fx)
        self.assertEqual((fx.depart_seconds, fx.arrive_seconds), (0.32, 0.58))

        region = type("Region", (), {"kind": "edge", "edge": "right"})()
        departure = effects.state(1200, 800, "mac", "edge", ["#df247f", "#13a9c4", "#f2d02c"],
                                  region=region, point=effects.point(1199, 360), pressure=0.8,
                                  along=0.45, tick=None, since=None)
        arrival = effects.state(1200, 800, "windows", "edge", ["#df247f", "#13a9c4", "#f2d02c"],
                                point=effects.point(2, 360), edge="left", since=0.12)

        for kind, state in (("depart", departure), ("arrive", arrival)):
            pen = effects.draw(fx, kind, state)
            self.assertIsNotNone(pen)
            self.assertLessEqual(len(pen.ops), 100)
            self.assertLessEqual(sum(len(op[1]) for op in pen.ops), 1200)
            self.assertTrue(all(math.isfinite(value) for op in pen.ops for segment in op[1]
                                for value in segment[1:]))

    def test_reduced_motion_keeps_arrival_geometry_fixed(self):
        fx = effects.effect("ko_burst")
        frames = []
        for since in (0.08, 0.3):
            state = effects.state(1200, 800, "windows", "edge", ["#e8412c", "#f6c31c", "#2b6cb0"],
                                  reduced=True, point=effects.point(2, 360), edge="left", since=since)
            pen = effects.draw(fx, "arrive", state)
            frames.append([(op[0], op[1], op[2], op[4:]) for op in pen.ops])
        self.assertEqual(frames[0], frames[1])

    def test_frames_stop_after_declared_duration(self):
        fx = effects.effect("ko_burst")
        state = effects.state(1200, 800, "windows", "edge", ["#e8412c"],
                              point=effects.point(2, 360), edge="left", since=0.64)
        self.assertIsNone(effects.draw(fx, "arrive", state))

    def test_blast_has_hot_layers_and_smoke_follow_through(self):
        fx = effects.effect("ko_burst")
        frames = []
        for since in (0.08, 0.36):
            state = effects.state(1200, 800, "windows", "edge", ["#00ff00"],
                                  point=effects.point(2, 360), edge="left", since=since)
            pen = effects.draw(fx, "arrive", state)
            frames.append(pen)
        hot = {tuple(round(channel * 255) for channel in op[2][:3]) for op in frames[0].ops}
        self.assertIn((232, 68, 36), hot)
        self.assertIn((255, 144, 40), hot)
        self.assertIn((255, 224, 91), hot)
        smoke = (184, 168, 160)
        self.assertTrue(any(tuple(round(c * 255) for c in op[2][:3]) == smoke for op in frames[1].ops))

    def test_reduced_motion_keeps_departure_geometry_fixed(self):
        fx = effects.effect("ko_burst")
        frames = []
        for pressure, since in ((0.2, None), (0.9, None), (0, 0.03), (0, 0.25)):
            state = effects.state(1200, 800, "mac", "edge", [], reduced=True,
                                  point=effects.point(1199, 360), edge="right", since=since,
                                  region=type("Region", (), {"kind": "edge", "edge": "right"})(),
                                  pressure=pressure, along=0.45, tick=None)
            pen = effects.draw(fx, "depart", state)
            frames.append([(op[0], op[1], op[2], op[4:]) for op in pen.ops])
        self.assertTrue(all(frame == frames[0] for frame in frames))

    def test_all_edges_corners_and_notch_remain_contained(self):
        fx = effects.effect("ko_burst")
        anchors = [("edge", edge, x, y, "top_right") for edge, x, y in (
            ("left", 2, 400), ("right", 1198, 400), ("top", 600, 2), ("bottom", 600, 798))]
        anchors += [("corner", "right" if x else "left", x, y, name) for x, y, name in (
            (0, 0, "top_left"), (1198, 0, "top_right"),
            (0, 798, "bottom_left"), (1198, 798, "bottom_right"))]
        anchors += [("notch", "top", 600, 0, "top_right")]
        for method, edge, x, y, corner in anchors:
            for reduced in (False, True):
                for dark in (False, True):
                    for kind in ("depart", "arrive"):
                        times = [None, 0.0, 0.08, 0.2, 0.319, 0.32] if kind == "depart" else [i / 100 for i in range(60)]
                        for since in times:
                            state = effects.state(1200, 800, "mac", method, [],
                                                  reduced=reduced, dark=dark,
                                                  point=effects.point(x, y), edge=edge, since=since,
                                                  region=SimpleNamespace(kind=method, edge=edge, corner=corner),
                                                  pressure=0.8, tick=None, along=0.5,
                                                  notch={"x": 500, "y": 0, "w": 200, "h": 32, "r": 10})
                            pen = effects.draw(fx, kind, state)
                            if since is not None and since >= (fx.depart_seconds if kind == "depart" else fx.arrive_seconds):
                                self.assertIsNone(pen)
                            else:
                                self.assertIsNotNone(pen)
                                left, top, right, bottom = pen.bounds
                                self.assertTrue(all(math.isfinite(v) for v in pen.bounds))
                                self.assertLessEqual(max(right - left, bottom - top), 240)


if __name__ == "__main__":
    unittest.main()
