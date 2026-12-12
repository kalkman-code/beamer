import math
import sys
import time
import unittest
from types import SimpleNamespace

from core import effects


class LightningHopTests(unittest.TestCase):
    def setUp(self):
        self.fx = effects.effect("lightning_hop")
        self.palette = effects.pack("storm")[1]

    def departure(self, edge="right", kind="edge", corner="top_right", reduced=False, dark=True, since=None, pressure=0.8):
        width, height = 1200.0, 800.0
        if kind == "corner":
            right, bottom = "right" in corner, "bottom" in corner
            x, y = (width - 1.0 if right else 0.0), (height - 1.0 if bottom else 0.0)
            region = SimpleNamespace(kind="corner", edge="right" if right else "left", corner=corner, x=x, y=y,
                                     w=8.0, h=8.0)
            method = "corner"
        elif kind == "notch":
            notch = {"x": 500.0, "y": 0.0, "w": 200.0, "h": 32.0, "r": 10.0}
            x, y = 600.0, 0.0
            region = SimpleNamespace(kind="notch", edge="top", x=500.0, y=0.0, w=200.0, h=1.0)
            method = "notch"
        else:
            x, y = ((width - 1.0, 400.0) if edge == "right" else
                    (0.0, 400.0) if edge == "left" else
                    (600.0, 0.0) if edge == "top" else (600.0, height - 1.0))
            region = SimpleNamespace(kind="edge", edge=edge, x=x, y=y,
                                     w=1.0 if edge in ("left", "right") else width,
                                     h=height if edge in ("left", "right") else 1.0)
            method = "edge"
            notch = None
        state = effects.state(width, height, "mac", method, self.palette, reduced=reduced, dark=dark,
                              region=region, point=effects.point(x, y), pressure=pressure, since=since,
                              along=0.5, tick=None)
        if kind == "notch":
            state.notch = SimpleNamespace(**notch)
        return state

    def arrival(self, edge="left", reduced=False, dark=True, since=0.18, method="edge"):
        if method == "corner":
            point = effects.point(1198.0 if edge == "right" else 2.0, 2.0)
        elif method == "notch":
            point = effects.point(600.0, 34.0)
        else:
            point = effects.point(2.0, 400.0)
        state = effects.state(1200.0, 800.0, "windows", method, self.palette, reduced=reduced, dark=dark,
                              point=point, edge=edge, since=since)
        if method == "notch":
            state.notch = SimpleNamespace(x=500.0, y=0.0, w=200.0, h=32.0, r=10.0)
        return state

    def test_registered_and_quiet_at_rest(self):
        self.assertIn("lightning_hop", effects.EFFECT_IDS)
        self.assertEqual(effects.effect("lightning_hop").name, "Lightning hop")
        self.assertIsNone(effects.draw(self.fx, "depart", self.departure(pressure=0.0)))

    def test_departure_covers_edges_corners_notch_appearances_and_motion(self):
        cases = [self.departure(edge=edge) for edge in ("left", "right", "top", "bottom")]
        cases.extend(self.departure(kind="corner", corner=corner)
                     for corner in ("top_left", "top_right", "bottom_left", "bottom_right"))
        cases.append(self.departure(kind="notch"))
        for index, state in enumerate(cases):
            for dark in (False, True):
                for reduced in (False, True):
                    with self.subTest(index=index, dark=dark, reduced=reduced):
                        state.dark, state.reduced = dark, reduced
                        pen = effects.draw(self.fx, "depart", state)
                        self.assertTrue(pen.ops)
                        self.assertTrue(all(math.isfinite(v) for op in pen.ops for segment in op[1] for v in segment[1:]))

    def test_arrival_marks_each_edge_corner_notch_and_reduced_motion(self):
        cases = [self.arrival(edge=edge) for edge in ("left", "right", "top", "bottom")]
        cases.extend((self.arrival(edge="left", method="corner"), self.arrival(edge="right", method="corner")))
        cases.extend((self.arrival(edge="top", method="notch"), self.arrival(reduced=True)))
        for index, state in enumerate(cases):
            with self.subTest(index=index):
                self.assertTrue(effects.draw(self.fx, "arrive", state).ops)

    def test_expired_frames_are_empty(self):
        self.assertIsNone(effects.draw(self.fx, "depart", self.departure(since=0.6)))
        self.assertIsNone(effects.draw(self.fx, "arrive", self.arrival(since=0.7)))

    def test_draw_time_is_bounded(self):
        samples = []
        state = self.departure(kind="notch", pressure=0.9)
        # Windows process CPU time is quantised to scheduler ticks, larger than this budget.
        clock = time.perf_counter_ns if sys.platform == "win32" else time.process_time_ns
        for _ in range(100):
            start = clock()
            effects.draw(self.fx, "depart", state)
            samples.append((clock() - start) / 1_000_000)
        self.assertLess(max(samples), 6.0)

    def test_geometry_stays_local_across_the_whole_crossing(self):
        cases = [self.departure(edge=edge) for edge in ("left", "right", "top", "bottom")]
        cases += [self.departure(kind="corner", corner=c) for c in
                  ("top_left", "top_right", "bottom_left", "bottom_right")]
        cases += [self.departure(kind="notch")]
        arrivals = [self.arrival(edge=e) for e in ("left", "right", "top", "bottom")]
        arrivals += [self.arrival(edge="top", method="notch"), self.arrival(method="corner")]
        for kind, states in (("depart", cases), ("arrive", arrivals)):
            for state in states:
                for reduced in (False, True):
                    for dark in (False, True):
                        for since in (0, .03, .12, .3, .47, .55):
                            state.since, state.reduced, state.dark = since, reduced, dark
                            pen = effects.draw(self.fx, kind, state)
                            if pen is None:
                                continue
                            self.assertLessEqual(len(pen.ops), 24)
                            x0, y0, x1, y1 = pen.bounds
                            self.assertLessEqual(max(x1 - x0, y1 - y0), 90)

    def test_reduced_motion_has_no_travel_or_expanding_ring(self):
        for kind, state in (("depart", self.departure(reduced=True)),
                            ("arrive", self.arrival(reduced=True))):
            paths = []
            for since in (.03, .12, .3):
                state.since = since
                pen = effects.draw(self.fx, kind, state)
                paths.append([op[1] for op in pen.ops])
            self.assertEqual(paths[0], paths[1])
            self.assertEqual(paths[1], paths[2])

    def test_live_player_contains_both_halves_in_the_display(self):
        for method in ("edge", "corner", "notch"):
            for reduced in (False, True):
                for dark in (False, True):
                    for kind in ("depart", "arrive"):
                        player = effects.Player()
                        if kind == "depart":
                            s = self.departure(kind=method)
                            player.push(0, method, vars(s.region), (s.point.x, s.point.y), .8)
                        else:
                            s = self.arrival(method=method, edge="top" if method == "notch" else "left")
                            player.arrive(0, method, (s.point.x, s.point.y), s.edge)
                        notch = vars(s.notch) if getattr(s, "notch", None) else None
                        for since in (.03, .12, .3):
                            pens = player.frames(since, self.fx, (1200, 800, "mac"), self.palette,
                                                 reduced, dark, notch)
                            self.assertTrue(pens)
                            for pen in pens:
                                self.assertEqual(pen.clip, (0, 0, 1200, 800))
                                x0, y0, x1, y1 = pen.bounds
                                self.assertGreaterEqual(min(x0, y0), 0)
                                self.assertLessEqual(x1, 1200)
                                self.assertLessEqual(y1, 800)


if __name__ == "__main__":
    unittest.main()
